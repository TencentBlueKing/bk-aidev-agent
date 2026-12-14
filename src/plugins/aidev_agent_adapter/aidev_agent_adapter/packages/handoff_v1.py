"""单次 exec 交接。仅继承本进程的匿名文件和回环监听套接字，不从卷或网络发现进程。"""

import json
import os
import secrets
import socket
import sys
import tempfile
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar

from aiohttp import web

_FD = "AIDEV_OPENCLAW_HANDOFF_FD"
_active: ContextVar["Handoff | None"] = ContextVar("gateway_handoff", default=None)


class Handoff:
    def __init__(self):
        self.stack = AsyncExitStack()
        self.listeners: dict[str, socket.socket] = {}
        self.trace_token = secrets.token_urlsafe(32)
        self.gateway = None

    def receive(self, fd: int):
        with os.fdopen(fd, "rb") as file:
            data = json.load(file)
        if data["owner"] != os.getpid() or data["sandbox"] != os.environ["SANDBOX_ID"]:
            raise ValueError("invalid gateway handoff owner")
        self.trace_token = data["trace_token"]
        for name, listener in data["listeners"].items():
            os.set_inheritable(listener, False)
            sock = self.stack.enter_context(socket.socket(fileno=listener))
            if sock.getsockname()[0] != "127.0.0.1" or (
                sys.platform == "linux" and not sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
            ):
                raise ValueError("invalid gateway listener")
            self.listeners[name] = sock
        return data["gateway"]

    @contextmanager
    def transfer(self, environment):
        # 只让经过 wheel 预检的新主进程继承。模型凭据仍由新 Adapter 绑定。
        with tempfile.TemporaryFile() as file:
            listeners = {name: sock.fileno() for name, sock in self.listeners.items()}
            file.write(
                json.dumps(
                    {
                        "owner": os.getpid(),
                        "sandbox": environment["SANDBOX_ID"],
                        "gateway": self.gateway.export(),
                        "trace_token": self.trace_token,
                        "listeners": listeners,
                    }
                ).encode()
            )
            file.seek(0)
            with_fds = [file.fileno(), *listeners.values()]
            try:
                for fd in with_fds:
                    os.set_inheritable(fd, True)
                yield {**environment, _FD: str(file.fileno())}
            finally:
                for fd in with_fds:
                    os.set_inheritable(fd, False)


def current() -> Handoff | None:
    return _active.get()


@asynccontextmanager
async def lifetime():
    state = Handoff()
    token = _active.set(state)
    try:
        async with state.stack:
            fd = os.environ.pop(_FD, None)
            yield state, state.receive(int(fd)) if fd else None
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
        raise ValueError("incompatible inherited listener")
    await web.SockSite(server, state.listeners[name].dup()).start()
