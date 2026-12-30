"""Offline integration with real pip, the package probe and both compiled executables."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest
from aidev_agent_adapter.services import native, upgrade

BUILD = Path(__file__).with_name("build_wheel.py")


def run_entry(directory, command, *args, **extra):
    return subprocess.run(
        [directory / "bin" / command, *args],
        env={"PYTHONPATH": str(directory), "PYTHONDONTWRITEBYTECODE": "1", **extra},
        cwd=directory,
        capture_output=True,
        timeout=20,
        text=True,
    )


def test_offline_native_upgrade_and_rollback(tmp_path, monkeypatch):
    old, new = "0.2.92rc1", "0.2.92rc2"
    for version in (old, new):
        subprocess.run(
            [sys.executable, "-B", BUILD, "--output", tmp_path, "--version", version], check=True, timeout=180
        )
        (wheel,) = tmp_path.glob(f"*-{version}-py3-none-*.whl")
        assert not wheel.name.endswith("-any.whl")
        with zipfile.ZipFile(wheel) as archive:
            assert archive.testzip() is None
            assert b"Root-Is-Purelib: false" in archive.read(
                next(name for name in archive.namelist() if name.endswith(".dist-info/WHEEL"))
            )
    real_run = subprocess.run
    mkdtemp = tempfile.mkdtemp
    monkeypatch.setattr(tempfile, "mkdtemp", lambda prefix, dir: mkdtemp(prefix=prefix, dir=tmp_path))
    index = "https://private.example/simple"
    monkeypatch.setenv("AIDEV_ADAPTER_INDEX_URL", index)
    monkeypatch.setenv("AIDEV_ACCESS_TOKEN", "private")

    def offline(args, **options):
        if "pip" in args:
            pos = args.index("--index-url")
            assert args[pos + 1] == index
            assert args[-1] in {f"{upgrade.PACKAGE}=={v}" for v in (old, new)}
            assert {"--only-binary=:all:", "--no-deps"} <= set(args)
            assert "AIDEV_ACCESS_TOKEN" not in options["env"]
            args = [*args[:pos], "--no-index", "--find-links", str(tmp_path), *args[pos + 2 :]]
        return real_run(args, **options)

    monkeypatch.setattr(subprocess, "run", offline)
    first = upgrade._install(old, require_native=True)
    second = upgrade._install(new, require_native=True)
    for directory, version in ((first, old), (second, new)):
        packages = directory / "aidev_agent_adapter/packages"
        assert (packages / "handoff_v1.py").is_file()
        for name in native.COMMANDS:
            result = run_entry(directory, name, "--version")
            assert result.returncode == 0 and result.stdout == f"{name} {version}\n"
            fallback = run_entry(directory, name, "--help", AIDEV_ADAPTER_IMPLEMENTATION="python")
            assert fallback.returncode == 0 and "--config" in fallback.stdout
    for command in native.COMMANDS:
        check_python_handoff(second, command, tmp_path / f"{command}.retired")
    # Exercise the original cold-start decision with the verified offline targets.
    # The intercepted exec runs the real target's version probe instead of dialing a platform.
    monkeypatch.setattr(upgrade, "__file__", str(first / "aidev_agent_adapter" / "services" / "upgrade.py"))
    monkeypatch.setattr(upgrade, "CURRENT_VERSION", old)
    monkeypatch.delenv("AIDEV_ADAPTER_IMPLEMENTATION", raising=False)
    monkeypatch.setenv("AIDEV_TARGET_ADAPTER_VERSION", new)

    def installed(target):
        assert target == new
        return second

    monkeypatch.setattr(upgrade, "_install", installed)
    for name in native.COMMANDS:
        args = ["serve", "--runner"] if name == upgrade.PACKAGE else ["--runner"]
        monkeypatch.setattr(sys, "argv", [name, *args])
        for reject in (False, True):
            calls = []

            def launch(binary, argv, env):
                assert argv == [str(binary), *args]
                assert "AIDEV_TARGET_ADAPTER_VERSION" not in env
                calls.append(subprocess.check_output([binary, "--version"], env={}, text=True).strip())
                if reject and len(calls) == 1:
                    raise OSError("exec failed")
                raise SystemExit(0)

            monkeypatch.setattr(os, "execve", launch)
            with pytest.raises(SystemExit) as exit_info:
                upgrade.exec_native(name)
            assert exit_info.value.code == 0
            assert calls == [f"{name} {new}"] + ([f"{name} {old}"] if reject else [])
    root = second / "aidev_agent_adapter" / "_native"
    binary = root / native.COMMANDS[1]
    binary.write_bytes(b"bad")
    assert run_entry(second, native.COMMANDS[0], "--version").returncode != 0
    with pytest.raises(ValueError, match="digest"):
        native.verify(root.parent, new)
    manifest = root / "manifest.json"
    data = json.loads(manifest.read_bytes())
    assert data["hermes_handoff"] == 1
    previous = first / "aidev_agent_adapter" / "_native" / binary.name
    binary.write_bytes(previous.read_bytes())
    data["sha256"][binary.name] = hashlib.sha256(binary.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="running version"):
        native.verify(root.parent, new)
    assert run_entry(first, native.COMMANDS[0], "--version").stdout.endswith(old + "\n")


def test_missing_native_is_rejected_before_replacement(tmp_path, monkeypatch):
    monkeypatch.setenv("AIDEV_ADAPTER_INDEX_URL", "https://private.example/simple")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: None)
    directory = tmp_path / "stage"
    directory.mkdir()
    monkeypatch.setattr(tempfile, "mkdtemp", lambda **kwargs: str(directory))
    with pytest.raises(ValueError, match="manifest"):
        upgrade._install("1.0.0", require_native=True)
    assert not directory.exists()


def test_python_listener_transfer(tmp_path):
    probe = tmp_path / "handoff.test"
    subprocess.run(
        ["go", "test", "-c", "-tags=handoffinterop", "-o", probe, "./internal/isolation"],
        cwd=BUILD.parent,
        check=True,
        timeout=90,
    )
    check_python_handoff(BUILD.parent.parent, None, tmp_path / "retired", probe=probe)


def test_python_hermes_first_upgrade(tmp_path):
    probe = tmp_path / "legacy.test"
    subprocess.run(
        ["go", "test", "-c", "-tags=handoffinterop", "-o", probe, "./internal/platform"],
        cwd=BUILD.parent,
        check=True,
        timeout=120,
    )
    with tempfile.TemporaryDirectory(dir="/tmp") as root:
        check_python_handoff(BUILD.parent.parent, None, Path(root).resolve() / "retired", probe=probe, resume=True)


def check_python_handoff(directory, command, marker, *, probe=None, resume=False):
    # Real handoff_v1.transfer followed by exec into the installed wheel.
    # Invalid new configuration must not orphan the previously owned gateway.
    script = r"""
import os
import socket
import subprocess
import sys
from pathlib import Path

from ag_ui.core import RunFinishedEvent
from aidev_agent_adapter.packages.handoff_v1 import Handoff
from aidev_agent_adapter.protocols.models import Settings
from aidev_agent_adapter.services.journal import Journal

if os.environ.get("TEST_RESUME"):
    root = Path(sys.argv[1]).parent
    settings = Settings(root=root, engine="hermes", tenant_id="tenant", agent_code="biz", agent_app_code="app",
                        endpoint="https://192.0.2.1/prefix/", access_token="test", version="v1")
    with Journal(settings.journal_path, settings.identity) as journal:
        assert journal.claim("old", "thread", {})
        journal.mark_dispatched("old", new_session=("thread", "sid"))
        journal.append("old", RunFinishedEvent(thread_id="thread", run_id="old"), terminal=True)
    home = root / "hermes-runtime"
    home.mkdir(mode=0o700)
    (home / "state.db").write_text("sid")
    os.environ["TEST_ROOT"] = str(root)
    os.environ["TEST_PYTHON"] = sys.executable
    os.environ["TEST_OWNER"] = str(os.getpid())

child_code = '''
import os
import signal
import socket
import sys
from pathlib import Path

signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
signal.alarm(15)
if os.environ.get("TEST_RESUME"):
    os.umask(0o077)
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(Path(os.environ["TEST_ROOT"]) / "hermes-runtime" / "gateway.sock"))
    listener.listen()
try:
    print("ready", flush=True)
    signal.pause()
finally:
    Path(sys.argv[1]).write_text("retired")
'''
child = subprocess.Popen([sys.executable, "-I", "-c", child_code, sys.argv[1]], stdout=subprocess.PIPE, start_new_session=True)
assert child.stdout.readline() == b"ready\n"
class Gateway:
    def export(self):
        return {"engine": "hermes", "pid": child.pid, "identity": "old", "prompt": ""}

state = Handoff()
state.gateway = Gateway()
for name in ("model", "trace"):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    state.listeners[name] = listener
    os.environ["TEST_" + name.upper()] = str(listener.getsockname()[1])
os.environ["TEST_CHILD"] = str(child.pid)
with state.transfer(os.environ) as env:
    os.execve(sys.argv[2], sys.argv[2:], env)
"""
    args = ["serve", "--runner"] if command == upgrade.PACKAGE else ["--runner"]
    if probe:
        args = ["-test.run=^TestPythonHandoff$", "-test.v"]
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, marker, probe or directory / "bin" / command, *args],
        cwd=directory,
        env={
            "PYTHONPATH": str(directory),
            "PYTHONDONTWRITEBYTECODE": "1",
            "SANDBOX_ID": "test",
            "TEST_RESUME": "1" if resume else "",
            "AIDEV_ACCESS_TOKEN": "test",
            "AIDEV_ADAPTER_CONFIG": "{}",
        },
        timeout=25,
        capture_output=True,
        text=True,
    )
    if probe:
        assert result.returncode == 0 and "--- PASS: TestPythonHandoff" in result.stdout
    else:
        assert result.returncode == 1
    assert marker.read_text() == "retired"


def test_python_only_wheel_restart(tmp_path, monkeypatch):
    subprocess.run(
        [sys.executable, "-m", "hatchling", "build", "-t", "wheel", "-d", str(tmp_path)],
        cwd=BUILD.parent.parent,
        check=True,
        timeout=60,
    )
    (wheel,) = tmp_path.glob("*-py3-none-any.whl")
    version = wheel.name.split("-")[1]
    real_run = subprocess.run

    def offline(args, **options):
        if "pip" in args:
            pos = args.index("--index-url")
            args = [*args[:pos], "--no-index", "--find-links", str(tmp_path), *args[pos + 2 :]]
        return real_run(args, **options)

    monkeypatch.setenv("AIDEV_ADAPTER_INDEX_URL", "https://private.example/simple")
    monkeypatch.setattr(subprocess, "run", offline)
    stage = upgrade._install(version, parent=str(tmp_path))
    assert not (stage / "aidev_agent_adapter" / "_native").exists()
    executable = tmp_path / "rollback.test"
    real_run(
        ["go", "test", "-c", "-tags=handoffinterop", "-o", executable, "./internal/entry"],
        cwd=BUILD.parent,
        check=True,
        timeout=120,
    )
    with subprocess.Popen(
        [executable, "-test.run=^TestPythonRollbackProbe$"],
        env={"TEST_PYTHON": sys.executable, "TEST_STAGE": str(stage), "PYTHONDONTWRITEBYTECODE": "1"},
        stdout=subprocess.PIPE,
        text=True,
    ) as proc:
        out, _ = proc.communicate(timeout=30)
        assert proc.returncode == 0
        assert out.strip() == f"{proc.pid} {version}"
    for name in native.COMMANDS:
        result = run_entry(stage, name, "--help")
        assert result.returncode == 0 and "--config" in result.stdout


def test_hermes_upgrade_between_native_builds(tmp_path):
    # Link two distinct releases of the controller under test. The platform
    # and engine peers are local fixtures, the process replacement is real.
    for name, version in (("current.test", "0.2.92rc1"), ("next.test", "0.2.92rc2")):
        subprocess.run(
            [
                "go",
                "test",
                "-c",
                "-ldflags",
                f"-X aidev/adapter/internal/runner.Version={version}",
                "-o",
                tmp_path / name,
                "./internal/platform",
            ],
            cwd=BUILD.parent,
            env={**os.environ, "GOPROXY": "off"},
            check=True,
            timeout=120,
        )
    result = subprocess.run(
        [tmp_path / "current.test", "-test.run=^TestHermesGatewayExec$", "-test.v"],
        env={**os.environ, "ADAPTER_TEST_VERSION_PAIR": "1"},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=100,
        check=True,
    )
    for mode in ("same", "changed", "profile"):
        assert f"--- PASS: TestHermesGatewayExec/{mode} " in result.stdout
