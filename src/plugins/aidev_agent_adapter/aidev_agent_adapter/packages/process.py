"""Allow a Linux container's PID 1 to unwind async runtime cleanup on SIGTERM."""

import asyncio
import signal
from contextlib import suppress


async def run_until_terminated(operation):
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    stopping = False

    def terminate():
        nonlocal stopping
        if not stopping:
            stopping = True
            task.cancel()

    with suppress(NotImplementedError):
        loop.add_signal_handler(signal.SIGTERM, terminate)
    try:
        return await operation
    except asyncio.CancelledError:
        if not stopping:
            raise
    finally:
        with suppress(NotImplementedError):
            loop.remove_signal_handler(signal.SIGTERM)
