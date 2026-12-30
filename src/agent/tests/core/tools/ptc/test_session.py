"""Runtime execution ledger and lost-response recovery against real processes."""

import asyncio
import os
import time

import pytest

from aidev_agent.core.tools.ptc.protocol import PtcError, encode


class TestSession:
    @pytest.mark.parametrize("drop", [None, "start", "resume"])
    async def test_lost_response_never_reexecutes_tool(self, bridge, ptc_settings, session_factory, drop):
        bridge.drop_operation = drop
        manager = session_factory(ptc_settings)
        calls = []

        async def invoke(event):
            calls.append((event["call_id"], os.getpid()))
            return {"ok": True, "value": {"number": 7}}

        code = "from agent_tools import call\nresult = call('echo', {})['number']"
        event = await manager.execute("parent", code, {}, invoke)
        assert event["result"] == 7
        assert len(calls) == 1 and calls[0][1] == os.getpid()
        assert await manager.execute("parent", code, {}, invoke) == event
        assert len(calls) == 1
        assert manager._cached_bytes == len(encode(event))

    async def test_same_parent_with_changed_code_is_a_conflict(self, bridge, ptc_settings, session_factory):
        manager = session_factory(ptc_settings)
        await manager.execute("parent", "result = 1", {}, None)
        with pytest.raises(PtcError, match="different PTC code"):
            await manager.execute("parent", "result = 2", {}, None)

    async def test_closed_runtime_cannot_start(self, bridge, ptc_settings, session_factory):
        manager = session_factory(ptc_settings)
        manager.close()
        with pytest.raises(PtcError, match="Runtime has ended"):
            await manager.execute("parent", "result = 1", {}, None)

    async def test_runtime_execution_budget_preserves_cached_results(self, bridge, ptc_settings, session_factory):
        settings = ptc_settings.model_copy(update={"max_executions": 1})
        manager = session_factory(settings)
        first = await manager.execute("first", "result = 1", {}, None)
        with pytest.raises(PtcError, match="execution budget"):
            await manager.execute("second", "result = 2", {}, None)
        assert await manager.execute("first", "result = 1", {}, None) == first


async def test_exchange_is_bounded_by_remaining_budget(ptc_settings, session_factory):
    manager = session_factory(ptc_settings)
    seen = []

    async def exchange(request, timeout=None):
        seen.append((request["wait_seconds"], timeout))
        raise PtcError("TRANSPORT_UNCERTAIN", "dropped")

    manager.exchange = exchange
    request = {"execution_id": "e", "op": "attach", "op_id": "o", "wait_seconds": 20}
    with pytest.raises(PtcError, match="TIMEOUT|dropped"):
        await manager._exchange(request, time.monotonic() + 1.5)
    assert seen and all(wait <= 0.5 and timeout <= 2 for wait, timeout in seen)


async def test_lost_execution_does_not_poison_session(ptc_settings, session_factory):
    manager = session_factory(ptc_settings)
    original = manager.exchange

    async def lose_once(request, timeout=None):
        if request["op"] == "start" and request["code"] == "result = 1":
            raise PtcError("EXECUTION_LOST", "gone")
        return await original(request, timeout)

    manager.exchange = lose_once
    with pytest.raises(PtcError, match="gone"):
        await manager.execute("first", "result = 1", {}, None)
    assert (await manager.execute("second", "result = 2", {}, None))["result"] == 2


async def test_result_budget_failure_is_cached_without_restarting(bridge, ptc_settings, session_factory):
    settings = ptc_settings.model_copy(update={"max_cached_bytes": 1})
    manager = session_factory(settings)
    with pytest.raises(PtcError, match="result cache budget"):
        await manager.execute("parent", "result = 42", {}, None)
    count = len(bridge.requests)
    assert (await manager.execute("parent", "result = 42", {}, None))["type"] == "failed"
    assert len(bridge.requests) == count


async def test_result_budget_reuses_call_bytes_but_keeps_terminal_results(ptc_settings, session_factory):
    manager = session_factory(ptc_settings.model_copy(update={"max_cached_bytes": 2048}))

    async def invoke(event):
        return {"ok": True, "value": "测" * 200}

    code = "from agent_tools import call\ncall('echo', {})\ncall('echo', {})\nresult = 1"
    first = await manager.execute("first", code, {}, invoke)
    second = await manager.execute("second", code, {}, invoke)
    assert first["result"] == second["result"] == 1
    assert await manager.execute("first", code, {}, invoke) == first
    assert manager._cached_bytes == len(encode(first)) + len(encode(second))


@pytest.mark.parametrize("shortfall, resumes", [(1, 1), (0, 2)], ids=["second-call", "terminal"])
async def test_result_budget_enforces_peak_and_refunds_only_charged_calls(
    bridge, ptc_settings, session_factory, shortfall, resumes
):
    response = {"ok": True, "value": "x" * 600}
    limit = 2 * len(encode(response)) - shortfall
    manager = session_factory(ptc_settings.model_copy(update={"max_cached_bytes": limit}))

    async def invoke(event):
        return response

    code = "from agent_tools import call\ncall('echo', {})\ncall('echo', {})\nresult = 1"
    with pytest.raises(PtcError) as exc:
        await manager.execute("parent", code, {}, invoke)
    assert exc.value.code == "RESULT_BUDGET_EXCEEDED"
    assert sum(request["op"] == "resume" for request in bridge.requests) == resumes
    assert not manager._records["parent"].calls
    assert manager._cached_bytes == 0
    count = len(bridge.requests)
    replay = await manager.execute("parent", code, {}, invoke)
    assert replay["error"]["code"] == exc.value.code
    assert len(bridge.requests) == count


async def test_result_policy_lives_with_runtime_and_cannot_replay_raw_data(session_factory, ptc_settings):
    from aidev_agent.packages.security.redaction.operations import RedactionScope
    from aidev_agent.pydantic_models import SecurityRedactionSettings

    settings = SecurityRedactionSettings(known_sensitive_values="")
    manager = session_factory(ptc_settings)
    code = "result = 'ok'"
    await manager.execute("one", code, {}, None)
    with pytest.raises(PtcError, match="policy"):
        await manager.execute("one", code, {}, None, finalize=RedactionScope(settings))
    other = session_factory(ptc_settings)
    policy = other.bind_result_finalizer(RedactionScope(settings))
    policy.observe([{"password": "sample-credential"}])
    assert other.bind_result_finalizer(RedactionScope(settings)) is policy
    assert "sample-credential" not in policy.redact("sample-credential")
    other.close()
    assert policy.redact("sample-credential") == "sample-credential"


async def test_cancel_preserves_completed_sources_but_clears_execution_state(session_factory, ptc_settings):
    from aidev_agent.packages.security.redaction.operations import RedactionScope
    from aidev_agent.pydantic_models import SecurityRedactionSettings

    manager = session_factory(ptc_settings)
    policy = manager.bind_result_finalizer(RedactionScope(SecurityRedactionSettings(known_sensitive_values="")))
    ticket = "temporary-download-grant-5032"

    async def invoke(event):
        if event["name"] == "issue":
            return {"ok": True, "value": {"download_key": ticket, "password": "prod"}}
        assert ticket not in policy.redact(ticket)
        raise asyncio.CancelledError

    code = "from agent_tools import call\ncall('issue', {})\ncall('download', {})"
    with pytest.raises(asyncio.CancelledError):
        await manager.execute("parent", code, {}, invoke, finalize=policy)
    assert not manager._records["parent"].calls
    assert manager._cached_bytes == 0
    assert ticket not in policy.redact(ticket)
    assert policy({"title": "prod"}, truncated=frozenset()) == {"title": "prod"}
