"""Own the gateway process in Hermes versions whose stock ACP is only a viewer."""

import asyncio
import json
import os
import stat
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from ...packages.isolation import engine_identity, wrap_engine_command

_STATUS_REQUEST = b'{"protocol":1,"verb":"status","id":1}\n'


async def _read_status(path: Path) -> dict:
    metadata = path.lstat()
    identity = engine_identity()
    expected_uid = identity[0] if identity is not None else os.getuid()
    if not stat.S_ISSOCK(metadata.st_mode) or metadata.st_uid != expected_uid or metadata.st_mode & 0o077:
        raise ValueError("unsafe Hermes gateway socket")
    reader, writer = await asyncio.open_unix_connection(path)
    try:
        writer.write(_STATUS_REQUEST)
        await writer.drain()
        raw = json.loads(await reader.readline())
        if (
            not isinstance(raw, dict)
            or raw.get("ok") is not True
            or raw.get("protocol") != 1
            or raw.get("id") != 1
            or not isinstance(raw.get("result"), dict)
        ):
            raise ValueError("invalid Hermes gateway status")
        return raw["result"]
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()


_DEFAULT_READY_TIMEOUT = 60.0
_POLL_INITIAL_DELAY = 0.05
_POLL_MAX_DELAY = 0.2


async def refresh_prompts(binary: str, cwd: Path, environment: dict[str, str]) -> None:
    """由 Hermes 自己更新当前 profile 的刷新代次，保留会话 ID 和历史。"""
    process = await asyncio.create_subprocess_exec(
        *wrap_engine_command([binary, "sessions", "refresh-prompts"]),
        cwd=cwd,
        env=environment,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(10):
            if await process.wait() != 0:
                raise RuntimeError("Hermes prompt refresh failed")
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()


async def _wait_ready(process: asyncio.subprocess.Process, home: Path) -> None:
    delay = _POLL_INITIAL_DELAY
    while process.returncode is None:
        try:
            async with asyncio.timeout(1):
                status = await _read_status(home / "gateway.sock")
        except (OSError, TimeoutError, json.JSONDecodeError):
            await asyncio.sleep(delay)
            delay = min(delay * 1.5, _POLL_MAX_DELAY)
            continue
        if status.get("answering_pid") != process.pid:
            raise RuntimeError("Hermes gateway socket is not owned by this runtime")
        if status.get("gateway_state") == "running":
            return
        await asyncio.sleep(delay)
        delay = min(delay * 1.5, _POLL_MAX_DELAY)
    raise RuntimeError("Hermes gateway exited before readiness")


@asynccontextmanager
async def managed_gateway(
    command: list[str],
    *,
    home: Path,
    cwd: Path,
    environment: dict[str, str],
    ready_timeout: float = _DEFAULT_READY_TIMEOUT,
) -> AsyncIterator[asyncio.subprocess.Process]:
    process = await asyncio.create_subprocess_exec(
        *wrap_engine_command(command),
        env=environment,
        cwd=cwd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(ready_timeout):
            await _wait_ready(process, home)
        yield process
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()


async def _watch_gateway(gateway: asyncio.subprocess.Process, acp: asyncio.subprocess.Process) -> None:
    await gateway.wait()
    if acp.returncode is None:
        with suppress(ProcessLookupError):
            acp.terminate()
        try:
            await asyncio.wait_for(acp.wait(), 5)
        except TimeoutError:
            with suppress(ProcessLookupError):
                acp.kill()
            await acp.wait()


@asynccontextmanager
async def watch_gateway(gateway: asyncio.subprocess.Process, acp: asyncio.subprocess.Process) -> AsyncIterator[None]:
    watcher = asyncio.create_task(_watch_gateway(gateway, acp))
    try:
        yield
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
