from unittest.mock import MagicMock

import pytest

from aidev_agent.utils import tracing


def test_get_current_trace_id_returns_active_trace_id(monkeypatch):
    context = MagicMock(trace_id=int("a" * 32, 16))
    span = MagicMock()
    span.get_span_context.return_value = context
    trace_api = MagicMock()
    trace_api.get_current_span.return_value = span
    monkeypatch.setattr(tracing, "trace", trace_api)

    assert tracing.get_current_trace_id() == "a" * 32


def test_get_current_trace_id_without_otel(monkeypatch):
    monkeypatch.setattr(tracing, "trace", None)

    assert tracing.get_current_trace_id() is None


def test_current_span_events_noop_without_otel(monkeypatch):
    monkeypatch.setattr(tracing, "trace", None)
    span = tracing.get_current_span()
    span.add_event("sandbox.retry", {"retry.count": 1})
    span.set_attribute("sandbox.retry_count", 1)
    assert not span.is_recording()


def test_recording_span_can_force_a_new_root(monkeypatch):
    tracer = MagicMock()
    monkeypatch.setattr(tracing, "_agent_tracer", tracer)
    context = MagicMock()
    context_api = MagicMock()
    context_api.Context.return_value = context
    monkeypatch.setattr(tracing, "context_api", context_api)

    with tracing.recording_span("entrypoint", root=True):
        pass

    tracer.start_as_current_span.assert_called_once_with(
        "entrypoint",
        attributes={},
        record_exception=False,
        set_status_on_exception=False,
        context=context,
    )


def test_recording_span_can_use_global_tracer(monkeypatch):
    agent_tracer = MagicMock()
    global_tracer = MagicMock()
    trace_api = MagicMock()
    trace_api.get_tracer.return_value = global_tracer
    monkeypatch.setattr(tracing, "_agent_tracer", agent_tracer)
    monkeypatch.setattr(tracing, "trace", trace_api)

    with tracing.recording_span("application-module", use_global_tracer=True):
        pass

    trace_api.get_tracer.assert_called_once_with(tracing.__name__)
    global_tracer.start_as_current_span.assert_called_once_with(
        "application-module",
        attributes={},
        record_exception=False,
        set_status_on_exception=False,
    )
    agent_tracer.start_as_current_span.assert_not_called()


def test_global_tracer_changes_only_selected_span_service(monkeypatch):
    agent_provider, agent_exporter = _memory_provider("ai-skill-stag")
    module_provider, module_exporter = _memory_provider("ai-skill-stag-default")
    monkeypatch.setattr(tracing, "_agent_tracer", agent_provider.get_tracer("agent"))
    monkeypatch.setattr(tracing.trace, "get_tracer", lambda _: module_provider.get_tracer("module"))
    try:
        with tracing.recording_span("parent") as parent:
            with tracing.recording_span("selected", use_global_tracer=True):
                pass
            with tracing.recording_span("unchanged"):
                pass
        selected = module_exporter.get_finished_spans()[0]
        unchanged = next(span for span in agent_exporter.get_finished_spans() if span.name == "unchanged")
        assert selected.resource.attributes["service.name"] == "ai-skill-stag-default"
        assert unchanged.resource.attributes["service.name"] == "ai-skill-stag"
        assert selected.parent.span_id == unchanged.parent.span_id == parent.context.span_id
    finally:
        agent_provider.shutdown()
        module_provider.shutdown()


# ---------------------------------------------------------------------- #
# propagated_trace_context / trace_headers（原 test_approval_trace.py 并入；
# 其 test 1 依赖的 _create_approval_from_target 已随 43-04 建单迁移删除，
# X-BKAIDEV-USER 头注入由 test_approval_methods.py 覆盖）
# ---------------------------------------------------------------------- #


def _memory_provider(service_name):
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider, exporter


def _install_memory_tracer(monkeypatch):
    """安装真实 SDK tracer（需 opentelemetry.sdk），返回 (exporter, provider)。"""
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(tracing, "_agent_tracer", provider.get_tracer("test"))
    return provider


@pytest.mark.parametrize("carrier", [{}, None, {"traceparent": "invalid"}, {"baggage": "private=value"}])
def test_invalid_durable_parent_does_not_adopt_worker_trace(monkeypatch, carrier):
    """无效/缺失 durable parent 不采纳上下文，退出 propagated 块后回到 worker span。"""
    provider = _install_memory_tracer(monkeypatch)
    try:
        with tracing.recording_span("unrelated-worker") as worker:
            with tracing.propagated_trace_context(carrier):
                assert not tracing.trace.get_current_span().get_span_context().is_valid
            assert tracing.trace.get_current_span() is worker
    finally:
        provider.shutdown()


def test_trace_headers_noop_without_otel(monkeypatch):
    """无 OTel propagator 时 trace_headers 返回空 dict，propagated_trace_context 安全 no-op。"""
    monkeypatch.setattr(tracing, "TraceContextTextMapPropagator", None)
    assert tracing.trace_headers() == {}
    with tracing.propagated_trace_context({"traceparent": "invalid"}):
        pass


@pytest.mark.parametrize(
    ("carrier", "expected"),
    [
        ({"traceparent": f"00-{'a' * 32}-{'1' * 16}-01"}, "a" * 32),
        ({"Traceparent": f" 00-{'A' * 32}-{'1' * 16}-00 "}, "a" * 32),
        ({"traceparent": f"00-{'0' * 32}-{'1' * 16}-01"}, None),
        ({"traceparent": "invalid"}, None),
        ({}, None),
        (None, None),
    ],
)
def test_extract_trace_id_parses_w3c_traceparent(carrier, expected):
    assert tracing.extract_trace_id(carrier) == expected


def test_recording_span_error_semantics(monkeypatch):
    """recording_span 须为空文案异常写入类型名、次生异常保留主因描述且不标红 GeneratorExit。"""
    assert tracing.format_exception_description(TimeoutError()) == "TimeoutError"
    assert tracing.format_exception_description(RuntimeError(" broker down ")) == "broker down"

    provider, exporter = _memory_provider("agent")
    monkeypatch.setattr(tracing, "_agent_tracer", provider.get_tracer("agent"))
    try:
        with pytest.raises(TimeoutError), tracing.recording_span("empty-err"):
            raise TimeoutError()
        with pytest.raises(TimeoutError), tracing.recording_span("dual-err") as span:
            tracing.record_span_error(span, ValueError("upstream boom"), error_type_attr="producer_error_type")
            raise TimeoutError()
        with pytest.raises(GeneratorExit), tracing.recording_span("gen-exit"):
            raise GeneratorExit()

        empty_span, dual_span, exit_span = exporter.get_finished_spans()
        assert empty_span.status.status_code == tracing.trace.StatusCode.ERROR
        assert empty_span.status.description == "TimeoutError"
        assert [event.name for event in empty_span.events] == ["exception"]

        assert dual_span.status.status_code == tracing.trace.StatusCode.ERROR
        assert dual_span.status.description == "upstream boom"
        assert dual_span.attributes["producer_error_type"] == "ValueError"
        assert [e.attributes["exception.type"] for e in dual_span.events if e.name == "exception"] == [
            "ValueError",
            "TimeoutError",
        ]

        assert exit_span.status.status_code == tracing.trace.StatusCode.UNSET
        assert exit_span.events == ()
    finally:
        provider.shutdown()
