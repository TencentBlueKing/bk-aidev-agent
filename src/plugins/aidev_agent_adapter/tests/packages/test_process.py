import asyncio
import signal

from aidev_agent_adapter.packages.process import run_until_terminated


async def test_sigterm_unwinds_runtime_cleanup_once(monkeypatch):
    loop = asyncio.get_running_loop()
    callbacks = {}
    monkeypatch.setattr(loop, "add_signal_handler", callbacks.__setitem__)
    monkeypatch.setattr(loop, "remove_signal_handler", callbacks.pop)
    cleaned = []

    async def runtime():
        try:
            loop.call_soon(callbacks[signal.SIGTERM])
            loop.call_soon(callbacks[signal.SIGTERM])
            await asyncio.Future()
        finally:
            await asyncio.sleep(0)
            cleaned.append(True)

    await asyncio.create_task(run_until_terminated(runtime()))
    assert cleaned == [True]
    assert not callbacks
