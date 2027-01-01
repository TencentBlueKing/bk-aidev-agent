import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from launcher.installer import claim_group, installed_version, record_start

SOURCE = Path(__file__).resolve().parents[2] / "template/adapter"


@pytest.fixture
def root(tmp_path):
    shutil.copytree(SOURCE / "launcher", tmp_path / "launcher")
    conf = (
        (SOURCE / "supervisord.conf")
        .read_text()
        .replace("/app/adapter", str(tmp_path))
        .replace("/app/logs", str(tmp_path))
        .replace("/opt/supervisor/bin/python", sys.executable)
    )
    (tmp_path / "supervisord.conf").write_text(conf.replace("startsecs=5", "startsecs=1"))
    for module in (tmp_path / "launcher").glob("*.py"):
        module.write_text(module.read_text().replace("/app/adapter", str(tmp_path)).replace("/app/logs", str(tmp_path)))
    # 宿主仅验证 Supervisor 进程组，真实凭据交接由隔离 Linux 用例覆盖。
    entry = tmp_path / "launcher/__main__.py"
    entry.write_text(entry.read_text().replace("    restore_credential(ROOT)", "    pass"))
    run = tmp_path / "run"
    run.mkdir()
    env = tmp_path / ".venv"
    site = env / f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
    (site / "aidev_agent_adapter").mkdir(parents=True)
    (site / "aidev_agent_adapter/cli.py").write_text("pass")
    metadata = site / "aidev_agent_adapter-0.2.93rc94.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").touch()
    (env / "bin").mkdir()
    (env / "bin/python").symlink_to(sys.executable)
    cli = env / "bin/aidev-agent-adapter"
    cli.write_text("#!/bin/sh\necho $$ >> ../registered; exec sleep 60")
    cli.chmod(0o755)
    for directory in (env, run):
        (directory / ".digest").write_text(json.dumps("a" * 64))
    (run / "manifest.json").write_text(
        json.dumps(dict(schema_version=1, launcher_contract_version=1, version="0.2.93rc94", default_impl="python"))
    )
    (tmp_path / "bundle").mkdir()
    (tmp_path / "bundle/0.2.93rc95.zip").write_bytes(b"candidate")
    return tmp_path


def test_restart_limit(root):
    assert [record_start(root, t) for t in range(3)] == [0, 1, 2]
    with pytest.raises(RuntimeError):
        record_start(root, 299)
    assert record_start(root, 300) == 2


def test_local_version(root):
    assert installed_version(root / "run") == "0.2.93rc94"
    (root / "run/manifest.json").unlink()
    with pytest.raises(ValueError):
        installed_version(root / "run")


def wait_for_pid(root, count):
    path = root / "registered"
    for _ in range(100):
        if path.exists() and len(lines := path.read_text().splitlines()) == count:
            return int(lines[-1])
        time.sleep(0.1)
    pytest.fail("Runner did not start")


@pytest.mark.skipif(not shutil.which("supervisord"), reason="requires supervisord")
def test_restart_and_shutdown(root):
    with subprocess.Popen(["supervisord", "-n", "-c", root / "supervisord.conf"], cwd=root) as supervisor:
        try:
            pid = wait_for_pid(root, 1)
            for index, sig in enumerate((signal.SIGTERM, signal.SIGKILL), 2):
                time.sleep(1.2)
                os.kill(pid, sig)
                new_pid = wait_for_pid(root, index)
                assert new_pid != pid
                pid = new_pid
        finally:
            supervisor.terminate()
            supervisor.wait(timeout=20)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert len((root / "registered").read_text().splitlines()) == 3


def test_surviving_engine_blocks_new_runner(root, monkeypatch):
    group = os.getpgrp()
    (root / ".runner-group").write_text(str(group))
    monkeypatch.setattr(os, "getpgrp", os.getpid)
    with pytest.raises(RuntimeError, match="previous Adapter"):
        claim_group(root)
    assert (root / ".runner-group").read_text() == str(group)
