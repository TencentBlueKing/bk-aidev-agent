"""Receive bounded metadata-only provider attempt events from the Hermes observer plugin."""

import asyncio
import json
import socket
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from opentelemetry import context, trace

_MAX_PACKET = 4096
_DRAIN_BUDGET = 64
_MAX_TRACED_ATTEMPTS = 256


class HermesModelSpans:
    def __init__(self, parent: context.Context):
        self._parent = parent
        self._started = time.time_ns()
        self._attempts: set[str] = set()

    def observe(self, attempt: str, start_ns: int, end_ns: int, failed: bool) -> None:
        if attempt in self._attempts or len(self._attempts) >= _MAX_TRACED_ATTEMPTS:
            return
        # Prevent late traffic from a prior run of the same ACP session from attaching to this run.
        if not self._started <= start_ns <= end_ns <= time.time_ns():
            return
        self._attempts.add(attempt)
        span = trace.get_tracer(__name__).start_span(
            "hermes.model.call",
            context=self._parent,
            kind=trace.SpanKind.CLIENT,
            start_time=start_ns,
            attributes={"aidev.engine": "hermes"},
        )
        try:
            if failed:
                span.set_status(trace.StatusCode.ERROR)
        finally:
            span.end(end_time=end_ns)


class HermesModelReceiver:
    def __init__(self, sock: socket.socket, pathname: Path, notify: Callable[[str, str, int, int, bool], None]):
        self._socket = sock
        self.pathname = pathname
        self._notify = notify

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
            if not isinstance(report, list) or len(report) != 5:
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
def hermes_model_receiver(notify: Callable[[str, str, int, int, bool], None]) -> Iterator[HermesModelReceiver]:
    loop = asyncio.get_running_loop()
    # A private random directory plus a short Unix-socket path even when the Agent root is deeply nested.
    with tempfile.TemporaryDirectory(prefix="aidev-hm-", dir="/tmp") as directory:
        pathname = Path(directory) / "observer.sock"
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.bind(str(pathname))
            sock.setblocking(False)
            receiver = HermesModelReceiver(sock, pathname, notify)
            loop.add_reader(sock.fileno(), receiver.drain)
            try:
                yield receiver
            finally:
                loop.remove_reader(sock.fileno())
