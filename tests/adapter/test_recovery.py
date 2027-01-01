import json
import os
from unittest.mock import Mock

import pytest
from launcher import diagnostics, recovery


@pytest.fixture
def interrupted(tmp_path, monkeypatch):
    monkeypatch.setenv("SANDBOX_ID", "12")
    monkeypatch.setattr(recovery.time, "sleep", lambda _: None)
    claims = dict(sandbox="12", operation="op", epoch=1, target="1.2.3", sha256="a" * 64, launcher_contract_version=1)
    receipt = tmp_path / ".upgrade.json"
    receipt.write_text(json.dumps(dict(phase="attempted", claims=claims)))
    return receipt, dict(claims, phase="attempted", action="keep")


@pytest.mark.parametrize(
    "field", ["epoch", "operation", "sandbox", "phase", "target", "sha256", "launcher_contract_version", "action"]
)
def test_mismatch_keeps_receipt(interrupted, field, monkeypatch):
    receipt, response = interrupted
    response[field] = True if field in ("epoch", "launcher_contract_version") else "wrong"
    original = receipt.read_bytes()
    monkeypatch.setattr(recovery, "request_decision", lambda _: response)
    with pytest.raises((RuntimeError, ValueError)):
        recovery.recover(receipt.parent)
    assert receipt.read_bytes() == original


@pytest.mark.parametrize("action", ["wait", "timeout", "stop", "install"])
def test_attempted_never_reinstalls(interrupted, action, monkeypatch):
    receipt, response = interrupted
    request = Mock(return_value=dict(response, action=action))
    if action == "timeout":
        request.side_effect = TimeoutError
    monkeypatch.setattr(recovery, "request_decision", request)
    install = Mock()
    monkeypatch.setattr(recovery, "install", install)
    with pytest.raises((RuntimeError, TimeoutError)):
        recovery.recover(receipt.parent)
    assert request.call_count == (3 if action in ("wait", "timeout") else 1)
    install.assert_not_called()
    assert receipt.exists()


def test_ordinary_start_offline(tmp_path, monkeypatch):
    request = Mock()
    monkeypatch.setattr(recovery, "request_decision", request)
    with pytest.raises(ValueError):
        recovery.recover(tmp_path)
    request.assert_not_called()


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
    receipt, response = interrupted
    receipt.write_text(json.dumps(dict(json.loads(receipt.read_bytes()), phase="preparing")))
    request = Mock(side_effect=[TimeoutError(), dict(response, phase="preparing", action="install", install_number=1)])
    monkeypatch.setattr(recovery, "request_decision", request)
    install = Mock(side_effect=OSError)
    monkeypatch.setattr(recovery, "install", install)
    with pytest.raises(OSError):
        recovery.recover(receipt.parent)
    assert [call.args[0]["started_installs"] for call in request.call_args_list] == [0, 0]
    assert json.loads(receipt.read_bytes())["started_installs"] == 1
    monkeypatch.setattr(
        recovery, "request_decision", lambda _: dict(response, phase="preparing", action="install", install_number=1)
    )
    with pytest.raises(ValueError):
        recovery.recover(receipt.parent)
    install.assert_called_once()


def test_events_require_later_ack_and_same_component():
    event = dict(at=100, component="adapter", stage="disconnected")
    current = dict(connection="connected", last_ack=101)
    assert diagnostics.event_state(event, current) == "recovered"
    assert diagnostics.event_state(dict(event, component="engine"), current) == "historical"
    assert diagnostics.event_state(event, dict(current, last_ack=100)) == "unknown"
    assert diagnostics.event_state(event, {}) == "unknown"


def test_doctor_is_offline_and_read_only(tmp_path, monkeypatch, capsys):
    online = Mock(side_effect=TimeoutError)
    monkeypatch.setattr(diagnostics, "online", online)
    monkeypatch.setattr(diagnostics, "LOGS", tmp_path)
    assert diagnostics.main(tmp_path, ["doctor", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["installed"] == "invalid"
    online.assert_not_called()
    assert diagnostics.main(tmp_path, ["doctor", "--online"]) == 2
    online.assert_called_once()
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


@pytest.mark.parametrize(
    "url",
    [
        "http://trusted/authorize",
        "https://other/authorize",
        "https://trusted/authorize?leak",
        "https://user@trusted/authorize",
    ],
)
def test_decision_rejects_untrusted_endpoint(monkeypatch, url):
    monkeypatch.setenv("CHANNEL_ADAPTER_URL", url)
    monkeypatch.setenv("CHANNEL_RUNNER_URL", "wss://trusted/runner")
    monkeypatch.setenv("AIDEV_ADAPTER_CONFIG", "{}")
    monkeypatch.setenv("CHANNEL_RUNNER_TICKET", "fixture")
    monkeypatch.setattr(recovery, "HTTPSConnection", lambda *a, **kw: pytest.fail("untrusted endpoint"))
    with pytest.raises(ValueError):
        recovery.request_decision({})


def test_online_diagnostics_reject_http_before_network(monkeypatch):
    monkeypatch.setenv("CHANNEL_ADAPTER_URL", "http://trusted/authorize/")
    connect = Mock(side_effect=AssertionError("network attempted"))
    monkeypatch.setattr(diagnostics.http.client, "HTTPConnection", connect)
    monkeypatch.setattr(diagnostics.http.client, "HTTPSConnection", connect)
    with pytest.raises(ValueError):
        diagnostics.online()
    connect.assert_not_called()
