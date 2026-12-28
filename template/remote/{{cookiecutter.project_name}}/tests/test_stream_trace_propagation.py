# -*- coding: utf-8 -*-
"""薄壳流式会话 OTel Trace 上下文传播与无泄漏回归测试。"""

from __future__ import annotations

import json
from io import BytesIO
from threading import Event
from types import SimpleNamespace

import pytest
import requests
from aidev_agent.services.event_handlers.agui_writer import AGUISessionWriter
from aidev_agent.utils.tracing import get_current_trace_id
from bk_plugin.apis import chat as chat_api
from bk_plugin.apis.chat import CrawChatCompletionViewSet
from bk_plugin.services import channel_gateway
from bk_plugin.services.agui_persistence import encode_agui_sse
from bk_plugin.services.channel_gateway import ChannelGatewayError, HeartbeatStreamBridge
from django.http import StreamingHttpResponse
from opentelemetry import trace
from opentelemetry.instrumentation.utils import is_http_instrumentation_enabled
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from urllib3.response import HTTPResponse

_PROPAGATOR = TraceContextTextMapPropagator()
_TEXT_STREAM_EVENTS = [
    {
        "threadId": "sess-trace",
        "runId": "run-trace",
        "event": {"type": "RUN_STARTED", "threadId": "sess-trace", "runId": "run-trace"},
    },
    {
        "threadId": "sess-trace",
        "runId": "run-trace",
        "event": {"type": "TEXT_MESSAGE_START", "messageId": "m1", "role": "assistant"},
    },
    {
        "threadId": "sess-trace",
        "runId": "run-trace",
        "event": {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "ok"},
    },
    {"threadId": "sess-trace", "runId": "run-trace", "event": {"type": "TEXT_MESSAGE_END", "messageId": "m1"}},
    {
        "threadId": "sess-trace",
        "runId": "run-trace",
        "event": {"type": "RUN_FINISHED", "threadId": "sess-trace", "runId": "run-trace"},
    },
]


def _make_tracer():
    return TracerProvider().get_tracer("test.remote.stream_trace")


def _extract_traceparent_trace_id(headers: dict[str, str]) -> str:
    traceparent = headers.get("traceparent", "")
    parts = traceparent.split("-")
    assert len(parts) == 4, f"invalid traceparent header: {traceparent!r}"
    return parts[1]


class _FakeNdjsonResponse:
    def __init__(self, status_code: int, events: list[dict], *, on_close=None):
        self.status_code = status_code
        payload = "\n".join(json.dumps(event, ensure_ascii=False) for event in events).encode("utf-8")
        self.raw = HTTPResponse(body=BytesIO(payload), preload_content=False)
        self.closed = False
        self._on_close = on_close

    def close(self):
        self.closed = True
        if self._on_close is not None:
            self._on_close()


def _make_trace_recording_writer(session_code: str = "sess-trace", turn_id: str = "run-trace"):
    recorded_traces: dict[str, list[str | None]] = {
        "create_content": [],
        "update_content": [],
        "retrieve_session": [],
        "update_session": [],
    }
    session_statuses: list[str] = []
    next_id = [100]

    def create_chat_session_content(*, json, headers=None):
        recorded_traces["create_content"].append(get_current_trace_id())
        next_id[0] += 1
        return {"data": {"id": next_id[0], "property": json.get("property", {})}}

    def update_chat_session_content(*, path_params, json, headers=None, **kwargs):
        recorded_traces["update_content"].append(get_current_trace_id())
        return {"data": {"id": path_params["id"]}}

    def retrieve_chat_session(*, path_params, headers=None):
        recorded_traces["retrieve_session"].append(get_current_trace_id())
        return {"data": {"session_property": {}}}

    def update_chat_session(*, path_params, json, headers=None):
        recorded_traces["update_session"].append(get_current_trace_id())
        if "status" in json:
            session_statuses.append(json["status"])
        return {"data": json}

    api = SimpleNamespace(
        create_chat_session_content=create_chat_session_content,
        update_chat_session_content=update_chat_session_content,
        retrieve_chat_session=retrieve_chat_session,
        update_chat_session=update_chat_session,
    )
    client = SimpleNamespace(api=api)
    writer = AGUISessionWriter(session_code=session_code, client=client, username="alice", turn_id=turn_id)
    return client, writer, recorded_traces, session_statuses


def _make_streaming_request(session_code: str = "sess-trace", run_id: str = "run-trace"):
    data = {"input": "hello trace", "run_id": run_id, "stream": True}
    if session_code:
        data["session_code"] = session_code
    return SimpleNamespace(
        data=data,
        COOKIES={},
        headers={"Accept-Language": "zh-CN"},
        TENANT_ID="system",
        _request=SimpleNamespace(),
    )


def _setup_streaming_view(monkeypatch, platform_client):
    monkeypatch.setattr(chat_api, "_resolve_user_access_token", lambda *args, **kwargs: "user-tok")
    view = CrawChatCompletionViewSet()
    rm = SimpleNamespace(
        get_agent_code=lambda: "demo-craw-agent",
        get_client=lambda: platform_client,
    )
    view.get_username = lambda: "alice"
    view.get_resource_manager = lambda: rm
    return view


def _consume_checking_no_leak(iterator):
    items = []
    for item in iterator:
        assert get_current_trace_id() is None
        items.append(item)
    return items


def _make_trace_recording_factory(release: Event, observed: dict[str, str | None]):
    def factory():
        headers: dict[str, str] = {}
        _PROPAGATOR.inject(headers)
        observed["factory_trace"] = get_current_trace_id()
        observed["factory_traceparent"] = _extract_traceparent_trace_id(headers)
        assert release.wait(2)

        def _gen():
            try:
                yield {"type": "RUN_STARTED"}
                observed["second_event_trace"] = get_current_trace_id()
                yield {"type": "RUN_FINISHED"}
            finally:
                observed["close_trace"] = get_current_trace_id()

        return _gen()

    return factory


class TestHeartbeatStreamBridgeTracePropagation:
    def test_factory_and_continuation_inherit_trace_after_span_detached(self):
        tracer = _make_tracer()
        bridge = HeartbeatStreamBridge(max_workers=2, heartbeat_interval=0.01)
        release = Event()
        observed: dict[str, str | None] = {}

        with tracer.start_as_current_span("http-request") as span:
            expected_trace = format(span.get_span_context().trace_id, "032x")
            stream = bridge.stream(_make_trace_recording_factory(release, observed))

        assert get_current_trace_id() is None
        assert next(stream)["type"] == "RAW"
        assert next(stream)["type"] == "RAW"
        assert get_current_trace_id() is None
        release.set()
        items = _consume_checking_no_leak(stream)

        assert [item["type"] for item in items] == ["RUN_STARTED", "RUN_FINISHED"]
        assert observed == {
            "factory_trace": expected_trace,
            "factory_traceparent": expected_trace,
            "second_event_trace": expected_trace,
            "close_trace": expected_trace,
        }
        assert get_current_trace_id() is None

    def test_early_close_does_not_leak_context(self):
        tracer = _make_tracer()
        bridge = HeartbeatStreamBridge(max_workers=2, heartbeat_interval=0.01)
        entered, release, closed = Event(), Event(), Event()

        def upstream():
            entered.set()
            try:
                assert release.wait(2)
                yield {"type": "RUN_STARTED"}
            finally:
                closed.set()

        with tracer.start_as_current_span("http-request"):
            stream = bridge.stream(upstream())

        try:
            assert get_current_trace_id() is None
            assert next(stream)["type"] == "RAW"
            assert entered.wait(2)
            stream.close()
            assert get_current_trace_id() is None
        finally:
            release.set()
        assert closed.wait(2)


class TestEncodeAguiSseTracePropagation:
    def test_normal_stream_persists_events_and_finishes_with_original_trace(self):
        tracer = _make_tracer()
        _, writer, traces, statuses = _make_trace_recording_writer()
        events = [item["event"] for item in _TEXT_STREAM_EVENTS]

        with tracer.start_as_current_span("http-request") as span:
            expected_trace = format(span.get_span_context().trace_id, "032x")
            sse = encode_agui_sse(iter(events), run_id="run-trace", session_code="sess-trace", writer=writer)

        assert get_current_trace_id() is None
        frames = _consume_checking_no_leak(sse)

        assert len(frames) == len(events)
        assert traces["create_content"] == [expected_trace]
        assert traces["update_session"] == [expected_trace]
        assert statuses == ["finished"]
        assert get_current_trace_id() is None

    def test_fallback_on_complete_inherits_original_trace(self):
        tracer = _make_tracer()
        captured: list[tuple[str, str | None]] = []
        events = [{"type": "TEXT_MESSAGE_CONTENT", "delta": "hello"}, {"type": "RUN_FINISHED"}]

        with tracer.start_as_current_span("http-request") as span:
            expected_trace = format(span.get_span_context().trace_id, "032x")
            sse = encode_agui_sse(
                iter(events),
                run_id="run-1",
                session_code="sess-1",
                writer=None,
                on_complete=lambda text: captured.append((text, get_current_trace_id())),
            )

        assert get_current_trace_id() is None
        assert len(_consume_checking_no_leak(sse)) == 2
        assert captured == [("hello", expected_trace)]
        assert get_current_trace_id() is None

    @pytest.mark.parametrize("failure_mode", ["gateway_error", "unexpected_error", "missing_terminal"])
    def test_error_paths_inherit_trace_and_do_not_leak(self, failure_mode):
        tracer = _make_tracer()
        _, writer, traces, statuses = _make_trace_recording_writer()

        def _failing_events():
            yield {"type": "RUN_STARTED", "threadId": "sess-trace", "runId": "run-trace"}
            if failure_mode == "gateway_error":
                raise ChannelGatewayError("gateway timeout", status_code=504)
            if failure_mode == "unexpected_error":
                raise RuntimeError("boom")

        with tracer.start_as_current_span("http-request") as span:
            expected_trace = format(span.get_span_context().trace_id, "032x")
            sse = encode_agui_sse(_failing_events(), run_id="run-trace", session_code="sess-trace", writer=writer)

        assert get_current_trace_id() is None
        frames = _consume_checking_no_leak(sse)

        assert '"RUN_ERROR"' in frames[-1].decode("utf-8")
        assert traces["create_content"] == [expected_trace]
        assert traces["update_session"] == [expected_trace]
        assert statuses == ["failed"]
        assert get_current_trace_id() is None

    def test_generator_exit_closes_upstream_and_finishes_writer_in_trace(self):
        tracer = _make_tracer()
        _, writer, traces, statuses = _make_trace_recording_writer()
        upstream_closed: list[str | None] = []

        def _upstream():
            try:
                yield {"type": "RUN_STARTED", "threadId": "sess-trace", "runId": "run-trace"}
                yield {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "part"}
            finally:
                upstream_closed.append(get_current_trace_id())

        with tracer.start_as_current_span("http-request") as span:
            expected_trace = format(span.get_span_context().trace_id, "032x")
            sse = encode_agui_sse(_upstream(), run_id="run-trace", session_code="sess-trace", writer=writer)

        assert get_current_trace_id() is None
        assert b"RUN_STARTED" in next(sse)
        sse.close()
        assert get_current_trace_id() is None
        assert upstream_closed == [expected_trace]
        assert traces["update_session"] == [expected_trace]
        assert statuses == ["finished"]

    def test_stream_restores_existing_caller_span_across_yields(self):
        tracer = _make_tracer()
        captured: list[str | None] = []
        events = [{"type": "TEXT_MESSAGE_CONTENT", "delta": "hi"}, {"type": "RUN_FINISHED"}]

        with tracer.start_as_current_span("request-a") as span_a:
            trace_a = format(span_a.get_span_context().trace_id, "032x")
            sse = encode_agui_sse(
                iter(events),
                run_id="run-1",
                session_code="sess-1",
                writer=None,
                on_complete=lambda _text: captured.append(get_current_trace_id()),
            )

        with tracer.start_as_current_span("request-b") as span_b:
            trace_b = format(span_b.get_span_context().trace_id, "032x")
            assert trace_a != trace_b
            for _frame in sse:
                assert get_current_trace_id() == trace_b
            assert get_current_trace_id() == trace_b

        assert captured == [trace_a]
        assert get_current_trace_id() is None

    def test_events_close_exception_still_finishes_writer_in_trace(self):
        tracer = _make_tracer()
        _, writer, traces, statuses = _make_trace_recording_writer()

        class _BrokenCloseEvents:
            def __iter__(self):
                return self

            def __next__(self):
                raise StopIteration

            def close(self):
                raise RuntimeError("close failed")

        with tracer.start_as_current_span("http-request") as span:
            expected_trace = format(span.get_span_context().trace_id, "032x")
            sse = encode_agui_sse(_BrokenCloseEvents(), run_id="run-trace", session_code="sess-trace", writer=writer)

        assert get_current_trace_id() is None
        frames = _consume_checking_no_leak(sse)
        assert '"RUN_ERROR"' in frames[-1].decode("utf-8")
        assert traces["update_session"] == [expected_trace]
        assert statuses == ["failed"]
        assert get_current_trace_id() is None


def _make_blocking_post(
    serving_headers: dict[str, str], entered: Event, release: Event, finished: Event, closed: Event
):
    def blocking_post(url, json=None, headers=None, stream=False, allow_redirects=True, timeout=None):
        serving_headers.update(headers or {})
        entered.set()
        try:
            assert release.wait(2)
            return _FakeNdjsonResponse(200, [{"type": "RUN_FINISHED"}], on_close=closed.set)
        finally:
            finished.set()

    return blocking_post


class TestCrawChatCompletionStreamingTracePropagation:
    def test_streaming_response_keeps_trace_id_for_serving_and_writer_after_request_span_ends(self, monkeypatch):
        tracer = _make_tracer()
        platform_client, _, traces, statuses = _make_trace_recording_writer()
        view = _setup_streaming_view(monkeypatch, platform_client)
        serving_headers: dict[str, str] = {}

        def fake_post(url, json=None, headers=None, stream=False, allow_redirects=True, timeout=None):
            serving_headers.update(headers or {})
            return _FakeNdjsonResponse(200, _TEXT_STREAM_EVENTS)

        monkeypatch.setattr("bk_plugin.services.channel_gateway.requests.post", fake_post)
        with tracer.start_as_current_span("POST /bk_plugin/plugin_api/chat_completion/") as span:
            expected_trace = format(span.get_span_context().trace_id, "032x")
            response = view.create(_make_streaming_request())

        # 模拟 Django OTel 中间件在 StreamingHttpResponse 返回后立即结束并 detach 请求 Span
        assert isinstance(response, StreamingHttpResponse)
        assert response["Otel-Trace-Id"] == expected_trace
        assert get_current_trace_id() is None
        assert serving_headers == {}

        chunks = _consume_checking_no_leak(response.streaming_content)
        response.close()

        assert len(chunks) >= 6
        assert _extract_traceparent_trace_id(serving_headers) == expected_trace
        assert traces["create_content"] == [expected_trace]
        assert traces["update_session"] == [expected_trace, expected_trace]
        assert statuses == ["running", "finished"]
        assert get_current_trace_id() is None

    def test_streaming_response_fallback_on_complete_inherits_trace_id(self, monkeypatch):
        tracer = _make_tracer()
        view = _setup_streaming_view(monkeypatch, None)
        serving_headers: dict[str, str] = {}
        saved_calls: list[tuple[str, str | None]] = []

        def fake_save_content(self, *, session_code, role, content, turn_id=None):
            saved_calls.append((content, get_current_trace_id()))

        def fake_post(url, json=None, headers=None, stream=False, allow_redirects=True, timeout=None):
            serving_headers.update(headers or {})
            return _FakeNdjsonResponse(
                200,
                [{"type": "TEXT_MESSAGE_CONTENT", "delta": "fallback reply"}, {"type": "RUN_FINISHED"}],
            )

        monkeypatch.setattr(chat_api.SessionManager, "save_content", fake_save_content)
        monkeypatch.setattr("bk_plugin.services.channel_gateway.requests.post", fake_post)
        with tracer.start_as_current_span("POST /bk_plugin/plugin_api/chat_completion/") as span:
            expected_trace = format(span.get_span_context().trace_id, "032x")
            response = view.create(_make_streaming_request(session_code=""))

        assert response["Otel-Trace-Id"] == expected_trace
        assert get_current_trace_id() is None
        _consume_checking_no_leak(response.streaming_content)
        response.close()

        assert _extract_traceparent_trace_id(serving_headers) == expected_trace
        assert saved_calls == [("fallback reply", expected_trace)]
        assert get_current_trace_id() is None

    def test_streaming_response_upstream_error_inherits_trace_without_leak(self, monkeypatch):
        tracer = _make_tracer()
        platform_client, _, traces, statuses = _make_trace_recording_writer()
        view = _setup_streaming_view(monkeypatch, platform_client)
        serving_headers: dict[str, str] = {}

        def failing_post(url, json=None, headers=None, stream=False, allow_redirects=True, timeout=None):
            serving_headers.update(headers or {})
            raise requests.ConnectionError("upstream down")

        monkeypatch.setattr("bk_plugin.services.channel_gateway.requests.post", failing_post)
        with tracer.start_as_current_span("POST /bk_plugin/plugin_api/chat_completion/") as span:
            expected_trace = format(span.get_span_context().trace_id, "032x")
            response = view.create(_make_streaming_request())

        assert get_current_trace_id() is None
        frames = _consume_checking_no_leak(response.streaming_content)
        response.close()

        assert _extract_traceparent_trace_id(serving_headers) == expected_trace
        assert '"RUN_ERROR"' in frames[-1].decode("utf-8")
        assert traces["create_content"] == [expected_trace]
        assert traces["update_session"] == [expected_trace, expected_trace]
        assert statuses == ["running", "failed"]
        assert get_current_trace_id() is None

    def test_streaming_response_early_disconnect_inherits_trace_without_leak(self, monkeypatch):
        tracer = _make_tracer()
        platform_client, _, traces, statuses = _make_trace_recording_writer()
        view = _setup_streaming_view(monkeypatch, platform_client)
        serving_headers: dict[str, str] = {}
        entered, release, finished, closed = Event(), Event(), Event(), Event()
        blocking_post = _make_blocking_post(serving_headers, entered, release, finished, closed)
        monkeypatch.setattr(channel_gateway, "FIRST_CHUNK_HEARTBEAT_SECONDS", 0.01)
        monkeypatch.setattr("bk_plugin.services.channel_gateway.requests.post", blocking_post)

        with tracer.start_as_current_span("POST /bk_plugin/plugin_api/chat_completion/") as span:
            expected_trace = format(span.get_span_context().trace_id, "032x")
            response = view.create(_make_streaming_request())

        assert get_current_trace_id() is None
        iterator = iter(response.streaming_content)
        try:
            assert b"heartbeat" in next(iterator)
            assert entered.wait(2)
            assert get_current_trace_id() is None
            response.close()
        finally:
            release.set()

        assert finished.wait(2) and closed.wait(2)
        assert _extract_traceparent_trace_id(serving_headers) == expected_trace
        assert traces["update_session"] == [expected_trace, expected_trace]
        assert statuses == ["running", "finished"]
        assert get_current_trace_id() is None


@pytest.mark.parametrize(
    "mode", ["normal", "early", "unused", "error", "abort", "request_error", "run_error", "400", "502"]
)
def test_client_lifetime_matches_consumption(monkeypatch, mode):
    provider = TracerProvider()
    exported = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exported))
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(channel_gateway.trace, "get_tracer", lambda _: tracer)
    headers = {}
    status = int(mode) if mode.isdigit() else 200
    events = _TEXT_STREAM_EVENTS[:1] if mode == "error" else _TEXT_STREAM_EVENTS
    if mode == "run_error":
        events = [*_TEXT_STREAM_EVENTS[:1], {"type": "RUN_ERROR"}]
    response = _FakeNdjsonResponse(status, events)
    response.json = lambda: {"message": "private"}

    def post(*args, **kwargs):
        assert not is_http_instrumentation_enabled()
        headers.update(kwargs["headers"])
        if mode == "request_error":
            raise requests.ConnectionError("private")
        return response

    monkeypatch.setattr(requests, "post", post)
    client = channel_gateway.ChannelGatewayServingClient()
    with tracer.start_as_current_span("entry", kind=trace.SpanKind.SERVER) as entry:
        try:
            stream = client.stream_serving(
                session_code="sess-trace", run_id="run-trace", text="private", access_token="fake"
            )
        except ChannelGatewayError as exc:
            assert mode in {"request_error", "400", "502"}
            if status != 200:
                assert response.closed and exc.status_code == status
        else:
            assert not exported.get_finished_spans()
            if mode != "unused":
                next(stream)
                assert not exported.get_finished_spans()
            if mode == "error":
                with pytest.raises(ChannelGatewayError):
                    list(stream)
            elif mode == "run_error":
                assert list(stream) == [{"type": "RUN_ERROR"}]
            elif mode == "normal":
                assert list(stream)[-1]["type"] == "RUN_FINISHED"
            elif mode == "abort":
                stream.abort()
            stream.close()
            stream.close()
            assert response.closed
        assert is_http_instrumentation_enabled()
        assert trace.get_current_span() is entry
        (client_span,) = exported.get_finished_spans()
        assert client_span.kind == trace.SpanKind.CLIENT
        assert client_span.parent == entry.get_span_context()
        assert (
            headers["X-Aidev-Serving-Span"]
            == headers["traceparent"].split("-")[2]
            == trace.format_span_id(client_span.context.span_id)
        )
        assert "private" not in client_span.to_json()
        if mode != "request_error":
            assert client_span.attributes["http.response.status_code"] == status
        assert (client_span.status.status_code == trace.StatusCode.ERROR) == (
            mode in {"request_error", "error", "400", "502", "run_error"}
        )


@pytest.mark.parametrize("consume", [False, True])
def test_response_body_span_is_lazy_and_scoped(monkeypatch, consume):
    provider = TracerProvider()
    exported = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exported))
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(trace, "get_tracer", lambda _: tracer)

    def post(*args, **kwargs):
        return _FakeNdjsonResponse(200, _TEXT_STREAM_EVENTS)

    monkeypatch.setattr(requests, "post", post)
    platform_client, _, _, _ = _make_trace_recording_writer()
    view = _setup_streaming_view(monkeypatch, platform_client)
    with tracer.start_as_current_span("entry", kind=trace.SpanKind.SERVER) as server:
        response = view.create(_make_streaming_request())
    assert len(exported.get_finished_spans()) == 1
    if consume:
        list(response.streaming_content)
    response.close()
    spans = exported.get_finished_spans()
    if consume:
        entry, client, body = spans
        assert body.name == "chat.response.stream"
        assert body.parent == server.get_span_context()
        assert client.parent == body.context
        assert entry.end_time <= body.start_time <= client.start_time <= client.end_time <= body.end_time
    else:
        assert len(spans) == 1
    assert get_current_trace_id() is None


def test_noop_tracer_omits_client_marker(monkeypatch):
    headers = {}

    def post(*args, **kwargs):
        headers.update(kwargs["headers"])
        return _FakeNdjsonResponse(200, _TEXT_STREAM_EVENTS)

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(trace, "get_tracer", lambda _: trace.NoOpTracer())
    stream = channel_gateway.ChannelGatewayServingClient().stream_serving(
        session_code="sess-trace", run_id="run-trace", text="hello", access_token="fake"
    )
    stream.close()
    assert "X-Aidev-Serving-Span" not in headers


@pytest.mark.parametrize("fail", [True, False])
def test_body_closes_active_client_on_disconnect_or_encoder_failure(monkeypatch, fail):
    provider = TracerProvider()
    exported = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exported))
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(trace, "get_tracer", lambda _: tracer)
    upstream = _FakeNdjsonResponse(200, _TEXT_STREAM_EVENTS)
    monkeypatch.setattr(requests, "post", lambda *a, **kw: upstream)
    if fail:

        def broken(events, **kwargs):
            try:
                next(events)
                next(events)
                yield b"partial"
                raise ValueError("encoder failed")
            finally:
                events.close()

        monkeypatch.setattr(chat_api, "_encode_agui_sse", broken)
    platform, _, _, _ = _make_trace_recording_writer()
    with tracer.start_as_current_span("entry", kind=trace.SpanKind.SERVER):
        response = _setup_streaming_view(monkeypatch, platform).create(_make_streaming_request())
    content = iter(response.streaming_content)
    if fail:
        assert next(content) == b"partial"
        with pytest.raises(ValueError, match="encoder failed"):
            next(content)
    else:
        next(content)
        next(content)
        assert len(exported.get_finished_spans()) == 1
    response.close()
    assert upstream.closed
    entry, client, body = exported.get_finished_spans()
    assert client.kind == trace.SpanKind.CLIENT and client.parent == body.context
    assert body.name == "chat.response.stream" and body.parent == entry.context
    assert body.status.status_code == (trace.StatusCode.ERROR if fail else trace.StatusCode.UNSET)
    assert client.status.status_code == trace.StatusCode.UNSET
    assert get_current_trace_id() is None
