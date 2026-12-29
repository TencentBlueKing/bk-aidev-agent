import httpx
import pytest
from aidev_agent_adapter.telemetry import otel
from aidev_agent_adapter.telemetry.engine_relay import engine_trace_receiver
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Status
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode


@pytest.mark.parametrize("code", [Status.STATUS_CODE_OK, Status.STATUS_CODE_ERROR])
async def test_engine_relay_accepts_only_safe_metadata(monkeypatch, tmp_path, settings, code):
    monkeypatch.setattr(otel, "OTEL_PLUGIN_DIR", tmp_path)
    relay = otel.RelaySpanProcessor()
    monkeypatch.setattr(otel, "_relay", relay)
    provider = TracerProvider()
    provider.add_span_processor(relay)
    run = provider.get_tracer(__name__).start_span("agent.execution", attributes={"aidev.engine_code": "openclaw"})
    batch = ExportTraceServiceRequest()
    scope = batch.resource_spans.add().scope_spans.add()
    span = scope.spans.add(
        name="openclaw.model.call",
        trace_id=run.context.trace_id.to_bytes(16, "big"),
        span_id=b"b" * 8,
        parent_span_id=b"c" * 8,
        start_time_unix_nano=10,
        end_time_unix_nano=20,
    )
    span.status.code = code
    span.status.message = "private"
    span.attributes.add(key="gen_ai.request.model").value.string_value = "test"
    span.attributes.add(key="gen_ai.tool.call.arguments").value.string_value = "private"
    span.events.add(name="private")
    scope.spans.add(name="private")
    async with engine_trace_receiver(settings), httpx.AsyncClient(trust_env=False) as client:
        url = settings.engine_env["OTEL_EXPORTER_OTLP_ENDPOINT"] + "/v1/traces"
        config = settings.native_config["diagnostics"]["otel"]
        assert not config["captureContent"] and not config["metrics"] and not config["logs"]
        payload = batch.SerializeToString()
        assert (await client.post(url, content=payload)).status_code == 401
        assert (await client.post(url, headers=config["headers"], content=payload)).status_code == 200
    # Legacy openclaw.* diagnostic spans are no longer exported when standard 4-span contract is enforced.
    assert relay.drain(10) == []


_DIAGNOSTICS = {"aidev.models.cache_hit": True, "aidev.models.count": 3, "aidev.models.duration_ms": 2.5}
_UNSAFE = {
    "aidev.engine_code": "pi",
    "aidev.sandbox.id": 999,
    "aidev.username": "private",
    "aidev.reason": "private",
    "aidev.reload.connect.duration_ms": 7,
    "aidev.hermes.prewarm.enabled": True,
    "gen_ai.input.messages": "private",
    "exception.message": "private",
    "aidev.token.count": 9,
    "aidev.x.count": True,
    "aidev.y.count": -1,
    "aidev.z.duration_ms": float("nan"),
    "aidev.bad.duration_ms": float("inf"),
    "aidev.huge.count": 2**45,
    "aidev.flag.enabled": "private",
}
_INVALID_NAMES = [
    "unknown.models.load",
    "hermes.models.1234",
    "hermes..load",
    "hermes.load\n",
    "hermes." + "x" * 80,
    "hermes.gen_ai.chat",
    "openclaw.gateway.reload.extra",
    "pi.rpc.prewarm.extra",
    "adapter.tool.execution",
    "hermes.model.call",
]


@pytest.mark.parametrize(
    "name",
    [
        "hermes.models.load",
        "openclaw.gateway.config.load",
        "pi.rpc.extension.init",
        "opencode.skill.download",
        "adapter.session.restore",
        "adapter.session.load.cache",
    ],
)
def test_diagnostic_outbound(name):
    provider = TracerProvider()
    relay = otel.RelaySpanProcessor()
    direct, extra, mirrored, platform = [InMemorySpanExporter() for _ in range(4)]
    secondary = otel._ExtraOtelProcessor(mirrored, target_key=("a", "b", "c"), capture_content=True)
    relay.set_extra_processors([secondary])
    provider.add_span_processor(relay)
    process = otel._DirectTraceProcessor(direct, "app", provider)
    agent = otel._ExtraOtelProcessor(platform, target_key=("g", "h", "i"), capture_content=False, platform=True)
    process.active_targets = (agent,)
    provider.add_span_processor(process)
    provider.add_span_processor(otel._ExtraOtelProcessor(extra, target_key=("d", "e", "f"), capture_content=True))
    tracer = provider.get_tracer(__name__)
    try:
        with tracer.start_as_current_span("parent") as parent:
            child = tracer.start_span(name, attributes={**_DIAGNOSTICS, **_UNSAFE}, start_time=1000)
            child.record_exception(ValueError("private"))
            child.set_status(StatusCode.ERROR, "private")
            child.end(end_time=2000)
        for invalid in _INVALID_NAMES:
            tracer.start_span(invalid).end()
    finally:
        provider.shutdown()
        secondary.shutdown()
        agent.shutdown()
    (record,) = relay.drain(64)
    assert record["name"] == name and record["attributes"] == _DIAGNOSTICS
    assert record["status"] == "ERROR" and not record["status_message"]
    assert record["parent_span_id"] == format(parent.context.span_id, "016x")
    assert record["trace_id"] == format(parent.context.trace_id, "032x")
    assert (record["start_ns"], record["end_ns"]) == (1000, 2000)
    for exporter in (direct, extra, mirrored, platform):
        (span,) = [s for s in exporter.get_finished_spans() if s.name not in ("parent", "unknown.models.load")]
        assert span.name == name and span.context.span_id == child.context.span_id
        assert dict(span.attributes) == _DIAGNOSTICS and not span.events and not span.status.description


def test_diagnostic_cardinality(monkeypatch):
    monkeypatch.setattr(otel, "monotonic", lambda: -60)
    otel._minute_budget.cache_clear()
    for i in range(129):
        suffix = chr(97 + i // 26) + chr(97 + i % 26)
        name = f"hermes.models.load.{suffix}"
        attrs = {f"aidev.{suffix}.count": 1}
        assert otel._diagnostic_name(name)
        result = otel._diagnostic_attributes(name, attrs)
        if i < 128:
            assert result == attrs
        else:
            assert result is None
            assert otel._diagnostic_attributes("hermes.models.load.aa", attrs) == {}
    assert otel._diagnostic_attributes("pi.models.load", attrs) == attrs
    monkeypatch.setattr(otel, "monotonic", lambda: 0)
    assert otel._diagnostic_attributes(name, attrs) == attrs
