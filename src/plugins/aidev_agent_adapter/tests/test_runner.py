import asyncio
import json
import ssl
import subprocess
from types import SimpleNamespace

import pytest
from aidev_agent_adapter.services import runner as runner_module
from aidev_agent_adapter.services.runner import send_frame, serve_runner
from aidev_agent_adapter.telemetry import otel
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close


async def test_runner_opens_session_and_resumes_on_separate_socket(adapter, tmp_path, monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(runner_module.trace, "get_tracer", provider.get_tracer)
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
        assert ws.request.headers["X-Bk-Tenant-Id"] == adapter.settings.tenant_id
        assert (
            ws.request.headers["X-Bkapi-Authorization"] == adapter.settings.gateway_headers()["X-Bkapi-Authorization"]
        )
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
                    "ticket": "runner-test",
                    "gateway_ready_ms": 1234,
                }
                await send_frame(control, "runner.ready", epoch=1)

                async def open_session(session_code):
                    await send_frame(
                        control,
                        "session.open",
                        epoch=1,
                        session_code=session_code,
                        ticket="session-test",
                        url=base + "/session",
                    )
                    session = await connections.get()
                    assert json.loads(await session.recv()) == {
                        "type": "session.register",
                        "epoch": 1,
                        "session_code": session_code,
                        "ticket": "session-test",
                    }
                    await send_frame(session, "session.ready", epoch=1)
                    return session

                first = await open_session("thread")
                await send_frame(first, "chat.submit", run_id="run", text="hello")
                started = json.loads(await first.recv())
                handshake = next(span for span in exporter.get_finished_spans() if span.name == "runner.connect")
                assert dict(handshake.attributes) == {"aidev.sandbox.id": "instance"}
                assert handshake.context.span_id == int(handshake_id, 16)
                assert handshake.parent.span_id == int("2" * 16, 16)
                assert started["event"]["type"] == "RUN_STARTED"
                await first.close()
                other = await open_session("another")
                await send_frame(other, "chat.resume", run_id="run", after=1)
                assert json.loads(await other.recv())["type"] == "session.unknown"
                resumed = await open_session("thread")
                await send_frame(resumed, "chat.resume", run_id="run", after=started["sequence"])
                sequence = started["sequence"]
                while True:
                    frame = json.loads(await resumed.recv())
                    sequence += 1
                    assert frame["sequence"] == sequence
                    assert frame["eventId"] == f"run:{sequence}"
                    if frame["event"]["type"] == "RUN_FINISHED":
                        break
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


async def test_failed_span_batch_retried_before_new_spans(monkeypatch):
    relay = otel.RelaySpanProcessor(maxlen=4)
    monkeypatch.setattr(otel, "_relay", relay)
    provider = TracerProvider()
    provider.add_span_processor(relay)
    tracer = provider.get_tracer(__name__)
    first = tracer.start_span("agent.run")
    first.end()
    delivered = []

    async def disconnect(_raw):
        tracer.start_span("turn.queue").end()
        raise ConnectionError()

    async def receive(raw):
        delivered.extend(json.loads(raw)["spans"])

    with pytest.raises(ConnectionError):
        await runner_module.send_relay_spans(SimpleNamespace(send=disconnect), 1)
    await runner_module.send_relay_spans(SimpleNamespace(send=receive), 2)
    assert [s["name"] for s in delivered] == ["agent.run", "turn.queue"]
    assert delivered[0]["span_id"] == format(first.get_span_context().span_id, "016x")
