"""Receive bounded metadata-only provider attempt events from the Hermes observer plugin."""

import asyncio
import hashlib
import json
import os
import re
import socket
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from opentelemetry import context, trace

from ..packages import handoff_v1
from ..packages.isolation import engine_identity

_MAX_PACKET = 4096
_DRAIN_BUDGET = 64
AFFINITY_SCOPE = re.compile(r"gwk_[0-9a-f]{24}")


class HermesModelSpans:
    """Tracks the current Hermes turn time window for model_proxy affinity correlation."""

    def __init__(self, parent: context.Context):
        self._parent = parent
        self._started = time.time_ns()

        self._dispatch_ns: int | None = None

    def prompt_dispatched(self) -> None:
        self._dispatch_ns = time.time_ns()

    def before_request(self, start_ns: int) -> None:
        # Only a native pre_api_request timestamp closes this interval. A missing
        # hook must not turn generation or cancellation into preparation time.
        dispatched = self._dispatch_ns
        if dispatched is None or start_ns < dispatched or not self.is_current(start_ns):
            return
        self._dispatch_ns = None
        span = trace.get_tracer(__name__).start_span(
            "hermes.acp.prompt_to_first_api_request", context=self._parent, start_time=dispatched
        )
        span.end(end_time=start_ns)

    def is_current(self, start_ns: int) -> bool:
        return self._started <= start_ns <= time.time_ns()

    def observe(self, attempt: str, start_ns: int, end_ns: int, failed: bool) -> None:
        # Model spans are emitted canonically as chat_model.generate by model_proxy; ignore legacy attempt reports.
        del attempt, start_ns, end_ns, failed


class HermesModelReceiver:
    def __init__(
        self,
        sock: socket.socket,
        pathname: Path,
        notify: Callable[[str, str, int, int, bool], None],
        associate: Callable[[str, str | None, int], None],
    ):
        self._socket = sock
        self.pathname = pathname
        self._notify = notify
        self._associate = associate

    def drain(self) -> None:
        for _ in range(_DRAIN_BUDGET):
            try:
                packet = self._socket.recv(_MAX_PACKET + 1)
            except OSError:
                return
            if not packet or len(packet) > _MAX_PACKET:
                continue
            try:
                report = json.loads(packet)
            except (ValueError, RecursionError):
                continue
            if not isinstance(report, list):
                continue
            if len(report) == 4 and report[0] == "affinity":
                _, session, affinity, start_ns = report
                if (
                    isinstance(session, str)
                    and 0 < len(session) <= 256
                    and (affinity is None or (isinstance(affinity, str) and AFFINITY_SCOPE.fullmatch(affinity)))
                    and type(start_ns) is int
                ):
                    self._associate(session, affinity, start_ns)
                continue
            if len(report) != 5:
                continue
            session, attempt, start_ns, end_ns, failed = report
            if (
                not isinstance(session, str)
                or not 0 < len(session) <= 256
                or not isinstance(attempt, str)
                or not 0 < len(attempt) <= 256
                or type(start_ns) is not int
                or type(end_ns) is not int
                or type(failed) is not bool
            ):
                continue
            self._notify(session, attempt, start_ns, end_ns, failed)


@contextmanager
def _observer_directory():
    state = handoff_v1.current()
    if state is None:
        with tempfile.TemporaryDirectory(prefix="aidev-hm-", dir="/tmp") as directory:
            yield Path(directory)
        return
    # 子进程只持有地址。每代重新创建接收器，exec 后由继承的随机值还原同一路径。
    suffix = hashlib.sha256(state.trace_token.encode()).hexdigest()[:32]
    directory = Path("/tmp") / f"aidev-hm-{suffix}"
    directory.mkdir(mode=0o700)
    try:
        yield directory
    finally:
        (directory / "observer.sock").unlink(missing_ok=True)
        directory.rmdir()


@contextmanager
def hermes_model_receiver(
    notify: Callable[[str, str, int, int, bool], None],
    associate: Callable[[str, str | None, int], None],
) -> Iterator[HermesModelReceiver]:
    loop = asyncio.get_running_loop()
    # A private random directory plus a short Unix-socket path even when the Agent root is deeply nested.
    with _observer_directory() as directory:
        pathname = directory / "observer.sock"
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.bind(str(pathname))
            if identity := engine_identity():
                uid, gid = identity
                os.chmod(directory, 0o711)
                os.chown(pathname, uid, gid)
                os.chmod(pathname, 0o600)
            sock.setblocking(False)
            receiver = HermesModelReceiver(sock, pathname, notify, associate)
            loop.add_reader(sock.fileno(), receiver.drain)
            try:
                yield receiver
            finally:
                loop.remove_reader(sock.fileno())
