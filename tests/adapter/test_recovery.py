import json
import os
from unittest.mock import Mock

import pytest
from launcher import diagnostics, recovery


@pytest.fixture
def interrupted(tmp_path, monkeypatch):
    monkeypatch.setenv("SANDBOX_ID", "12")
    claims = dict(sandbox="12", operation="op", epoch=1, target="1.2.3", sha256="a" * 64, launcher_contract_version=1)
    receipt = tmp_path / ".upgrade.json"
    receipt.write_text(json.dumps(dict(phase="attempted", claims=claims)))
    return receipt, claims


@pytest.mark.parametrize("phase", ["preparing", "attempted"])
def test_switched_tree_never_reinstalls(interrupted, monkeypatch, phase):
    receipt, data = interrupted
    receipt.write_text(json.dumps(dict(phase=phase, claims=data)))
    run = receipt.parent / "run"
    run.mkdir()
    (run / ".digest").write_text(json.dumps(data["sha256"]))
    monkeypatch.setattr(recovery, "ensure_environment", Mock())
    monkeypatch.setattr(recovery, "installed_version", lambda _: data["target"])
    install = Mock()
    monkeypatch.setattr(recovery, "install", install)
    recovery.recover(receipt.parent)
    assert json.loads(receipt.read_bytes())["phase"] == "attempted"
    install.assert_not_called()


def test_ordinary_start_offline(tmp_path, monkeypatch):
    (tmp_path / "bundle").mkdir()
    (tmp_path / "bundle/1.2.3.zip").touch()
    monkeypatch.setattr(recovery, "ensure_environment", Mock())
    recovery.recover(tmp_path)
    assert not (tmp_path / ".upgrade.json").exists()


def test_pid_reuse_and_stale_snapshot_are_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics, "ensure_environment", lambda _: None)
    monkeypatch.setattr(diagnostics, "installed_version", lambda _: "1.0.0")
    monkeypatch.setattr(diagnostics, "start_ticks", lambda _: 5)
    monkeypatch.setattr(diagnostics.time, "time", lambda: 1000)
    (tmp_path / ".runner-group").write_text(str(os.getpgrp()))
    snapshot = dict(
        updated_at=999,
        pid=os.getpid(),
        epoch=1,
        start_ticks=5,
        connection="connected",
        last_ack=999,
        tasks=1,
        activity=999,
        framework="pi",
        version="1.0.0",
    )
    for values, code in ((snapshot, 0), (dict(snapshot, start_ticks=4), 2), (dict(snapshot, updated_at=0), 2)):
        (tmp_path / "status.json").write_text(json.dumps(values))
        state, actual = diagnostics.status(tmp_path)
        assert actual == code
        assert ("tasks" in state) == (code == 0)


def test_log_rotation_and_lock(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(diagnostics, "LOGS", tmp_path)
    monkeypatch.setattr(diagnostics, "LIMIT", 100)
    monkeypatch.setattr(diagnostics, "check", lambda path, directory=False: check_local(path, directory))
    for index in range(7):
        diagnostics.write_line(
            "errors.jsonl", json.dumps(dict(at=index, component="adapter", stage="started", error=None))
        )
    before = set(tmp_path.iterdir())
    assert diagnostics.main(tmp_path, ["errors", "--json", "--limit", "2"]) == 0
    assert [json.loads(line)["at"] for line in capsys.readouterr().out.splitlines()] == [6, 5]
    assert set(tmp_path.iterdir()) == before
    assert len(before) == 5
    (tmp_path / "adapter.log").symlink_to(tmp_path / "errors.jsonl")
    with pytest.raises(PermissionError):
        diagnostics.write_line("adapter.log", "invalid")


def check_local(path, directory=False):
    if path.is_symlink() or (path.stat().st_mode & 0o777) != (0o700 if directory else 0o600):
        raise PermissionError


def test_interrupted_install_preserves_sequence(interrupted, monkeypatch):
    receipt, _ = interrupted
    receipt.write_text(json.dumps(dict(json.loads(receipt.read_bytes()), phase="preparing")))
    install = Mock(side_effect=OSError)
    monkeypatch.setattr(recovery, "install", install)
    monkeypatch.setattr(recovery, "event", Mock())
    for attempt in (1, 2):
        with pytest.raises(OSError):
            recovery.recover(receipt.parent)
        assert json.loads(receipt.read_bytes())["started_installs"] == attempt
    with pytest.raises(RuntimeError):
        recovery.recover(receipt.parent)
    assert install.call_count == 2


def test_events_require_later_ack_and_same_component():
    event = dict(at=100, component="adapter", stage="disconnected")
    current = dict(connection="connected", last_ack=101)
    assert diagnostics.event_state(event, current) == "recovered"
    assert diagnostics.event_state(dict(event, component="engine"), current) == "historical"
    assert diagnostics.event_state(event, dict(current, last_ack=100)) == "unknown"
    assert diagnostics.event_state(event, {}) == "unknown"


def test_doctor_is_offline_and_read_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(diagnostics, "LOGS", tmp_path)
    assert diagnostics.main(tmp_path, ["doctor", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["installed"] == "invalid"
    assert not hasattr(diagnostics, "online")
    assert not list(tmp_path.iterdir())


def test_follow_rotation_and_redact(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics, "LOGS", tmp_path)
    monkeypatch.setattr(diagnostics, "check", check_local)
    diagnostics.write_line("adapter.log", "before")
    stream = diagnostics.log_rows("adapter.log", 1, True)
    assert next(stream) == b"before\n"
    (tmp_path / "adapter.log").rename(tmp_path / "adapter.log.1")
    diagnostics.write_line("adapter.log", "url?token=fictional")
    assert diagnostics.safe_line(next(stream)) == "[redacted]"
    stream.close()


def test_diagnostics_truncated_and_lock_timeout(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(diagnostics, "LOGS", tmp_path)
    monkeypatch.setattr(diagnostics, "check", check_local)
    diagnostics.write_line("errors.jsonl", json.dumps(dict(at=1, component="launcher", stage="failed", error="oom")))
    diagnostics.write_line("errors.jsonl", "{")
    assert diagnostics.main(tmp_path, ["errors", "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["at"] == 1 and "invalid event skipped" in captured.err
    monkeypatch.setattr(diagnostics.fcntl, "flock", Mock(side_effect=BlockingIOError))
    with pytest.raises(TimeoutError):
        diagnostics.write_line("errors.jsonl", "ignored")


@pytest.mark.parametrize("field", ["sandbox", "epoch", "phase", "sha256", "target", "launcher_contract_version"])
def test_invalid_receipt_never_installs(interrupted, monkeypatch, field):
    receipt, claims = interrupted
    claims[field] = True if field in ("epoch", "launcher_contract_version") else "invalid"
    receipt.write_text(json.dumps(dict(phase="bad" if field == "phase" else "preparing", claims=claims)))
    before = receipt.read_bytes()
    install = Mock()
    monkeypatch.setattr(recovery, "install", install)
    with pytest.raises(ValueError):
        recovery.recover(receipt.parent)
    assert before == receipt.read_bytes()
    install.assert_not_called()


def test_local_install_then_restart_without_gateway(interrupted, monkeypatch):
    receipt, claims = interrupted
    receipt.write_text(json.dumps(dict(phase="preparing", claims=claims)))

    def install(root, archive, digest, version):
        assert json.loads(receipt.read_bytes())["started_installs"] == 1
        assert archive.name == "1.2.3.zip" and version == claims["target"]
        stage = root / "run.next"
        stage.mkdir()
        (stage / ".digest").write_text(json.dumps(digest))

    monkeypatch.setattr(recovery, "install", install)
    monkeypatch.setattr(recovery, "event", Mock())
    monkeypatch.setattr(recovery, "probe", Mock())
    monkeypatch.setattr(recovery, "ensure_environment", Mock())
    monkeypatch.setattr(recovery, "installed_version", lambda _: claims["target"])
    recovery.recover(receipt.parent)
    assert json.loads(receipt.read_bytes())["phase"] == "attempted"
    recovery.recover(receipt.parent)
    recovery.probe.assert_called_once()
