import hashlib
import io
import json
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from launcher import __main__ as entry
from launcher import installer as start


def wheel(name, version, files):
    buffer = io.BytesIO()
    prefix = f"{name}-{version}.dist-info"
    with ZipFile(buffer, "w") as z:
        z.writestr(
            prefix + "/METADATA",
            f"Metadata-Version: 2.1\nName: {name.replace('_', '-')}\nVersion: {version}\n",
        )
        z.writestr(
            prefix + "/WHEEL",
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        if name == "aidev_agent_adapter":
            z.writestr(
                prefix + "/entry_points.txt",
                "[console_scripts]\naidev-agent-adapter = aidev_agent_adapter.cli:main\n",
            )
        for path, data in files.items():
            z.writestr(path, data)
        z.writestr(prefix + "/RECORD", "".join(path + ",,\n" for path in z.namelist()))
    return buffer.getvalue()


@pytest.mark.parametrize("case", ["ok", "digest", "path", "link", "metadata", "ambiguous"])
def test_offline_bundle(tmp_path, case):
    archive = tmp_path / "bundle.zip"
    with ZipFile(archive, "w") as z:
        z.writestr(
            "manifest.json",
            json.dumps(dict(schema_version=1, launcher_contract_version=1, version="1.0.0", default_impl="python")),
        )
        for entry in start.STARTUP:
            z.writestr(entry, b"entry")
        z.writestr(
            "python/aidev_agent_adapter-1.0.0-py3-none-any.whl",
            wheel(
                "aidev_agent_adapter",
                "1.0.0",
                {"aidev_agent_adapter/cli.py": "import sys\ndef main(): assert sys.argv[1:] == ['serve','--help']"},
            ),
        )
        z.writestr(
            "python/deps/example-1-py3-none-any.whl",
            wheel(
                "ExAmPle",
                "2" if case == "metadata" else "1",
                {"extra-1.dist-info/METADATA": "bad"} if case == "ambiguous" else {},
            ),
        )
        if case == "path":
            z.writestr("../outside", "bad")
        if case == "link":
            z.getinfo("launcher/installer.py").external_attr = 0o120777 << 16
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if case != "ok":
        with pytest.raises((ValueError, KeyError)):
            start.install(tmp_path, archive, "0" * 64 if case == "digest" else digest)
        assert not (tmp_path / "outside").exists()
        return
    assert start.install(tmp_path, archive, digest) == "1.0.0"
    (tmp_path / "run.next").rename(tmp_path / "run")
    start.probe(tmp_path, "1.0.0")
    assert not (tmp_path / "run/python").exists()
    assert not (tmp_path / "run/launcher").exists()
    start.ensure_environment(tmp_path)
    (tmp_path / ".venv/.digest").unlink()
    with pytest.raises(ValueError, match="incomplete"):
        start.ensure_environment(tmp_path)


def test_pac_template_has_only_startup_files():
    root = Path(__file__).resolve().parents[2] / "template/adapter"
    entries = {item.relative_to(root).as_posix(): item for item in root.rglob("*")}
    assert set(entries) == {
        "manifest.json",
        "supervisord.conf",
        "launcher",
        "launcher/__main__.py",
        "launcher/installer.py",
        "launcher/recovery.py",
        "launcher/diagnostics.py",
    }
    for name, item in entries.items():
        assert not item.is_symlink()
        assert item.is_dir() if name == "launcher" else item.is_file()


def test_install_only_runs_openclaw_bridge(tmp_path, monkeypatch):
    root = tmp_path / "adapter"
    root.mkdir()
    (root / "install.zip").touch()
    (root / "run.next").mkdir()
    openclaw = tmp_path / "runtime/node_modules/openclaw"
    openclaw.mkdir(parents=True)
    monkeypatch.setattr(entry, "ROOT", root)
    monkeypatch.setattr(entry.os, "umask", Mock())
    monkeypatch.setattr(entry.diagnostics, "event", Mock())
    monkeypatch.setattr(entry, "install", Mock(return_value="1.0.0"))
    monkeypatch.setattr(entry, "probe", Mock())
    bridge = Mock()
    monkeypatch.setattr(entry.subprocess, "run", bridge)
    assert entry.main(["--install-only", "a" * 64]) == 0
    assert bridge.call_args.args[0][-2:] == ["aidev_agent_adapter.runtimes.openclaw.trace_bridge", str(openclaw)]
    assert (root / "run").exists() and not (root / "install.zip").exists()
    with pytest.raises(ValueError):
        entry.main(["--install-only", "a" * 64])
