import asyncio
import base64
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import grpc
import pytest
from aidev_agent_adapter.telemetry import otel
from aidev_agent_adapter.telemetry.platform_otlp import (
    FallbackSpanExporter,
    create_platform_exporter,
    parse_platform_trace_target,
)
from aiohttp import web
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2_grpc import (
    TraceServiceServicer,
    add_TraceServiceServicer_to_server,
)
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExportResult


def _target(endpoint="https://traces.invalid:443", token="synthetic-token"):
    payload = {"otel_url": endpoint, "otel_token": token, "metrics": {"agent_access_token": "not-for-traces"}}
    return parse_platform_trace_target(base64.b64encode(json.dumps(payload).encode()).decode())


@pytest.mark.parametrize(
    "endpoint,token",
    [
        ("https://collector.invalid:bad", "good"),
        ("https://alice:secret@collector.invalid", "good"),
        ("https://collector.invalid?a=secret", "good"),
        ("https://collector.invalid", "token\nsecret"),
        ("https://collector.invalid", ""),
    ],
)
def test_invalid_agent_info_cannot_configure_exporter(endpoint, token):
    assert _target(endpoint, token) is None


@pytest.mark.parametrize("raw", [None, "not base64", "bnVsbA=="])
def test_absent_or_malformed_agent_info_is_ignored(raw):
    assert parse_platform_trace_target(raw) is None


@pytest.mark.parametrize("status", [SpanExportResult.SUCCESS, SpanExportResult.FAILURE])
async def test_platform_transport_preserves_ids_and_falls_back_once(monkeypatch, status):
    provider = TracerProvider()
    relay = otel.RelaySpanProcessor()
    provider.add_span_processor(relay)
    monkeypatch.setattr(otel, "_relay", relay)
    exporter = Mock()
    exporter.export.return_value = status
    monkeypatch.setattr(otel, "create_platform_exporter", lambda _: exporter)
    tracer = provider.get_tracer(__name__)
    with tracer.start_as_current_span("agent.run") as parent:
        async with otel.platform_engine_export(_target()):
            with tracer.start_as_current_span("hermes.tool.execution") as span:
                span_id = span.context.span_id
                span.set_attribute("gen_ai.tool.type", "read")
                span.set_attribute("gen_ai.tool.call.arguments", "private")
                span.set_status(otel.StatusCode.ERROR, "private")
    exporter.export.assert_called_once()
    (exported,) = exporter.export.call_args.args[0]
    assert exported.context.span_id == span_id
    assert exported.parent.trace_id == parent.context.trace_id
    assert exported.parent.span_id == parent.context.span_id
    assert exported.resource.attributes["service.name"] == "hermes-agent"
    assert exported.attributes == {"gen_ai.tool.type": "read"}
    assert exported.status.description is None
    names = {item["name"] for item in relay.drain(10)}
    assert ("hermes.tool.execution" in names) == (status == SpanExportResult.FAILURE)


class _Collector(TraceServiceServicer):
    def __init__(self):
        self.received = []

    def Export(self, request, context):
        self.received.append((dict(context.invocation_metadata()), request))
        return ExportTraceServiceResponse()


def _span():
    provider = TracerProvider()
    span = provider.get_tracer(__name__).start_span("openclaw.model.call")
    span.end()
    return span


def test_real_grpc_export_uses_sdk_wire_contract(monkeypatch):
    monkeypatch.delenv("BKAI_AGENT_OTEL_EXPORTER_TYPE", raising=False)
    collector = _Collector()
    with ThreadPoolExecutor(max_workers=1) as executor:
        server = grpc.server(executor)
        add_TraceServiceServicer_to_server(collector, server)
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        exporter = create_platform_exporter(_target(f"http://127.0.0.1:{port}"))
        try:
            assert exporter.export([_span()]) == SpanExportResult.SUCCESS
        finally:
            exporter.shutdown()
            server.stop(0).wait()
    ((metadata, request),) = collector.received
    assert metadata["x-bk-token"] == "synthetic-token"
    assert request.resource_spans[0].scope_spans[0].spans[0].name == "openclaw.model.call"


@pytest.mark.parametrize("redirect", [False, True])
async def test_real_http_export_never_forwards_token_on_redirect(monkeypatch, redirect):
    monkeypatch.setenv("BKAI_AGENT_OTEL_EXPORTER_TYPE", "http")
    received = []

    async def handler(request):
        received.append((request.path, request.headers.get("x-bk-token"), await request.read()))
        if redirect:
            raise web.HTTPTemporaryRedirect(location="/must-not-follow")
        return web.Response(body=ExportTraceServiceResponse().SerializeToString())

    app = web.Application()
    app.router.add_post("/{path:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        exporter = create_platform_exporter(_target(f"http://127.0.0.1:{runner.addresses[0][1]}"))
        try:
            expected = SpanExportResult.FAILURE if redirect else SpanExportResult.SUCCESS
            assert await asyncio.to_thread(exporter.export, [_span()]) == expected
        finally:
            exporter.shutdown()
    finally:
        await runner.cleanup()
    ((path, token, payload),) = received
    assert path == "/v1/traces" and token == "synthetic-token"
    assert ExportTraceServiceRequest.FromString(payload).resource_spans[0].scope_spans[0].spans[0].name


def test_remote_error_details_never_reach_adapter_log(caplog):
    primary = Mock()
    wire_logger = logging.getLogger("opentelemetry.exporter.otlp.proto.grpc.exporter")

    def reject(_):
        wire_logger.error("remote response might echo credentials")
        return SpanExportResult.FAILURE

    primary.export.side_effect = reject
    fallback = Mock()
    exporter = FallbackSpanExporter(primary, fallback)
    assert exporter.export([_span()]) == SpanExportResult.SUCCESS
    fallback.assert_called_once()
    assert "might echo credentials" not in caplog.text
    assert "falling back to Channel span relay" in caplog.text
    wire_logger.error("unrelated other-exporter diagnostic")
    assert "unrelated other-exporter diagnostic" in caplog.text
