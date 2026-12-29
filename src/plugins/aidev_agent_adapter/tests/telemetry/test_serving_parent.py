import asyncio
from unittest.mock import Mock

import pytest
from aidev_agent_adapter.services.runner import _turn_context
from aidev_agent_adapter.telemetry import otel
from opentelemetry import context
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["hermes", "pi", "opencode", "openclaw"])
async def test_application_parent_is_turn_local(engine):
    provider = TracerProvider()
    relay = otel.RelaySpanProcessor(app_code="demo-app")
    provider.add_span_processor(relay)
    app = Mock(target_key=("app", "", ""), capture_content=False)
    platform = Mock(target_key=("platform", "", ""), capture_content=False)
    primary = Mock(target_key=("primary", "", ""), capture_content=False)
    duplicate = Mock(target_key=primary.target_key, capture_content=True)
    reserved = Mock(target_key=("reserved", "", ""), capture_content=True)
    relay.set_platform(
        primary, (platform,), reserved_keys=(primary.target_key, platform.target_key, reserved.target_key)
    )
    relay.set_extra_processors((app, platform, duplicate, reserved))
    tracer = provider.get_tracer(__name__)

    async def run(n, client, trace_id=1):
        frame = {"traceparent": f"00-{1:032x}-{n:016x}-01"}
        if client:
            frame["serving_trace"] = {"traceparent": f"00-{trace_id:032x}-{client:016x}-01"}
        attrs = {"aidev.run.id": str(n), "aidev.engine.code": engine}
        token = context.attach(_turn_context(frame, str(n)))
        try:
            await asyncio.sleep(0)
            tracer.start_span("turn.queue", attributes=attrs).end()
            with tracer.start_as_current_span("agent.execution", attributes=attrs):
                await asyncio.sleep(0)
                with tracer.start_as_current_span(
                    "invoke_agent demo", attributes={**attrs, "gen_ai.operation.name": "invoke_agent"}
                ):
                    tracer.start_span(
                        "chat_model.generate", attributes={**attrs, "gen_ai.operation.name": "chat"}
                    ).end()
                    tracer.start_span(
                        "tool.execution", attributes={**attrs, "gen_ai.operation.name": "execute_tool"}
                    ).end()
        finally:
            context.detach(token)

    await asyncio.gather(run(10, 20), run(11, 21), run(12, None), run(13, 23, 2))
    duplicate.try_submit.assert_not_called()
    reserved.try_submit.assert_not_called()
    for processor in (app, platform, primary):
        spans = [c.args[0] for c in processor.try_submit.call_args_list]
        assert len(spans) == 20
        for n in range(10, 14):
            turn = {s.name: s for s in spans if s.attributes["aidev.run.id"] == str(n)}
            expected = n + 10 if processor is app and n < 12 else n
            assert turn["turn.queue"].parent.span_id == turn["agent.execution"].parent.span_id == expected
            assert turn["invoke_agent demo"].parent.span_id == turn["agent.execution"].context.span_id
            for name in ("chat_model.generate", "tool.execution"):
                assert turn[name].parent.span_id == turn["invoke_agent demo"].context.span_id
            assert all(s.resource.attributes["service.name"] == "demo-app" for s in turn.values())
    assert not context.get_value(otel.SERVING_PARENT)
    tracer.start_span("adapter.prepare").end()
    assert app.try_submit.call_args.args[0].resource.attributes["service.name"] == "aidev-agent-adapter"
    assert platform.try_submit.call_args.args[0].resource.attributes["service.name"] == "aidev-agent-adapter"
    provider.shutdown()


def test_direct_processor_keeps_original_parent_and_isolates_application():
    provider = TracerProvider(resource=otel.Resource({"service.name": "demo"}))
    processor = otel._ExtraOtelProcessor(Mock(), target_key=("test", "", ""), app_code="demo")
    provider.add_span_processor(processor)
    submitted = []
    processor.try_submit = submitted.append
    parent = _turn_context(
        {"traceparent": f"00-{1:032x}-{2:016x}-01", "serving_trace": {"traceparent": f"00-{1:032x}-{3:016x}-01"}}, "run"
    )
    token = context.attach(parent)
    try:
        tracer = provider.get_tracer(__name__)
        original = tracer.start_span("turn.queue", attributes={"aidev.run.id": "run"})
        original.end()
        tracer.start_span("turn.queue", attributes={"aidev.run.id": "other"}).end()
        assert original.parent.span_id == 2
        assert [span.parent.span_id for span in submitted] == [3, 2]
        assert submitted[0].resource.attributes["service.name"] == "demo"
    finally:
        context.detach(token)
        provider.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("app_code", ["", "trusted-app"])
@pytest.mark.parametrize(
    ("engine", "fallback"),
    [("pi", "pi-agent"), ("hermes", "hermes-agent"), ("opencode", "opencode"), ("openclaw", "openclaw-gateway")],
)
async def test_direct_and_extra_service_scope(monkeypatch, app_code, engine, fallback):
    direct, extra = InMemorySpanExporter(), InMemorySpanExporter()
    monkeypatch.setattr(otel, "_relay", None)
    monkeypatch.setattr(otel, "OTLPSpanExporter", lambda: direct)
    monkeypatch.setattr(otel, "create_platform_exporter", lambda target, *, public_apm: extra)
    monkeypatch.setattr(otel.trace, "set_tracer_provider", Mock())
    monkeypatch.setattr(otel.metrics, "set_meter_provider", Mock())
    monkeypatch.setattr(otel, "MeterProvider", Mock())
    monkeypatch.setattr(otel, "PeriodicExportingMetricReader", Mock())
    provider, _ = otel.configure_adapter_otel(app_code)
    tracer = provider.get_tracer(__name__)
    target = otel.PlatformTraceTarget("https://test.invalid", "test", "grpc")
    try:
        async with otel.extra_otel_export((target, target), provider=provider, app_code=app_code):
            attrs = {"aidev.engine.code": engine}
            tracer.start_span("adapter.prepare", attributes=attrs).end()
            tracer.start_span("turn.queue", attributes=attrs).end()
            with tracer.start_as_current_span("agent.execution", attributes=attrs) as execution:
                for name, op in [
                    ("invoke_agent demo", "invoke_agent"),
                    ("chat_model.generate", "chat"),
                    ("tool.execution", "execute_tool"),
                ]:
                    tracer.start_span(name, attributes={**attrs, "gen_ai.operation.name": op}).end()
            assert execution.resource.attributes["service.name"] == "aidev-agent-adapter"
            assert provider.force_flush()
            for exporter in (direct, extra):
                spans = exporter.get_finished_spans()
                assert len(spans) == 6
                for span in spans:
                    if span.name == "adapter.prepare":
                        expected = "aidev-agent-adapter"
                    elif span.name == "turn.queue":
                        expected = app_code or "aidev-agent-adapter"
                    else:
                        expected = app_code or fallback
                        assert span.attributes["aidev.engine.code"] == engine
                    assert span.resource.attributes["service.name"] == expected
    finally:
        provider.shutdown()


@pytest.mark.asyncio
async def test_primary_queue_is_sent_once_and_not_mirrored_twice(monkeypatch):
    relay = otel.RelaySpanProcessor(app_code="demo")
    provider = TracerProvider()
    provider.add_span_processor(relay)
    monkeypatch.setattr(otel, "_relay", relay)
    primary, duplicate = InMemorySpanExporter(), InMemorySpanExporter()
    exporters = iter((duplicate, primary))
    monkeypatch.setattr(otel, "create_platform_exporter", lambda _, *, public_apm: next(exporters))
    target = otel.PlatformTraceTarget("https://shared.invalid", "test", "grpc")
    async with otel.extra_otel_export((target,)), otel.platform_engine_export(target):
        tracer = provider.get_tracer(__name__)
        with tracer.start_as_current_span("relay") as parent:
            tracer.start_span("turn.queue").end()
            tracer.start_span("agent.execution", attributes={"aidev.engine.code": "pi"}).end()
    assert [span.name for span in primary.get_finished_spans()] == ["turn.queue", "agent.execution"]
    assert not duplicate.get_finished_spans()
    assert [item["name"] for item in relay.drain(10)] == ["turn.queue", "agent.execution"]
    assert all(
        s.parent.trace_id == parent.get_span_context().trace_id
        and s.parent.span_id == parent.get_span_context().span_id
        for s in primary.get_finished_spans()
    )
    provider.shutdown()
