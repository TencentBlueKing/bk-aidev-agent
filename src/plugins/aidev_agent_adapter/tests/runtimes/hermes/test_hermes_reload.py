import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from acp.schema import LoadSessionResponse, SetSessionConfigOptionResponse
from aidev_agent_adapter.runtimes.hermes import acp, gateway
from aidev_agent_adapter.services.adapter import Adapter
from aidev_agent_adapter.services.config_sync import Snapshot


def model_options(model):
    return [{"id": "model", "name": "Model", "type": "select", "currentValue": model, "options": []}]


@pytest.mark.parametrize("managed", [True, False])
@pytest.mark.parametrize("current", ["custom:bkaidev:previous", "custom:bkaidev:target", "target"])
@pytest.mark.parametrize("accepted", [True, False])
async def test_hermes_restores_model_before_dispatch(settings, tmp_path, monkeypatch, managed, current, accepted):
    settings.engine = "hermes"
    if managed:
        settings.hermes_gateway_command = ["hermes", "gateway"]
    settings.platform_model = True
    settings.source_revision = "draft"
    snapshot = Snapshot(tmp_path, "revision", "hermes", model_code="target")
    target = "custom:bkaidev:target"
    change = managed or current == "custom:bkaidev:previous"
    session = "existing-session"
    conn = SimpleNamespace(
        load_session=AsyncMock(return_value=LoadSessionResponse(configOptions=model_options(current))),
        set_config_option=AsyncMock(
            return_value=SetSessionConfigOptionResponse(configOptions=model_options(target if accepted else current))
        ),
        new_session=AsyncMock(),
    )
    async with Adapter(settings, snapshot) as adapter:
        monkeypatch.setattr(adapter, "_ensure_connected", AsyncMock(return_value=conn))
        prompt = AsyncMock(return_value=SimpleNamespace(stop_reason="end_turn"))
        monkeypatch.setattr(adapter, "_prompt", prompt)
        await adapter.submit("run", "thread", "hello", remote_session_id=session, require_existing=True)
        events = [item["event"] async for item in adapter.events("run")]
        conn.new_session.assert_not_awaited()
        conn.load_session.assert_awaited_once()
        if change:
            conn.set_config_option.assert_awaited_once_with(config_id="model", session_id=session, value=target)
        else:
            conn.set_config_option.assert_not_awaited()
        if change and not accepted and current == "custom:bkaidev:previous":
            assert events[-1]["code"] == "ACP_NOT_DISPATCHED"
            prompt.assert_not_awaited()
        else:
            assert events[-1]["type"] == "RUN_FINISHED"
            prompt.assert_awaited_once()


@pytest.mark.parametrize("has_history", [True, False])
async def test_hermes_refreshes_profile_before_gateway(settings, tmp_path, monkeypatch, has_history):
    settings.hermes_gateway_command = ["hermes", "gateway"]
    settings.config_source = "agent_info"
    source = tmp_path / "snapshot"
    source.mkdir()
    (source / "SOUL.md").write_text("new prompt")
    home = settings.state_root / "hermes-runtime"
    home.mkdir(parents=True)
    if has_history:
        (home / "state.db").write_bytes(b"existing")
    calls = []

    async def spawn(*cmd, env, **kwargs):
        assert env["HERMES_HOME"] == str(home)
        assert (home / "SOUL.md").read_text() == "new prompt"
        calls.append(cmd)
        return SimpleNamespace(wait=AsyncMock(return_value=0), returncode=0)

    @asynccontextmanager
    async def start(*args, **kwargs):
        calls.append("gateway")
        raise RuntimeError("stop at gateway")
        yield

    monkeypatch.setattr(gateway, "wrap_engine_command", lambda command: command)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(acp, "managed_gateway", start)
    with pytest.raises(RuntimeError, match="stop at gateway"):
        async with acp.HermesACP().connect(settings, Snapshot(source, "rev", "hermes"), tmp_path, {}, None):
            pytest.fail("unexpected ACP connection")
    expected = [("hermes", "sessions", "refresh-prompts")] if has_history else []
    assert calls == [*expected, "gateway"]
    if has_history:
        assert (home / "state.db").read_bytes() == b"existing"


async def test_refresh_command_failure_blocks_registration(monkeypatch, tmp_path):
    failed = SimpleNamespace(wait=AsyncMock(return_value=1), returncode=1)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=failed))
    with pytest.raises(RuntimeError, match="prompt refresh failed"):
        await gateway.refresh_prompts("hermes", tmp_path, {})


async def test_refresh_command_cancel_reaps_process(monkeypatch, tmp_path):
    waiting = asyncio.Event()
    process = SimpleNamespace(returncode=None, kill=lambda: setattr(process, "returncode", -9))

    async def wait():
        if process.returncode is None:
            waiting.set()
            await asyncio.Future()
        return process.returncode

    process.wait = AsyncMock(side_effect=wait)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    task = asyncio.create_task(gateway.refresh_prompts("hermes", tmp_path, {}))
    await asyncio.wait_for(waiting.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert process.returncode == -9 and process.wait.await_count == 2
