import asyncio

import pytest
from aidev_agent_adapter.runtimes.pi.adapter import PiAdapter
from aidev_agent_adapter.services.adapter import Adapter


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
