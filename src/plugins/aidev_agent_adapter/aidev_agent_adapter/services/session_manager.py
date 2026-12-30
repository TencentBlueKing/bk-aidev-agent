"""ACP 和 Pi RPC 共用会话生命周期。连接断开只释放消费者，不终止原生轮次。"""

import asyncio
import inspect
import logging
import time
import weakref
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from typing import Any

from .journal import Journal
from ..protocols.models import Settings

logger = logging.getLogger(__name__)


class SessionManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._run_signals: dict[str, set[asyncio.Event]] = {}
        self.journal = Journal(settings.journal_path, settings.identity, on_event=self._notify_run)
        self._tasks: dict[str, asyncio.Task] = {}
        self._stop_requests: set[asyncio.Task] = set()
        self._unrecoverable: set[str] = set()
        self._on_session_bound: Callable[[str, str, str], Any] | None = None
        self._closed = False
        self._locks = weakref.WeakValueDictionary()
        self.cooldown: dict[str, float] = {}

    @asynccontextmanager
    async def _serial_turn(self, thread: str | None):
        """Pi 单进程用 None，其他引擎按线程排队。取消排队任务不消耗保护期。"""
        lock = self._locks.setdefault(thread, asyncio.Lock())
        async with lock:
            if thread is not None and thread in self.cooldown:
                delay = self.cooldown[thread] - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
                self.cooldown.pop(thread, None)
            yield

    def _defer_next_turn(self, thread: str, seconds: float):
        deadline = time.monotonic() + seconds
        self.cooldown[thread] = deadline

        def expire():
            if self.cooldown.get(thread) == deadline and time.monotonic() >= deadline:
                self.cooldown.pop(thread, None)

        asyncio.get_running_loop().call_later(seconds, expire)

    def _track_turn(self, run_id: str, task: asyncio.Task) -> None:
        self._tasks[run_id] = task

        def finished(done: asyncio.Task) -> None:
            if self._tasks.get(run_id) is done:
                self._tasks.pop(run_id)
                if done.cancelled() and done in self._stop_requests:
                    self.journal.abort(run_id, "CANCELLED_BEFORE_DISPATCH", "Request cancelled before dispatch")

        task.add_done_callback(finished)

    async def _stop_turns(self) -> None:
        pending = dict(self._tasks)
        for task in pending.values():
            if not task.cancelling():
                task.cancel()
        await asyncio.gather(*pending.values(), return_exceptions=True)
        for run_id in pending:
            self.journal.abort(run_id, "EXECUTION_UNKNOWN", "Adapter stopped")

    def set_session_bound_callback(self, callback: Callable[[str, str, str], Any] | None) -> None:
        self._on_session_bound = callback

    async def _emit_session_bound(self, thread_id: str, run_id: str, remote_session_id: str) -> None:
        callback = self._on_session_bound
        if callback is None:
            return
        try:
            result = callback(thread_id, run_id, remote_session_id)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            logger.warning("Failed to emit session.bound callback: error=%s", type(exc).__name__)

    def _notify_run(self, run_id: str) -> None:
        for signal in self._run_signals.get(run_id, ()):
            signal.set()

    async def events(self, run_id: str, after: int = 0):
        """断开消费者不会取消执行；每消费者独立 Event，防止重连并发丢失唤醒或泄漏。"""
        signal = asyncio.Event()
        waiters = self._run_signals.setdefault(run_id, set())
        waiters.add(signal)
        try:
            while True:
                signal.clear()
                batch = self.journal.replay(run_id, after)
                for envelope in batch:
                    after = envelope["sequence"]
                    yield envelope
                if batch:
                    continue
                if self.journal.terminal(run_id):
                    return
                with suppress(TimeoutError):
                    await asyncio.wait_for(signal.wait(), timeout=0.5)
        finally:
            waiters.discard(signal)
            if not waiters:
                self._run_signals.pop(run_id, None)

    async def cancel(self, run_id: str) -> None:
        task = self._tasks.get(run_id)
        if task and not task.done():
            # 只取消目标任务；由持有串行锁的任务向 ACP 发送 cancel。
            if not task.cancelling():
                self._stop_requests.add(task)
                task.add_done_callback(self._stop_requests.discard)
                task.cancel()
            # Runner 断连只结束等待，不能再次取消正在收取引擎终态的任务。
            await asyncio.wait({task})
