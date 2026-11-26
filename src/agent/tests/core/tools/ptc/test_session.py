"""Runtime execution ledger and lost-response recovery against real processes."""

import os
import time

import pytest

from aidev_agent.core.tools.ptc.protocol import PtcError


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
