"""进程信号收敛、独立进程组启动与整组清理工具。"""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from acp.transports import default_environment

from .runtime_log import record

_STDERR_READ_CHUNK = 4096
_STDERR_MAX_BYTES = 8192
_STDERR_SAFE_SIGNATURES: tuple[tuple[str, str], ...] = (
    ("adapter mcp", "mcp_error"),
    ("cannot find module", "module_missing"),
    ("eacces", "permission_denied"),
    ("permission denied", "permission_denied"),
    ("enoent", "file_not_found"),
    ("syntaxerror", "syntax_error"),
    ("heap out of memory", "oom"),
    ("memoryerror", "oom"),
)


class BoundedStderrCollector:
    """后台持续排干子进程 stderr，防止管道阻塞并仅保留受限尾部用于安全错误分类。"""

    def __init__(self, stream: asyncio.StreamReader | None, *, max_bytes: int = _STDERR_MAX_BYTES):
        self._stream = stream
        self._max_bytes = max(256, max_bytes)
        self._buffer = bytearray()
        self._tail_window = ""
        self._hint: str | None = None
        self.total_bytes = 0
        self.truncated = False
        self._task: asyncio.Task[None] | None = asyncio.create_task(self._drain()) if stream is not None else None

    def _scan_hint(self, chunk: bytes) -> None:
        if self._hint is not None:
            return
        text = self._tail_window + chunk.decode("utf-8", errors="ignore").casefold()
        for needle, label in _STDERR_SAFE_SIGNATURES:
            if needle in text:
                self._hint = label
                self._tail_window = ""
                return
        self._tail_window = text[-64:]

    async def _drain(self) -> None:
        assert self._stream is not None
        try:
            while chunk := await self._stream.read(_STDERR_READ_CHUNK):
                self.total_bytes += len(chunk)
                self._scan_hint(chunk)
                record("stderr", component="engine", error=self._hint)
                if len(chunk) >= self._max_bytes:
                    self._buffer = bytearray(chunk[-self._max_bytes :])
                    self.truncated = True
                    continue
                self._buffer.extend(chunk)
                overflow = len(self._buffer) - self._max_bytes
                if overflow > 0:
                    del self._buffer[:overflow]
                    self.truncated = True
        except (asyncio.CancelledError, OSError, ValueError):
            return

    def sanitized_hint(self) -> str | None:
        """仅返回白名单错误分类标签，绝不暴露原始 stderr、路径、凭据或用户输入。"""
        return self._hint

    async def wait_drained(self, *, timeout: float = 0.2) -> None:
        """等待后台排空自然到达 EOF（最多 timeout 秒），不提前取消读取任务。"""
        task = self._task
        if task is None or task.done():
            return
        with suppress(TimeoutError, Exception):
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)

    async def close(self, *, drain_timeout: float = 0.2) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        try:
            if not task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=drain_timeout)
                except (TimeoutError, Exception):
                    task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        except BaseException:
            if not task.done():
                task.cancel()
            raise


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


def _is_isolated_group_leader(pid: object) -> bool:
    if type(pid) is not int or pid <= 1:
        return False
    own_pgrp = os.getpgrp()
    if pid == own_pgrp:
        return False
    try:
        return os.getpgid(pid) == pid
    except (ProcessLookupError, PermissionError, OSError):
        return False


def signal_process_group(pid: int, sig: int) -> None:
    """向独立进程组发送信号；永不误杀当前进程组，无法定位进程组时安全回退单进程信号。"""
    if type(pid) is not int or pid <= 1:
        return
    own_pgrp = os.getpgrp()
    if pid == own_pgrp:
        with suppress(ProcessLookupError, PermissionError):
            os.kill(pid, sig)
        return
    try:
        pgid = os.getpgid(pid)
    except (ProcessLookupError, PermissionError, OSError):
        pgid = pid
    if pgid == own_pgrp:
        with suppress(ProcessLookupError, PermissionError):
            os.kill(pid, sig)
        return
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        with suppress(ProcessLookupError, PermissionError):
            os.kill(pid, sig)


def _signal_target(process: Any, sig: int) -> None:
    pid = getattr(process, "pid", None)
    if type(pid) is int and pid > 1:
        signal_process_group(pid, sig)
        return
    if sig == signal.SIGKILL:
        kill = getattr(process, "kill", None)
        if callable(kill):
            with suppress(ProcessLookupError, PermissionError):
                kill()
        return
    terminate = getattr(process, "terminate", None) or getattr(process, "kill", None)
    if callable(terminate):
        with suppress(ProcessLookupError, PermissionError):
            terminate()


def _abort_stdin_transport(stdin: Any) -> None:
    transport = getattr(stdin, "transport", None)
    abort = getattr(transport, "abort", None)
    if callable(abort):
        with suppress(Exception):
            abort()
            return
    with suppress(Exception):
        stdin.close()


async def _close_stdin(process: Any, *, timeout: float = 0.0) -> None:
    stdin = getattr(process, "stdin", None)
    if stdin is None:
        return
    try:
        stdin.write_eof()
    except (AttributeError, OSError, RuntimeError):
        with suppress(Exception):
            stdin.close()

    async def _flush_and_close() -> None:
        with suppress(Exception):
            await stdin.drain()
        with suppress(Exception):
            stdin.close()
        with suppress(Exception):
            await stdin.wait_closed()

    if timeout <= 0:
        _abort_stdin_transport(stdin)
        return
    try:
        await asyncio.wait_for(_flush_and_close(), timeout=timeout)
    except TimeoutError:
        _abort_stdin_transport(stdin)


async def _reap_straggler_group(pgid: int, *, grace: float = 0.5) -> None:
    """领头进程退出后，清理同一独立进程组中残留的子/孙进程。"""
    if pgid <= 1 or pgid == os.getpgrp():
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    deadline = asyncio.get_running_loop().time() + grace
    while True:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            return
        if asyncio.get_running_loop().time() >= deadline:
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(pgid, signal.SIGKILL)
            return
        await asyncio.sleep(0.05)


async def _wait_after_kill(process: Any, *, timeout: float = 2.0) -> None:
    """SIGKILL 后在有限预算内等待进程退出；若因暂停读取的管道导致 wait 阻塞，关闭底层 transport 收尾。"""
    try:
        await asyncio.wait_for(process.wait(), timeout=timeout)
    except TimeoutError:
        transport = getattr(process, "_transport", None)
        close = getattr(transport, "close", None)
        if callable(close):
            with suppress(Exception):
                close()
            with suppress(TimeoutError, Exception):
                await asyncio.wait_for(process.wait(), timeout=0.5)


async def terminate_process_group(
    process: Any,
    *,
    stdin_timeout: float = 0.0,
    term_timeout: float = 5.0,
    kill_timeout: float = 2.0,
    close_stdin: bool = False,
    force_kill: bool = False,
    isolated: bool = False,
) -> None:
    """终止引擎子进程及其独立进程组：先 SIGTERM 等待，超时升级 SIGKILL，并清扫残留孙进程。"""
    pid = getattr(process, "pid", None)
    has_own_group = _is_isolated_group_leader(pid) or (
        isolated and type(pid) is int and pid > 1 and pid != os.getpgrp()
    )
    try:
        if process.returncode is None:
            if close_stdin:
                loop = asyncio.get_running_loop()
                stdin_budget = stdin_timeout if stdin_timeout > 0 else 0.0
                deadline = loop.time() + stdin_budget
                await _close_stdin(process, timeout=stdin_budget)
                if stdin_budget > 0 and process.returncode is None:
                    remaining = deadline - loop.time()
                    if remaining > 0:
                        with suppress(TimeoutError):
                            await asyncio.wait_for(process.wait(), timeout=remaining)
            if process.returncode is None:
                if force_kill:
                    _signal_target(process, signal.SIGKILL)
                    await _wait_after_kill(process, timeout=kill_timeout)
                else:
                    _signal_target(process, signal.SIGTERM)
                    try:
                        await asyncio.wait_for(process.wait(), timeout=term_timeout)
                    except TimeoutError:
                        _signal_target(process, signal.SIGKILL)
                        await _wait_after_kill(process, timeout=kill_timeout)
        if has_own_group and type(pid) is int:
            await _reap_straggler_group(pid)
    except asyncio.CancelledError:
        if process.returncode is None:
            _signal_target(process, signal.SIGKILL)
        elif has_own_group and type(pid) is int:
            signal_process_group(pid, signal.SIGKILL)
        raise


@asynccontextmanager
async def spawn_isolated_stdio_transport(
    command: str,
    *args: str,
    env: Mapping[str, str] | None = None,
    cwd: str | Path | None = None,
    stderr: int | None = asyncio.subprocess.PIPE,
    limit: int | None = None,
    shutdown_timeout: float = 2.0,
) -> AsyncIterator[tuple[asyncio.StreamReader, asyncio.StreamWriter, asyncio.subprocess.Process]]:
    """以独立进程组（start_new_session=True）启动 stdio ACP 子进程，并在退出时整组清场。"""
    merged_env = dict(default_environment())
    if env:
        merged_env.update(env)
    kwargs: dict[str, Any] = {
        "stdin": asyncio.subprocess.PIPE,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": stderr,
        "env": merged_env,
        "cwd": str(cwd) if cwd is not None else None,
        "start_new_session": True,
    }
    if limit is not None:
        kwargs["limit"] = limit
    process = await asyncio.create_subprocess_exec(command, *args, **kwargs)
    if process.stdout is None or process.stdin is None:
        await terminate_process_group(process, force_kill=True, isolated=True)
        raise RuntimeError("spawn_isolated_stdio_transport requires stdout/stdin pipes")
    try:
        yield process.stdout, process.stdin, process
    finally:
        await terminate_process_group(
            process,
            stdin_timeout=shutdown_timeout,
            term_timeout=shutdown_timeout,
            close_stdin=True,
            isolated=True,
        )
