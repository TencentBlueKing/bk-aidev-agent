import asyncio
import json
from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aidev_agent_adapter.packages import runtime_log
from aidev_agent_adapter.protocols.models import load_settings
from aidev_agent_adapter.runtimes.openclaw import runner
from aidev_agent_adapter.runtimes.runner_base import BaseRuntimeRunner
from aidev_agent_adapter.services import lifecycle
from aidev_agent_adapter.services.proxies.credentials import CredentialStore


def test_restart_version_and_rejected_refresh(tmp_path, monkeypatch):
    monkeypatch.setenv("AIDEV_ADAPTER_SUPERVISED", "1")
    monkeypatch.setenv("AIDEV_HANDOFF_ID", "fake")
    monkeypatch.setenv("AIDEV_CREDENTIAL_VERSION", "3")
    monkeypatch.setenv("AIDEV_ACCESS_TOKEN", "fictional")
    profile = tmp_path / "config"
    profile.write_text(
        json.dumps(
            dict(
                endpoint="https://example.org",
                agent_code="a",
                agent_app_code="app",
                tenant_id="t",
                version="draft",
                engine="pi",
                root=str(tmp_path),
            )
        )
    )
    settings = load_settings(profile)
    assert settings._credential_version == 3
    store = CredentialStore("fictional")
    persist = Mock()
    monkeypatch.setattr(store, "_persist_version", persist)
    refresh = BaseRuntimeRunner.make_credential_refresher(store, SimpleNamespace(settings=settings))
    assert refresh("fictional", 3)
    for token in ("x" * 8193, "界" * 3000, "\n", "bad\0value", "\ud800"):
        assert not refresh(token, 4)
        assert store.apply_reload_token(token, version=4) == "fictional"
    assert not refresh("old", 2)
    persist.assert_not_called()
    assert store.version == settings._credential_version == 3


def test_runtime_status_and_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("AIDEV_ADAPTER_SUPERVISED", "1")
    monkeypatch.setattr(lifecycle, "ROOT", tmp_path)
    event = Mock()
    monkeypatch.setattr(lifecycle, "record", event)
    status = lifecycle.RuntimeStatus(SimpleNamespace(settings=SimpleNamespace(engine="pi")), 4)
    status.update("started", 1)
    status.update("heartbeat")
    status.update("disconnected")
    snapshot = json.loads((tmp_path / "status.json").read_bytes())
    assert snapshot["connection"] == "disconnected" and snapshot["tasks"] == 1 and snapshot["epoch"] == 4
    assert snapshot["last_ack"] >= snapshot["activity"]
    event.assert_called_with("disconnected", error="connection_lost")
    monkeypatch.setattr(lifecycle, "atomic", Mock(side_effect=OSError))
    status.update("finished", 0)
    event.assert_any_call("snapshot", error="write_failed")


def test_engine_error_after_output_and_disk_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AIDEV_ADAPTER_SUPERVISED", "1")
    monkeypatch.setattr(runtime_log, "LOGS", tmp_path)
    monkeypatch.setattr(runtime_log, "check", lambda *args: None)
    monkeypatch.setattr(runtime_log, "_last_warning", -100)
    monkeypatch.setattr(runtime_log, "_last_engine_error", -100)
    monkeypatch.setattr(runtime_log, "_last_engine", -100)
    monkeypatch.setattr(runtime_log, "LIMIT", 100)
    runtime_log.record("stderr", component="engine")
    for _ in range(2):
        runtime_log.record("stderr", component="engine", error="oom")
    assert json.loads((tmp_path / "errors.jsonl").read_bytes())["error"] == "oom"
    assert (tmp_path / "engine.log.1").exists()
    monkeypatch.setattr(runtime_log, "write_line", Mock(side_effect=OSError))
    for _ in range(2):
        runtime_log.record("registered")
    assert capsys.readouterr().err.count("unavailable") == 1


async def test_gateway_pipe_closed_even_when_termination_fails(monkeypatch):
    process = SimpleNamespace(stderr=object())
    create = AsyncMock(return_value=process)
    monkeypatch.setattr(runner.asyncio, "create_subprocess_exec", create)
    monkeypatch.setattr(runner, "wrap_engine_command", lambda command: command)
    monkeypatch.setattr(runner, "terminate_process_group", AsyncMock(side_effect=OSError))
    collector = Mock(return_value=SimpleNamespace(close=AsyncMock()))
    monkeypatch.setattr(runner, "BoundedStderrCollector", collector)
    with pytest.raises(OSError):
        async with AsyncExitStack() as stack:
            gateway, _ = await runner._start_gateway(stack, SimpleNamespace(mounted_storage=False), "fake", {})
            assert gateway is process
    assert create.await_args.kwargs["stderr"] == asyncio.subprocess.PIPE
    collector.assert_called_once_with(process.stderr)
    collector.return_value.close.assert_awaited_once()
