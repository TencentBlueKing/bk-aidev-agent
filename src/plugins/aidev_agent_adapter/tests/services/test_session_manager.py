import asyncio
from contextlib import AsyncExitStack
from unittest.mock import AsyncMock, Mock

import pytest
from aidev_agent_adapter.runtimes.pi.adapter import PiAdapter
from aidev_agent_adapter.services.adapter import Adapter
from aidev_agent_adapter.services.managed import enter_generation


@pytest.mark.parametrize("adapter_type", [Adapter, PiAdapter])
async def test_stop_disconnect_and_replay(settings, adapter_type):
    manager = adapter_type(settings, None)
    stopping = asyncio.Event()
    terminal = asyncio.Event()

    async def turn():
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            stopping.set()
            await terminal.wait()
            manager.journal.abort("run", "CANCELLED", "confirmed")

    manager.journal.claim("run", "thread", {"text": "hello"})
    manager._track_turn("run", asyncio.create_task(turn()))
    stop = asyncio.create_task(manager.cancel("run"))
    await asyncio.wait_for(stopping.wait(), 1)
    stop.cancel()
    await asyncio.gather(stop, return_exceptions=True)
    assert not manager.journal.terminal("run")
    terminal.set()
    await manager.cancel("run")
    events = [row async for row in manager.events("run")]
    assert [row["event"]["type"] for row in events] == ["RUN_STARTED", "RUN_ERROR"]
    assert [row async for row in manager.events("run", events[0]["sequence"])] == events[1:]
    assert not manager._run_signals
    await manager.close()


@pytest.mark.parametrize("adapter_type", [Adapter, PiAdapter])
async def test_cancel_before_first_tick(settings, adapter_type):
    manager = adapter_type(settings, None)
    manager.journal.claim("run", "thread", {"text": "hello"})
    manager._track_turn("run", asyncio.create_task(asyncio.sleep(1)))
    await manager.cancel("run")
    assert manager.journal.terminal("run")
    assert not manager.journal.claim("run", "thread", {"text": "hello"})
    assert not manager._tasks
    await manager.close()


@pytest.mark.parametrize("adapter_type", [Adapter, PiAdapter])
async def test_generation_releases_resources_when_stop_fails(settings, adapter_type):
    with pytest.raises(RuntimeError, match="stop failed"):
        async with AsyncExitStack() as stack:
            adapter = await enter_generation(stack, settings, None, adapter_type)
            adapter._stop_turns = AsyncMock(side_effect=RuntimeError("stop failed"))
            adapter._release_runtime = AsyncMock(wraps=adapter._release_runtime)
            adapter.journal.close = Mock(wraps=adapter.journal.close)
    await adapter.close()
    adapter._release_runtime.assert_awaited_once()
    adapter.journal.close.assert_called_once()
    assert not adapter.can_reuse_configuration()


async def test_turn_lock_is_scoped_to_thread(settings):
    async with Adapter(settings, None) as adapter:

        async def enter(thread):
            async with adapter._serial_turn(thread):
                return thread

        async with adapter._serial_turn("first"):
            queued = asyncio.create_task(enter("first"))
            assert await asyncio.wait_for(enter("second"), 1) == "second"
            assert not queued.done()
        assert await asyncio.wait_for(queued, 1) == "first"


@pytest.mark.parametrize("adapter_type", [Adapter, PiAdapter])
async def test_close_interrupts_stop_grace_period(settings, adapter_type):
    adapter = adapter_type(settings, None)
    stopping = asyncio.Event()
    terminal = []

    async def turn():
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            stopping.set()
            await asyncio.sleep(30)

    adapter.journal.claim("run", "thread", {"text": "hello"})
    adapter.journal.mark_dispatched("run")
    adapter._track_turn("run", asyncio.create_task(turn()))
    adapter._release_runtime = AsyncMock(wraps=adapter._release_runtime)
    close_journal = adapter.journal.close

    def record_close():
        terminal.extend(adapter.journal.replay("run"))
        close_journal()

    adapter.journal.close = record_close
    stop = asyncio.create_task(adapter.cancel("run"))
    await asyncio.wait_for(stopping.wait(), 1)
    await asyncio.wait_for(adapter.close(), 1)
    await stop
    adapter._release_runtime.assert_awaited_once()
    assert terminal[-1]["event"]["code"] == "EXECUTION_UNKNOWN"
    assert not adapter._tasks and not adapter._stop_requests
