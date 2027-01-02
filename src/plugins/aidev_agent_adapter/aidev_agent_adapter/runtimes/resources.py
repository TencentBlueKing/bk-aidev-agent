"""同一 Runner 内跨配置重载复用网关及回环监听端口。"""

import secrets
import socket
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar

from aiohttp import web

_active: ContextVar["RuntimeResources | None"] = ContextVar("runtime_resources", default=None)


class RuntimeResources:
    def __init__(self):
        self.stack = AsyncExitStack()
        self.listeners: dict[str, socket.socket] = {}
        self.trace_token = secrets.token_urlsafe(32)
        self.gateway = None


def current() -> RuntimeResources | None:
    return _active.get()


@asynccontextmanager
async def lifetime():
    state = RuntimeResources()
    token = _active.set(state)
    try:
        async with state.stack:
            yield state
    finally:
        _active.reset(token)


async def listen(server: web.AppRunner, name: str, port: int = 0) -> None:
    state = current()
    if state is None:
        await web.TCPSite(server, "127.0.0.1", port).start()
        return
    # aiohttp 关闭自己的副本时仍保留原监听端口，防止换代期间被其他进程占用。
    if name not in state.listeners:
        sock = state.stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        sock.bind(("127.0.0.1", port))
        sock.listen()
        state.listeners[name] = sock
    if port and state.listeners[name].getsockname()[1] != port:
        raise ValueError("incompatible listener port")
    await web.SockSite(server, state.listeners[name].dup()).start()
