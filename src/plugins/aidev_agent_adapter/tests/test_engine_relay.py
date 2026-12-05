import httpx
import pytest
from aidev_agent_adapter.telemetry import otel
from aidev_agent_adapter.telemetry.engine_relay import engine_trace_receiver
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Status
from opentelemetry.sdk.trace import TracerProvider


@pytest.mark.parametrize("code", [Status.STATUS_CODE_OK, Status.STATUS_CODE_ERROR])
async def test_engine_relay_accepts_only_safe_metadata(monkeypatch, tmp_path, settings, code):
    monkeypatch.setattr(otel, "OTEL_PLUGIN_DIR", tmp_path)
    relay = otel.RelaySpanProcessor()
    monkeypatch.setattr(otel, "_relay", relay)
    provider = TracerProvider()
    provider.add_span_processor(relay)
    run = provider.get_tracer(__name__).start_span("agent.run")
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
    (record,) = relay.drain(10)
    assert record["parent_span_id"] == span.parent_span_id.hex() and record["span_id"] == span.span_id.hex()
    assert record["attributes"] == {"gen_ai.request.model": "test"}
    assert record["status"] == Status.StatusCode.Name(code).removeprefix("STATUS_CODE_")
    assert "private" not in repr(record)
