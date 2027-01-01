import asyncio
import json
import ssl
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aidev_agent_adapter.services import runner as runner_module
from aidev_agent_adapter.services.proxies.credentials import CredentialStore
from aidev_agent_adapter.services.runner import send_frame, serve_runner
from aidev_agent_adapter.telemetry import otel
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosedError, InvalidStatus
from websockets.frames import Close
from websockets.http11 import Response


def _tls(tmp_path, monkeypatch):
    cert = tmp_path / "localhost.pem"
    key = tmp_path / "localhost.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    monkeypatch.setenv("no_proxy", "localhost,127.0.0.1")
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    return tls


async def test_runner_opens_session_and_resumes_on_separate_socket(adapter, tmp_path, monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(runner_module.trace, "get_tracer", provider.get_tracer)
    tls = _tls(tmp_path, monkeypatch)
    ticket = tmp_path / "ticket"
    ticket.write_text("runner-test")
    connections = asyncio.Queue()

    async def accept(ws):
        assert ws.request.headers["X-Runner-Ticket"] == "runner-test"
        assert "X-Bkapi-Authorization" not in ws.request.headers
        assert "X-Bk-Tenant-Id" not in ws.request.headers
        await connections.put(ws)
        await ws.wait_closed()

    async with serve(accept, "127.0.0.1", 0, ssl=tls) as server:
        base = f"wss://localhost:{server.sockets[0].getsockname()[1]}"
        carrier = {"traceparent": "00-" + "1" * 32 + "-" + "2" * 16 + "-01"}
        runner = asyncio.create_task(
            serve_runner(adapter, base + "/runner", ticket, "instance", gateway_ready_ms=1234, startup_trace=carrier)
        )
        try:
            async with asyncio.timeout(12):
                control = await connections.get()
                frame = json.loads(await control.recv())
                _, trace_id, handshake_id, _ = frame.pop("traceparent").split("-")
                assert trace_id == "1" * 32
                assert frame == {
                    "type": "runner.register",
                    "sandbox_id": "instance",
                    "session_multiplex": True,
                    "adapter_version": runner_module.upgrade.CURRENT_VERSION,
                    "combined_update": True,
                    "agent_version": "1.0.0",
                    "gateway_ready_ms": 1234,
                }
                await send_frame(control, "runner.ready", epoch=1, session_multiplex=True)
                await send_frame(control, "chat.submit", epoch=1, session_code="thread", run_id="run", text="hello")
                started = json.loads(await control.recv())
                handshake = next(span for span in exporter.get_finished_spans() if span.name == "runner.connect")
                assert dict(handshake.attributes) == {"aidev.sandbox.id": "instance"}
                assert handshake.context.span_id == int(handshake_id, 16)
                assert handshake.parent.span_id == int("2" * 16, 16)
                assert started["event"]["type"] == "RUN_STARTED"
                sequence = started["sequence"]
                while True:
                    frame = json.loads(await control.recv())
                    sequence += 1
                    assert frame["sequence"] == sequence
                    assert frame["eventId"] == f"run:{sequence}"
                    if frame["event"]["type"] == "RUN_FINISHED":
                        break
                await send_frame(control, "chat.resume", epoch=1, session_code="another", run_id="run", after=1)
                assert json.loads(await control.recv())["type"] == "session.unknown"
                await send_frame(
                    control, "chat.resume", epoch=1, session_code="thread", run_id="run", after=sequence + 100
                )
                error_frame = json.loads(await control.recv())
                assert error_frame["type"] == "session.error"
                assert error_frame["session_code"] == "thread"
        finally:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)


async def test_busy_control_connection_still_sends_heartbeats(tmp_path, monkeypatch, settings):
    interval = 0.05
    messages = asyncio.Queue()

    class BusyControl:
        registered = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def send(self, raw):
            await messages.put(json.loads(raw))

        async def recv(self):
            if not self.registered:
                self.registered = True
                return json.dumps({"type": "runner.ready", "epoch": 3})
            await asyncio.sleep(interval / 10)
            return json.dumps({"type": "session.open", "epoch": 2})

    monkeypatch.setattr(runner_module, "HEARTBEAT_INTERVAL", interval)
    monkeypatch.setattr(runner_module, "FIRST_REGISTRATION_TIMEOUT", interval / 2)
    monkeypatch.setattr(runner_module, "DirectConnection", lambda *args, **kwargs: BusyControl())
    ticket = tmp_path / "ticket"
    ticket.write_text("test-ticket")
    adapter = SimpleNamespace(settings=settings)
    task = asyncio.create_task(serve_runner(adapter, "wss://channel.example/runner", ticket, "instance"))
    try:
        assert (await asyncio.wait_for(messages.get(), 1))["type"] == "runner.register"
        for _ in range(2):
            assert await asyncio.wait_for(messages.get(), 1) == {"type": "runner.heartbeat", "epoch": 3}
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("supported", [True, False])
async def test_runner_relays_spans_only_when_channel_supports_it(tmp_path, monkeypatch, settings, supported):
    interval = 0.05
    messages = asyncio.Queue()
    relay = otel.RelaySpanProcessor()
    provider = TracerProvider()
    provider.add_span_processor(relay)
    monkeypatch.setattr(otel, "_relay", relay)
    monkeypatch.setattr(runner_module.trace, "get_tracer", provider.get_tracer)

    class Control:
        registered = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def send(self, raw):
            await messages.put(json.loads(raw))

        async def recv(self):
            if not self.registered:
                self.registered = True
                return json.dumps({"type": "runner.ready", "epoch": 4, **({"span_relay": True} if supported else {})})
            await asyncio.sleep(1)
            raise TimeoutError

    monkeypatch.setattr(runner_module, "HEARTBEAT_INTERVAL", interval)
    monkeypatch.setattr(runner_module, "DirectConnection", lambda *args, **kwargs: Control())
    ticket = tmp_path / "ticket"
    ticket.write_text("test-ticket")
    adapter = SimpleNamespace(settings=settings)
    carrier = {"traceparent": "00-" + "7" * 32 + "-" + "8" * 16 + "-01"}
    task = asyncio.create_task(
        serve_runner(adapter, "wss://channel.example/runner", ticket, "9", startup_trace=carrier)
    )
    try:
        register = await asyncio.wait_for(messages.get(), 1)
        assert register["type"] == "runner.register"
        following = await asyncio.wait_for(messages.get(), 1)
        if supported:
            assert following["type"] == "runner.spans" and following["epoch"] == 4
            (span,) = following["spans"]
            assert span["name"] == "runner.connect"
            assert span["parent_span_id"] == "8" * 16
            assert register["traceparent"].split("-")[2] == span["span_id"]
        else:
            assert following == {"type": "runner.heartbeat", "epoch": 4}
            assert [span["name"] for span in relay.drain(16)] == ["runner.connect"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_runner_exits_on_registration_policy_rejection(adapter, tmp_path, monkeypatch):
    monkeypatch.setenv("AIDEV_UPGRADE_PREPARED_NS", "1000000")
    monkeypatch.setenv("AIDEV_UPGRADE_EXEC_NS", "2000000")

    (tmp_path / "ticket").write_text("fixture")

    class Rejected:
        async def __aenter__(self):
            raise ConnectionClosedError(Close(1008, ""), None)

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(runner_module, "DirectConnection", lambda *a, **kw: Rejected())
    with pytest.raises(ValueError, match="1008"):
        await asyncio.wait_for(serve_runner(adapter, "wss://channel.example/", tmp_path / "ticket", "3"), 1)


async def test_runner_initial_deadline_includes_retry_backoff(adapter, tmp_path, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError("connection unavailable")

    monkeypatch.setattr(runner_module, "DirectConnection", unavailable)
    monkeypatch.setattr(runner_module, "FIRST_REGISTRATION_TIMEOUT", 0.025)
    async with asyncio.timeout(1):
        with pytest.raises(TimeoutError):
            await serve_runner(adapter, "wss://channel.example/", tmp_path / "ticket", "3")


async def test_multiplex_writer_prioritizes_control_frames_over_events():
    sent = []

    class FakeSocket:
        async def send(self, raw):
            sent.append(json.loads(raw))
            await asyncio.sleep(0)

    writer = runner_module._MultiplexWriter(FakeSocket())
    await writer.send_event("session.event", session_code="s1", sequence=1)
    await writer.send_event("session.event", session_code="s1", sequence=2)
    await writer.send_control("runner.heartbeat", epoch=5)
    task = asyncio.create_task(writer.run())
    try:
        while len(sent) < 3:
            await asyncio.sleep(0.01)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert [frame["type"] for frame in sent] == ["runner.heartbeat", "session.event", "session.event"]


async def test_multiplex_writer_restores_unsent_spans_on_disconnect(monkeypatch):
    restored = []
    monkeypatch.setattr(runner_module, "restore_relay_spans", lambda spans: restored.append(spans))

    class BrokenSocket:
        async def send(self, raw):
            raise OSError("disconnected")

    writer = runner_module._MultiplexWriter(BrokenSocket())
    await writer.send_control("runner.spans", epoch=1, spans=[{"name": "first"}])
    await writer.send_control("runner.spans", epoch=1, spans=[{"name": "second"}])
    with pytest.raises(OSError):
        await writer.run()
    assert restored == [[{"name": "second"}], [{"name": "first"}]]


async def test_runner_multiplexes_concurrent_sessions_and_isolates_errors(adapter, tmp_path, monkeypatch):
    cert = tmp_path / "localhost.pem"
    key = tmp_path / "localhost.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    monkeypatch.setenv("no_proxy", "localhost,127.0.0.1")
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    ticket = tmp_path / "ticket"
    ticket.write_text("runner-test")
    connections = asyncio.Queue()

    async def accept(ws):
        await connections.put(ws)
        await ws.wait_closed()

    async with serve(accept, "127.0.0.1", 0, ssl=tls) as server:
        base = f"wss://localhost:{server.sockets[0].getsockname()[1]}"
        runner = asyncio.create_task(serve_runner(adapter, base + "/runner", ticket, "instance"))
        try:
            async with asyncio.timeout(12):
                ws = await connections.get()
                register = json.loads(await ws.recv())
                assert register["type"] == "runner.register"
                assert register["session_multiplex"] is True
                await send_frame(ws, "runner.ready", epoch=2, session_multiplex=True)

                await send_frame(ws, "chat.submit", epoch=2, session_code="alpha", run_id="run-a", text="hello-a")
                await send_frame(ws, "chat.submit", epoch=2, session_code="beta", run_id="run-b", text="hello-b")

                finished = set()
                last_seq = {}
                while len(finished) < 2:
                    msg = json.loads(await ws.recv())
                    if msg["type"] == "runner.heartbeat":
                        continue
                    assert msg["type"] == "session.event"
                    assert msg["epoch"] == 2
                    code = msg["session_code"]
                    last_seq[code] = msg["sequence"]
                    if msg["event"]["type"] == "RUN_FINISHED":
                        finished.add(code)
                assert finished == {"alpha", "beta"}
                # No secondary session WebSocket was ever opened.
                assert connections.empty()

                # Invalid replay cursor on alpha must emit session.error WITHOUT closing the shared socket.
                await send_frame(
                    ws,
                    "chat.resume",
                    epoch=2,
                    session_code="alpha",
                    run_id="run-a",
                    after=last_seq["alpha"] + 100,
                )
                while True:
                    msg = json.loads(await ws.recv())
                    if msg["type"] == "runner.heartbeat":
                        continue
                    assert msg["type"] == "session.error"
                    assert msg["session_code"] == "alpha"
                    assert msg["run_id"] == "run-a"
                    break

                # Beta can still run a new turn on the exact same Runner socket.
                await send_frame(ws, "chat.submit", epoch=2, session_code="beta", run_id="run-b2", text="still-alive")
                while True:
                    msg = json.loads(await ws.recv())
                    if msg["type"] == "runner.heartbeat":
                        continue
                    if (
                        msg["type"] == "session.event"
                        and msg["session_code"] == "beta"
                        and msg["event"]["type"] == "RUN_FINISHED"
                    ):
                        break
                assert connections.empty()
        finally:
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)


async def test_failed_span_batch_retried_before_new_spans(monkeypatch):
    relay = otel.RelaySpanProcessor(maxlen=4)
    monkeypatch.setattr(otel, "_relay", relay)
    provider = TracerProvider()
    provider.add_span_processor(relay)
    tracer = provider.get_tracer(__name__)
    first = tracer.start_span("agent.execution", attributes={"aidev.engine_code": "openclaw"})
    first.end()
    delivered = []

    async def disconnect(_raw):
        tracer.start_span("turn.queue").end()
        raise ConnectionError()

    async def receive(raw):
        delivered.extend(json.loads(raw)["spans"])

    writer1 = runner_module._MultiplexWriter(SimpleNamespace(send=disconnect))
    await runner_module._send_relay_spans_multiplex(writer1, 1)
    with pytest.raises(ConnectionError):
        await writer1.run()
    writer2 = runner_module._MultiplexWriter(SimpleNamespace(send=receive))
    await runner_module._send_relay_spans_multiplex(writer2, 2)
    task = asyncio.create_task(writer2.run())
    await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert [s["name"] for s in delivered] == ["agent.execution", "turn.queue"]
    assert delivered[0]["span_id"] == format(first.get_span_context().span_id, "016x")


async def test_runner_declares_credential_refresh_and_applies_before_submit(settings, tmp_path, monkeypatch):
    order: list[tuple[str, object]] = []
    sent: list[dict] = []
    submitted = asyncio.Event()

    class FakeSocket:
        def __init__(self):
            self.incoming = asyncio.Queue()
            self.incoming.put_nowait(json.dumps({"type": "runner.ready", "epoch": 3, "session_multiplex": True}))
            self.incoming.put_nowait(
                json.dumps({"type": "credential.refresh", "epoch": 3, "version": 2, "access_token": "tok-fresh"})
            )
            self.incoming.put_nowait(
                json.dumps(
                    {
                        "type": "chat.submit",
                        "epoch": 3,
                        "session_code": "s1",
                        "run_id": "r1",
                        "text": "hello",
                        "session_model": "fast",
                        "after": 0,
                    }
                )
            )

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def send(self, raw):
            sent.append(json.loads(raw))

        async def recv(self):
            return await self.incoming.get()

    class FakeAdapter:
        def __init__(self):
            self.settings = settings
            self.journal = SimpleNamespace(belongs_to=lambda _run, _session: True)

        async def submit(self, run_id, session, text, **_kwargs):
            assert _kwargs["session_model"] == "fast"
            order.append(("submit", (run_id, session, text)))
            submitted.set()

        async def events(self, _run_id, _after):
            yield {"sequence": 1, "event": {"type": "RUN_FINISHED"}}

    def on_refresh(token: str, version: int) -> bool:
        order.append(("refresh", (token, version)))
        return True

    monkeypatch.setattr(runner_module, "DirectConnection", lambda *a, **kw: FakeSocket())
    ticket = tmp_path / "ticket"
    ticket.write_text("signed-ticket")
    task = asyncio.create_task(
        serve_runner(
            FakeAdapter(),
            "wss://channel.example/runner",
            ticket,
            "11",
            on_credential_refresh=on_refresh,
        )
    )
    try:
        await asyncio.wait_for(submitted.wait(), 1)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert sent[0]["type"] == "runner.register"
    assert sent[0]["credential_refresh"] is True
    assert order == [("refresh", ("tok-fresh", 2)), ("submit", ("r1", "s1", "hello"))]


async def test_runner_exits_immediately_on_401_handshake(adapter, tmp_path, monkeypatch):
    attempts = 0

    class Unauthorized:
        async def __aenter__(self):
            nonlocal attempts
            attempts += 1
            raise InvalidStatus(SimpleNamespace(status_code=401))

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(runner_module, "DirectConnection", lambda *a, **kw: Unauthorized())
    ticket = tmp_path / "ticket"
    ticket.write_text("signed-ticket")
    with pytest.raises(InvalidStatus):
        await asyncio.wait_for(serve_runner(adapter, "wss://channel.example/runner", ticket, "12"), 1)
    assert attempts == 1


async def test_runner_reconnect_applies_jittered_exponential_backoff(adapter, tmp_path, monkeypatch):
    sleeps: list[float] = []
    attempts = 0

    class FlakyThenStop:
        async def __aenter__(self):
            nonlocal attempts
            attempts += 1
            if attempts <= 6:
                raise InvalidStatus(SimpleNamespace(status_code=503)) if attempts % 2 == 1 else OSError("reset")
            raise InvalidStatus(SimpleNamespace(status_code=401))

        async def __aexit__(self, *args):
            return False

    factors = iter([0.8, 1.2, 0.75, 1.25, 0.9, 1.1])

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(runner_module, "DirectConnection", lambda *a, **kw: FlakyThenStop())
    monkeypatch.setattr(runner_module.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(runner_module.random, "uniform", lambda low, high: next(factors))
    ticket = tmp_path / "ticket"
    ticket.write_text("signed-ticket")

    with pytest.raises(InvalidStatus):
        await asyncio.wait_for(serve_runner(adapter, "wss://channel.example/runner", ticket, "13"), 1)

    assert sleeps == pytest.approx([0.8, 2.4, 3.0, 10.0, 14.4, 33.0])
    monkeypatch.undo()
    assert all(0.75 * 10 <= runner_module._reconnect_sleep_seconds(10) <= 1.25 * 10 for _ in range(10))


async def test_runner_reconnect_reports_reconnect_ms_after_disconnect(adapter, tmp_path, monkeypatch):
    register_frames: list[dict] = []
    attempts = 0

    class FakeSocket:
        async def send(self, payload: str) -> None:
            frame = json.loads(payload)
            if frame.get("type") == "runner.register":
                register_frames.append(frame)

        async def recv(self) -> str:
            return json.dumps({"type": "runner.ready", "epoch": attempts, "span_relay": False})

    class FakeConnection:
        async def __aenter__(self):
            nonlocal attempts
            attempts += 1
            if attempts == 3:
                raise InvalidStatus(SimpleNamespace(status_code=401))
            return FakeSocket()

        async def __aexit__(self, *args):
            return False

    async def fake_serve(*_args, **_kwargs):
        if attempts == 1:
            raise OSError("pod rolled")
        return None

    async def fast_sleep(_seconds: float) -> None:
        return None

    clock = iter([100.0, 101.35, 102.0])
    monkeypatch.setattr(runner_module, "DirectConnection", lambda *a, **kw: FakeConnection())
    monkeypatch.setattr(runner_module, "_serve_multiplexed_runner", fake_serve)
    monkeypatch.setattr(runner_module.asyncio, "sleep", fast_sleep)
    monkeypatch.setattr(runner_module, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    ticket = tmp_path / "ticket"
    ticket.write_text("signed-ticket")

    with pytest.raises(InvalidStatus):
        await asyncio.wait_for(serve_runner(adapter, "wss://channel.example/runner", ticket, "14"), 1)

    assert len(register_frames) == 2
    assert "reconnect_ms" not in register_frames[0]
    assert register_frames[1]["reconnect_ms"] == 1350


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("wss://channel.example/runner", ("channel.example", 443)),
        ("wss://channel.example:443/runner", ("channel.example", 443)),
        ("wss://channel.example:8443/runner", ("channel.example", 8443)),
        ("WSS://Channel.Example/runner", ("channel.example", 443)),
        ("wss://[2001:db8::1]/runner", ("2001:db8::1", 443)),
    ],
)
def test_runner_origin_accepts_wss_with_default_ports(url, expected):
    assert runner_module.origin(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "http://channel.example/runner",
        "https://channel.example/runner",
        "ftp://channel.example/runner",
        "file:///tmp/runner",
        "",
        "ws:///runner",
        "wss:///runner",
        "ws://user@channel.example/runner",
        "ws://user:pass@channel.example/runner",
        "wss://user:pass@channel.example/runner",
        "ws://@channel.example/runner",
        "ws://channel.example/runner#frag",
        "ws://channel.example/runner#",
        "ws://channel.example:0/runner",
        "ws://channel.example:65536/runner",
        "ws://channel.example:abc/runner",
        "ws://channel.example:/runner",
        "ws://[::1]:/runner",
        "ws://[invalid/runner",
        "ws://channel.example/runner\n",
        "ws://channel.example/runner\x7f",
        "ws://evil.example\\@channel.example/runner",
    ],
)
def test_runner_origin_rejects_invalid_scheme_credentials_or_format(url):
    with pytest.raises(ValueError, match="WebSocket Channel URL"):
        runner_module.origin(url)


@pytest.mark.parametrize("url", ["ws://host/runner", "wss://host/runner?query=1"])
async def test_no_connection_to_untrusted_url(adapter, url, monkeypatch):
    monkeypatch.setattr(runner_module, "DirectConnection", lambda *a, **kw: pytest.fail("untrusted connection"))
    with pytest.raises(ValueError):
        await serve_runner(adapter, url, "fixture", "instance")


async def test_runner_does_not_follow_redirect_on_wss(adapter, tmp_path, monkeypatch):
    monkeypatch.setenv("no_proxy", "localhost,127.0.0.1")
    ticket = tmp_path / "ticket"
    ticket.write_text("ws-redirect-ticket")
    redirected_hits = 0

    async def target_accept(ws):
        nonlocal redirected_hits
        redirected_hits += 1
        await ws.wait_closed()

    async with serve(target_accept, "127.0.0.1", 0) as target_server:
        target_url = f"ws://127.0.0.1:{target_server.sockets[0].getsockname()[1]}/stolen"

        def redirect_request(_connection, _request):
            return Response(302, "Found", Headers([("Location", target_url)]))

        async with serve(
            target_accept, "127.0.0.1", 0, ssl=_tls(tmp_path, monkeypatch), process_request=redirect_request
        ) as origin_server:
            origin_url = f"wss://localhost:{origin_server.sockets[0].getsockname()[1]}/runner"
            with pytest.raises(InvalidStatus) as exc_info:
                await asyncio.wait_for(serve_runner(adapter, origin_url, ticket, "ws-redir"), 5)
            assert exc_info.value.response.status_code == 302
    assert redirected_hits == 0


async def test_runner_does_not_downgrade_wss_to_ws_on_failure(adapter, tmp_path, monkeypatch):
    attempted_urls: list[str] = []

    class FailingTLS:
        def __init__(self, url, **_kwargs):
            attempted_urls.append(url)

        async def __aenter__(self):
            if len(attempted_urls) < 3:
                raise ssl.SSLError("tls handshake failed")
            raise InvalidStatus(SimpleNamespace(status_code=401))

        async def __aexit__(self, *args):
            return False

    async def fast_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(runner_module, "DirectConnection", FailingTLS)
    monkeypatch.setattr(runner_module.asyncio, "sleep", fast_sleep)
    ticket = tmp_path / "ticket"
    ticket.write_text("signed-ticket")

    with pytest.raises(InvalidStatus):
        await asyncio.wait_for(serve_runner(adapter, "wss://channel.example/runner", ticket, "wss-no-downgrade"), 1)

    assert attempted_urls == ["wss://channel.example/runner"] * 3


async def test_chat_cancel_reaches_acp_and_same_session_can_continue(adapter, tmp_path, monkeypatch):
    monkeypatch.setenv("no_proxy", "localhost,127.0.0.1")
    ticket = tmp_path / "ticket"
    ticket.write_text("runner-test")
    connections = asyncio.Queue()

    async def accept(ws):
        await connections.put(ws)
        await ws.wait_closed()

    async def next_event(ws, run, kinds):
        while True:
            frame = json.loads(await ws.recv())
            if frame["type"] == "session.event" and frame["runId"] == run and frame["event"]["type"] in kinds:
                return frame["event"]

    async with serve(accept, "127.0.0.1", 0, ssl=_tls(tmp_path, monkeypatch)) as server:
        url = f"wss://localhost:{server.sockets[0].getsockname()[1]}/runner"
        task = asyncio.create_task(serve_runner(adapter, url, ticket, "instance"))
        try:
            async with asyncio.timeout(8):
                ws = await connections.get()
                assert json.loads(await ws.recv())["type"] == "runner.register"
                await send_frame(ws, "runner.ready", epoch=1, session_multiplex=True)
                await send_frame(ws, "chat.submit", epoch=1, session_code="s", run_id="r1", text="wait-for-cancel")
                await next_event(ws, "r1", {"TEXT_MESSAGE_CONTENT"})
                await send_frame(ws, "chat.cancel", epoch=1, session_code="s", run_id="r1")
                terminal = await next_event(ws, "r1", {"RUN_ERROR", "RUN_FINISHED"})
                assert terminal["code"] == "CANCELLED"
                await send_frame(ws, "chat.submit", epoch=1, session_code="s", run_id="r2", text="next")
                await send_frame(ws, "chat.cancel", epoch=1, session_code="s", run_id="r1")
                terminal = await next_event(ws, "r2", {"RUN_ERROR", "RUN_FINISHED"})
                assert terminal["type"] == "RUN_FINISHED"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("valid", [True, False])
async def test_bootstrap_without_user_identity_waits_for_business_credential(tmp_path, monkeypatch, valid):
    store = CredentialStore()
    captured = []

    async def accept(ws):
        captured.append((ws.request.headers, json.loads(await ws.recv())))
        await send_frame(ws, "runner.waiting")
        await send_frame(ws, "credential.refresh", version=2 if valid else 1, access_token="test-session")
        await ws.wait_closed()

    async with serve(accept, "127.0.0.1", 0, ssl=_tls(tmp_path, monkeypatch)) as server:
        url = f"wss://localhost:{server.sockets[0].getsockname()[1]}/runner"
        if valid:
            await runner_module.bootstrap_credential(url, "fixture", "7", store)
            assert store.is_current("test-session", 2)
        else:
            with pytest.raises(PermissionError):
                await runner_module.bootstrap_credential(url, "fixture", "7", store)
            assert not store.token
    headers, frame = captured[0]
    assert headers["X-Runner-Ticket"] == "fixture"
    assert "X-Bkapi-Authorization" not in headers
    assert frame == {"type": "runner.register", "sandbox_id": "7", "awaiting_credentials": True}


async def test_bootstrap_presents_trial_before_credentials(tmp_path, monkeypatch):
    trial = {"operation": "installed", "target": "1.2.3"}
    monkeypatch.setattr(runner_module.lifecycle, "waiting_trial", lambda: {"trial": trial})
    store = CredentialStore()
    captured = []

    async def accept(ws):
        captured.append(json.loads(await ws.recv()))
        await send_frame(ws, "runner.waiting")
        await send_frame(ws, "credential.refresh", version=4, access_token="session-four")
        await ws.wait_closed()

    async with serve(accept, "127.0.0.1", 0, ssl=_tls(tmp_path, monkeypatch)) as server:
        await runner_module.bootstrap_credential(
            f"wss://localhost:{server.sockets[0].getsockname()[1]}/runner", "fixture", "7", store
        )
    assert captured == [dict(type="runner.register", sandbox_id="7", awaiting_credentials=True, trial=trial)]
    assert store.version == 4


@pytest.mark.parametrize("code", [1008, 1013])
async def test_bootstrap_retries_only_temporary_lease(monkeypatch, code):
    attempt = AsyncMock(side_effect=[ConnectionClosedError(Close(code, ""), None)] * 7 + [None])
    sleep = AsyncMock()
    monkeypatch.setattr(runner_module, "_bootstrap_once", attempt)
    monkeypatch.setattr(runner_module.asyncio, "sleep", sleep)
    if code == 1008:
        with pytest.raises(ConnectionClosedError):
            await runner_module.bootstrap_credential("url", "test", "7", None)
        sleep.assert_not_called()
    else:
        await runner_module.bootstrap_credential("url", "test", "7", None)
        assert sum(call.args[0] for call in sleep.await_args_list) >= 60
        assert attempt.await_count == 8


@pytest.mark.parametrize("next_version", [2, 3])
async def test_reconnect_after_rejection_waits_for_newer_business_credential(tmp_path, monkeypatch, next_version):
    store = CredentialStore()
    assert store.update("rejected", version=2)
    trial = dict(operation="same-install", epoch=4, target="1.1.0")
    monkeypatch.setattr(runner_module.lifecycle, "waiting_trial", lambda: {"trial": trial})
    registrations = []

    async def accept(ws):
        registrations.append(json.loads(await ws.recv()))
        for _ in range(3):
            await send_frame(ws, "runner.waiting")
        await send_frame(ws, "credential.refresh", version=next_version, access_token="renewed")
        await ws.wait_closed()

    async with serve(accept, "127.0.0.1", 0, ssl=_tls(tmp_path, monkeypatch)) as server:
        url = f"wss://localhost:{server.sockets[0].getsockname()[1]}/runner"
        attempt = runner_module.bootstrap_credential(url, "fixture", "7", store, after_version=2)
        if next_version == 2:
            with pytest.raises(PermissionError):
                await attempt
            assert store.is_current("rejected", 2)
        else:
            await attempt
            assert store.is_current("renewed", 3)
    assert registrations == [
        dict(type="runner.register", sandbox_id="7", awaiting_credentials=True, trial=trial, after_version=2)
    ]
