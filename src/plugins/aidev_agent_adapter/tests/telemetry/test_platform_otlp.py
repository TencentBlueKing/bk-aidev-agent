import asyncio
import base64
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import grpc
import pytest
from aidev_agent_adapter.services.runner import _turn_context
from aidev_agent_adapter.telemetry import otel
from aidev_agent_adapter.telemetry.platform_otlp import (
    MirroringSpanExporter,
    PlatformTraceTarget,
    ResilientSpanExporter,
    create_platform_exporter,
    parse_extra_trace_targets,
    parse_platform_trace_target,
)
from aidev_agent_adapter.telemetry.turn_spans import open_turn_spans
from aiohttp import web
from opentelemetry import context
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
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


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
async def test_platform_transport_always_mirrors_identical_span_once(monkeypatch, status):
    provider = TracerProvider()
    relay = otel.RelaySpanProcessor()
    provider.add_span_processor(relay)
    monkeypatch.setattr(otel, "_relay", relay)
    exporter = Mock()
    exporter.export.return_value = status
    monkeypatch.setattr(otel, "create_platform_exporter", lambda _, *, public_apm: exporter)
    tracer = provider.get_tracer(__name__)
    with tracer.start_as_current_span(
        "agent.execution", kind=otel.SpanKind.SERVER, attributes={"aidev.engine.code": "hermes"}
    ) as parent:
        async with otel.platform_engine_export(_target()):
            with tracer.start_as_current_span(
                "tool.execution",
                attributes={
                    "aidev.engine.code": "hermes",
                    "gen_ai.operation.name": "execute_tool",
                    "gen_ai.tool.type": "function",
                    "gen_ai.tool.call.arguments": "private",
                    "error.type": "ToolExecutionError",
                },
            ) as span:
                span_id = span.context.span_id
                span.set_status(otel.StatusCode.ERROR, "ToolExecutionError")
    exporter.export.assert_called_once()
    (exported,) = exporter.export.call_args.args[0]
    assert exported.context.span_id == span_id
    assert exported.parent.trace_id == parent.context.trace_id
    assert exported.parent.span_id == parent.context.span_id
    assert exported.resource.attributes["service.name"] == "hermes-agent"
    assert exported.attributes == {
        "aidev.engine.code": "hermes",
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.type": "function",
        "error.type": "ToolExecutionError",
    }
    assert exported.status.description == "ToolExecutionError"
    (mirrored,) = [item for item in relay.drain(10) if item["name"] == "tool.execution"]
    assert mirrored["span_id"] == f"{span_id:016x}"
    assert mirrored["parent_span_id"] == f"{parent.context.span_id:016x}"
    assert mirrored["trace_id"] == f"{parent.context.trace_id:032x}"
    assert mirrored["attributes"] == {
        "aidev.engine.code": "hermes",
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.type": "function",
        "error.type": "ToolExecutionError",
        "aidev.otel.export.status": "direct_transport_ok" if status == SpanExportResult.SUCCESS else "fallback",
    }


async def test_saturated_direct_queue_still_preserves_channel_mirror():
    provider = TracerProvider()
    relay = otel.RelaySpanProcessor()
    provider.add_span_processor(relay)
    primary = Mock()
    unblock = Event()
    primary.export.side_effect = lambda _: SpanExportResult.SUCCESS if unblock.wait(3) else SpanExportResult.FAILURE
    processor = otel._PlatformEngineProcessor(primary, relay.mirror_engine_spans, capacity=1)
    relay.set_platform(processor)
    tracer = provider.get_tracer(__name__)
    with tracer.start_as_current_span(
        "agent.execution", kind=otel.SpanKind.SERVER, attributes={"aidev.engine.code": "hermes"}
    ):
        with tracer.start_as_current_span(
            "chat_model.generate",
            kind=otel.SpanKind.CLIENT,
            attributes={"aidev.engine.code": "hermes", "gen_ai.operation.name": "chat"},
        ) as primary_span:
            primary_id = primary_span.context.span_id
        with tracer.start_as_current_span(
            "tool.execution",
            attributes={"aidev.engine.code": "hermes", "gen_ai.operation.name": "execute_tool"},
        ) as overflow_span:
            overflow_id = overflow_span.context.span_id
    relay.set_platform(None)
    unblock.set()
    await asyncio.to_thread(processor.shutdown)
    statuses = {
        item["span_id"]: item["attributes"]["aidev.otel.export.status"]
        for item in relay.drain(10)
        if item["name"] in {"chat_model.generate", "tool.execution"}
    }
    assert statuses == {f"{primary_id:016x}": "direct_transport_ok", f"{overflow_id:016x}": "fallback"}
    primary.export.assert_called_once()


class _Collector(TraceServiceServicer):
    def __init__(self, rejected=0):
        self.received = []
        self.rejected = rejected

    def Export(self, request, context):
        self.received.append((dict(context.invocation_metadata()), request))
        response = ExportTraceServiceResponse()
        response.partial_success.rejected_spans = self.rejected
        return response


def _span():
    provider = TracerProvider()
    span = provider.get_tracer(__name__).start_span("openclaw.model.call")
    span.end()
    return span


@pytest.mark.parametrize("rejected", [0, 1])
def test_real_grpc_export_mirrors_ids_without_retries_on_partial_success(monkeypatch, rejected):
    monkeypatch.delenv("BKAI_AGENT_OTEL_EXPORTER_TYPE", raising=False)
    collector = _Collector(rejected)
    span = _span()
    mirrored = Mock()
    with ThreadPoolExecutor(max_workers=1) as executor:
        server = grpc.server(executor)
        add_TraceServiceServicer_to_server(collector, server)
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        exporter = MirroringSpanExporter(create_platform_exporter(_target(f"http://127.0.0.1:{port}")), mirrored)
        try:
            assert exporter.export([span]) == SpanExportResult.SUCCESS
        finally:
            exporter.shutdown()
            server.stop(0).wait()
    ((metadata, request),) = collector.received
    assert metadata["x-bk-token"] == "synthetic-token"
    exported = request.resource_spans[0].scope_spans[0].spans[0]
    assert exported.name == "openclaw.model.call"
    assert exported.span_id == span.context.span_id.to_bytes(8, "big")
    mirrored.assert_called_once_with([span], "fallback" if rejected else "direct_transport_ok")


@pytest.mark.parametrize("redirect,rejected", [(False, 0), (False, 1), (True, 0)])
async def test_real_http_export_never_retries_partial_response_or_forwards_token(monkeypatch, redirect, rejected):
    monkeypatch.setenv("BKAI_AGENT_OTEL_EXPORTER_TYPE", "http")
    received = []

    async def handler(request):
        received.append((request.path, request.headers.get("x-bk-token"), await request.read()))
        if redirect:
            raise web.HTTPTemporaryRedirect(location="/must-not-follow")
        response = ExportTraceServiceResponse()
        response.partial_success.rejected_spans = rejected
        return web.Response(body=response.SerializeToString())

    mirrored, span = Mock(), _span()
    app = web.Application()
    app.router.add_post("/{path:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        primary = create_platform_exporter(_target(f"http://127.0.0.1:{runner.addresses[0][1]}"))
        exporter = MirroringSpanExporter(primary, mirrored)
        try:
            assert await asyncio.to_thread(exporter.export, [span]) == SpanExportResult.SUCCESS
        finally:
            exporter.shutdown()
    finally:
        await runner.cleanup()
    ((path, token, payload),) = received
    assert path == "/v1/traces" and token == "synthetic-token"
    exported = ExportTraceServiceRequest.FromString(payload).resource_spans[0].scope_spans[0].spans[0]
    assert exported.span_id == span.context.span_id.to_bytes(8, "big")
    mirrored.assert_called_once_with([span], "fallback" if redirect or rejected else "direct_transport_ok")


def test_remote_error_details_never_reach_adapter_log(caplog):
    primary = Mock()
    wire_logger = logging.getLogger("opentelemetry.exporter.otlp.proto.grpc.exporter")

    def reject(_):
        wire_logger.error("remote response might echo credentials")
        return SpanExportResult.FAILURE

    primary.export.side_effect = reject
    mirror = Mock()
    exporter = MirroringSpanExporter(primary, mirror)
    for _ in range(2):
        spans = [_span()]
        assert exporter.export(spans) == SpanExportResult.SUCCESS
        mirror.assert_called_with(spans, "fallback")
    assert mirror.call_count == 2
    primary.export.assert_called_once()
    assert "might echo credentials" not in caplog.text
    assert "falling back to Channel span relay" in caplog.text
    wire_logger.error("unrelated other-exporter diagnostic")
    assert "unrelated other-exporter diagnostic" in caplog.text


def test_platform_and_extra_targets_apply_the_same_destination_check(monkeypatch):
    blocked = Mock(return_value=True)
    monkeypatch.setattr("aidev_agent_adapter.telemetry.platform_otlp._is_blocked_local_host", blocked)
    endpoint = "https://collector.example:443"
    assert _target(endpoint) is None
    assert parse_extra_trace_targets(json.dumps([{"endpoint": endpoint, "token": "synthetic-token"}])) == ()
    assert blocked.call_count == 2
    blocked.assert_called_with("collector.example", allow_loopback=True)


def test_parse_extra_trace_targets_validates_deduplicates_and_caps():
    raw = json.dumps(
        [
            {"endpoint": "http://saas-apm.example:4317", "token": "tok-1", "protocol": "grpc"},
            {"endpoint": "http://saas-apm.example:4317/", "token": "tok-1", "protocol": "grpc"},
            {"endpoint": "grpc://saas-apm2.example:4317", "token": "tok-2", "protocol": "grpc"},
            {
                "endpoint": "https://saas-http.example:4318",
                "token": "tok-3",
                "protocol": "http",
                "capture_content": True,
            },
            {"endpoint": "https://user:secret@bad.example", "token": "tok-bad", "protocol": "http"},
            {"endpoint": "grpcs://saas-apm4.example:443", "token": "tok-4", "protocol": "grpc"},
            {"endpoint": "https://saas-apm5.example:443", "token": "tok-5", "protocol": "grpc"},
            {"endpoint": "https://saas-apm6.example:443", "token": "tok-6", "protocol": "grpc"},
            {"endpoint": "https://saas-apm7.example:443", "token": "tok-7", "protocol": "grpc"},
            {"endpoint": "https://saas-apm8.example:443", "token": "tok-8", "protocol": "grpc"},
            {"endpoint": "https://saas-apm9.example:443", "token": "tok-9", "protocol": "grpc"},
        ]
    )
    targets = parse_extra_trace_targets(raw)
    assert targets == (
        PlatformTraceTarget("http://saas-apm.example:4317", "tok-1", "grpc"),
        PlatformTraceTarget("grpc://saas-apm2.example:4317", "tok-2", "grpc"),
        PlatformTraceTarget("https://saas-http.example:4318", "tok-3", "http", capture_content=True),
        PlatformTraceTarget("grpcs://saas-apm4.example:443", "tok-4", "grpc"),
        PlatformTraceTarget("https://saas-apm5.example:443", "tok-5", "grpc"),
        PlatformTraceTarget("https://saas-apm6.example:443", "tok-6", "grpc"),
        PlatformTraceTarget("https://saas-apm7.example:443", "tok-7", "grpc"),
        PlatformTraceTarget("https://saas-apm8.example:443", "tok-8", "grpc"),
    )
    assert parse_extra_trace_targets(None) == ()
    assert parse_extra_trace_targets("not-json") == ()


async def test_extra_otel_export_forwards_all_four_core_spans_alongside_channel_and_platform(monkeypatch):
    provider = TracerProvider()
    relay = otel.RelaySpanProcessor()
    provider.add_span_processor(relay)
    monkeypatch.setattr(otel, "_relay", relay)

    platform_spans = []
    caller_spans = []

    platform_exporter = Mock()
    platform_exporter.export.side_effect = lambda spans: (platform_spans.extend(spans), SpanExportResult.SUCCESS)[1]
    caller_exporter = Mock()
    caller_exporter.export.side_effect = lambda spans: (caller_spans.extend(spans), SpanExportResult.SUCCESS)[1]

    platform_target = _target("https://platform-otel.invalid:443", "platform-token")
    caller_target = PlatformTraceTarget("https://saas-otel.invalid:443", "saas-token", "grpc", capture_content=True)

    def fake_create_exporter(target, *, public_apm):
        if target == platform_target:
            return platform_exporter
        if target == caller_target:
            return caller_exporter
        raise AssertionError(f"unexpected target: {target}")

    monkeypatch.setattr(otel, "create_platform_exporter", fake_create_exporter)
    tracer = provider.get_tracer(__name__)

    async with otel.extra_otel_export((caller_target,)), otel.platform_engine_export(platform_target):
        with tracer.start_as_current_span("adapter.prepare") as prep:
            prep.set_attribute("aidev.agent.code", "demo-agent")
            prep.set_attribute("private.secret", "must-not-leak")
        with (
            tracer.start_as_current_span(
                "agent.execution",
                kind=otel.SpanKind.SERVER,
                attributes={
                    "aidev.engine.code": "hermes",
                    "agent.info.code": "demo-agent",
                    "agent.session.input": "hi",
                },
            ),
            tracer.start_as_current_span(
                "invoke_agent demo-agent",
                attributes={"aidev.engine.code": "hermes", "gen_ai.operation.name": "invoke_agent"},
            ),
        ):
            with tracer.start_as_current_span(
                "chat_model.generate",
                kind=otel.SpanKind.CLIENT,
                attributes={"aidev.engine.code": "hermes", "gen_ai.operation.name": "chat"},
            ):
                pass
            with tracer.start_as_current_span(
                "tool.execution",
                attributes={"aidev.engine.code": "hermes", "gen_ai.operation.name": "execute_tool"},
            ):
                pass

    expected_core = {"agent.execution", "invoke_agent demo-agent", "chat_model.generate", "tool.execution"}
    relayed_names = {item["name"] for item in relay.drain(20)}
    assert {"adapter.prepare", *expected_core} <= relayed_names
    assert {s.name for s in platform_spans} == expected_core
    assert {s.name for s in caller_spans} == {"adapter.prepare", *expected_core}
    # Platform target (capture_content=False) drops input; caller target (capture_content=True) keeps input.
    plat_exec = next(s for s in platform_spans if s.name == "agent.execution")
    caller_exec = next(s for s in caller_spans if s.name == "agent.execution")
    assert plat_exec.kind == otel.SpanKind.SERVER
    assert "agent.session.input" not in plat_exec.attributes
    assert caller_exec.attributes["agent.session.input"] == "hi"
    prep_exported = next(s for s in caller_spans if s.name == "adapter.prepare")
    assert prep_exported.resource.attributes["service.name"] == "aidev-agent-adapter"
    assert prep_exported.attributes == {"aidev.agent.code": "demo-agent"}


async def test_extra_otel_export_deduplicates_engine_spans_when_target_matches_platform(monkeypatch):
    provider = TracerProvider()
    relay = otel.RelaySpanProcessor()
    provider.add_span_processor(relay)
    monkeypatch.setattr(otel, "_relay", relay)

    platform_spans = []
    caller_spans = []
    platform_exporter = Mock()
    platform_exporter.export.side_effect = lambda spans: (platform_spans.extend(spans), SpanExportResult.SUCCESS)[1]
    caller_exporter = Mock()
    caller_exporter.export.side_effect = lambda spans: (caller_spans.extend(spans), SpanExportResult.SUCCESS)[1]

    exporters = iter([caller_exporter, platform_exporter])
    monkeypatch.setattr(otel, "create_platform_exporter", lambda _target, *, public_apm: next(exporters))

    shared_platform = _target("https://shared-otel.invalid:443", "shared-token")
    shared_caller = PlatformTraceTarget("https://shared-otel.invalid:443/", "shared-token", "grpc")
    tracer = provider.get_tracer(__name__)

    async with otel.extra_otel_export((shared_caller,)), otel.platform_engine_export(shared_platform):
        with tracer.start_as_current_span("adapter.prepare"):
            pass
        with (
            tracer.start_as_current_span(
                "agent.execution", kind=otel.SpanKind.SERVER, attributes={"aidev.engine.code": "opencode"}
            ),
            tracer.start_as_current_span(
                "chat_model.generate",
                kind=otel.SpanKind.CLIENT,
                attributes={"aidev.engine.code": "opencode", "gen_ai.operation.name": "chat"},
            ),
        ):
            pass

    assert {s.name for s in platform_spans} == {"agent.execution", "chat_model.generate"}
    assert [s.name for s in caller_spans] == ["adapter.prepare"]


def test_resilient_span_exporter_suppresses_wire_logs_and_backs_off(caplog):
    primary = Mock()
    wire_logger = logging.getLogger("opentelemetry.exporter.otlp.proto.grpc.exporter")

    def reject(_):
        wire_logger.error("remote response might echo caller token")
        return SpanExportResult.FAILURE

    primary.export.side_effect = reject
    completed = []
    exporter = ResilientSpanExporter(primary, on_complete=completed.append)
    for _ in range(2):
        spans = [_span()]
        assert exporter.export(spans) == SpanExportResult.SUCCESS
    assert len(completed) == 2
    primary.export.assert_called_once()
    assert "might echo caller token" not in caplog.text
    assert "Extra OTLP transport unavailable; backing off" in caplog.text


def test_extra_processor_direct_and_relay_share_capacity():
    exporter = Mock()
    exporter.export.return_value = SpanExportResult.SUCCESS
    processor = otel._ExtraOtelProcessor(exporter, target_key=("test", "test", "test"), capacity=1)
    provider = TracerProvider()
    provider.add_span_processor(processor)
    try:
        with provider.get_tracer("test").start_as_current_span("agent.run"):
            pass
        assert provider.force_flush()
        span = exporter.export.call_args.args[0][0]
        assert processor.try_submit(span)
        assert provider.force_flush()
        assert exporter.export.call_count == 2
        assert processor._pending.acquire(blocking=False)
        assert not processor._pending.acquire(blocking=False)
        processor._pending.release()
    finally:
        provider.shutdown()


@pytest.fixture
def serving_collector():
    collector = _Collector(0)
    with ThreadPoolExecutor(max_workers=2) as executor:
        server = grpc.server(executor)
        add_TraceServiceServicer_to_server(collector, server)
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        endpoint = f"http://127.0.0.1:{port}"
        try:
            yield endpoint, collector
        finally:
            server.stop(0).wait()


def _assert_engine_fields(span, *, public):
    fields = {a.key: a.value.string_value for a in span.attributes if a.key.startswith("aidev.engine")}
    if public:
        assert fields == {"aidev.engine_code": "pi", "aidev.engine_version": "1.2"}
    else:
        assert fields == {"aidev.engine.code": "pi", "aidev.engine.version": "1.2"}


async def test_relay_public_engine_fields_are_isolated_from_channel_and_caller(monkeypatch, serving_collector):
    endpoint, collector = serving_collector
    provider = TracerProvider()
    relay = otel.RelaySpanProcessor()
    provider.add_span_processor(relay)
    monkeypatch.setattr(otel, "_relay", relay)
    tracer = provider.get_tracer(__name__)
    targets = [PlatformTraceTarget(endpoint, token, "grpc") for token in ("primary", "secondary", "caller")]
    attrs = {"aidev.engine.code": "pi", "aidev.engine.version": "1.2"}
    try:
        async with otel.extra_otel_export(targets[2:]), otel.platform_engine_export(targets[:2]):
            with tracer.start_as_current_span("relay") as parent:
                tracer.start_span("turn.queue", attributes=attrs).end()
                tracer.start_span("agent.execution", attributes=attrs).end()
    finally:
        provider.shutdown()
    records = relay.drain(10)
    assert sorted(r["name"] for r in records) == ["agent.execution", "turn.queue"]
    ids = {r["name"]: bytes.fromhex(r["span_id"]) for r in records}
    for record in records:
        assert attrs.items() <= record["attributes"].items()
        assert "aidev.engine_code" not in record["attributes"]
        assert "aidev.engine_version" not in record["attributes"]
    deliveries = []
    for metadata, request in collector.received:
        token = metadata["x-bk-token"]
        for resource in request.resource_spans:
            for scope in resource.scope_spans:
                for span in scope.spans:
                    deliveries.append((token, span.name))
                    _assert_engine_fields(span, public=token != "caller")
                    assert span.span_id == ids[span.name]
                    assert span.parent_span_id == parent.context.span_id.to_bytes(8, "big")
    assert sorted(deliveries) == sorted((target.token, name) for target in targets for name in ids)


@pytest.mark.parametrize("with_caller", [False, True])
async def test_serving_exports_all_four_core_spans_to_configured_targets(monkeypatch, serving_collector, with_caller):
    endpoint, collector = serving_collector
    provider = TracerProvider()
    relay = otel.RelaySpanProcessor()
    provider.add_span_processor(relay)
    monkeypatch.setattr(otel, "_relay", relay)
    raw = json.dumps([{"endpoint": endpoint, "token": "caller", "capture_content": True}]) if with_caller else None
    tracer = provider.get_tracer(__name__)
    try:
        async with (
            otel.extra_otel_export(parse_extra_trace_targets(raw)),
            otel.platform_engine_export(PlatformTraceTarget(endpoint, "platform", "grpc")),
        ):
            with (
                tracer.start_as_current_span(
                    "agent.execution",
                    kind=otel.SpanKind.SERVER,
                    attributes={"aidev.engine.code": "hermes"},
                ),
                tracer.start_as_current_span(
                    "invoke_agent ai-demo",
                    attributes={"aidev.engine.code": "hermes", "gen_ai.operation.name": "invoke_agent"},
                ),
                tracer.start_as_current_span(
                    "chat_model.generate",
                    kind=otel.SpanKind.CLIENT,
                    attributes={"aidev.engine.code": "hermes", "gen_ai.operation.name": "chat"},
                ) as span,
            ):
                trace_id = span.context.trace_id.to_bytes(16, "big")
                span_id = span.context.span_id.to_bytes(8, "big")
    finally:
        provider.shutdown()
    deliveries = sorted(
        (metadata["x-bk-token"], exported.name, exported.trace_id, exported.span_id)
        for metadata, request in collector.received
        for resource in request.resource_spans
        for scope in resource.scope_spans
        for exported in scope.spans
    )
    expected_tokens = ["caller", "platform"] if with_caller else ["platform"]
    for token in expected_tokens:
        names = {name for tok, name, _, _ in deliveries if tok == token}
        assert names == {"agent.execution", "invoke_agent ai-demo", "chat_model.generate"}
    chat_deliveries = [(tok, tid, sid) for tok, name, tid, sid in deliveries if name == "chat_model.generate"]
    assert chat_deliveries == [(target, trace_id, span_id) for target in expected_tokens]


async def test_direct_process_merges_agent_info_and_caller_per_generation(monkeypatch, serving_collector):
    endpoint, collector = serving_collector
    received = []

    async def collect(request):
        received.append((request.headers["x-bk-token"], ExportTraceServiceRequest.FromString(await request.read())))
        return web.Response(body=ExportTraceServiceResponse().SerializeToString())

    app = web.Application()
    app.router.add_post("/v1/traces", collect)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    base = f"http://127.0.0.1:{runner.addresses[0][1]}"
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", base)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "x-bk-token=process")
    for name in ("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "BKAI_AGENT_OTEL_EXPORTER_TYPE", "AIDEV_OTEL_CAPTURE_CONTENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(otel, "_relay", None)
    monkeypatch.setattr(otel.trace, "set_tracer_provider", Mock())
    monkeypatch.setattr(otel.metrics, "set_meter_provider", Mock())
    reader = Mock()
    monkeypatch.setattr(otel, "PeriodicExportingMetricReader", reader)
    monkeypatch.setattr(otel, "MeterProvider", Mock())
    config = {
        "otel_url": endpoint,
        "otel_token": "agent",
        "metric_export_interval_millis": 12345,
        "metrics": {"agent_access_token": "metrics-only"},
        "timestamp": 1700000000,
    }
    raw = base64.b64encode(json.dumps(config).encode()).decode()
    target = parse_platform_trace_target(raw)
    assert target.protocol == "grpc"
    provider, _ = otel.configure_adapter_otel("demo")
    tracer = provider.get_tracer(__name__)
    caller = PlatformTraceTarget(endpoint, "caller", "grpc", capture_content=True)
    duplicate = PlatformTraceTarget(endpoint + "/", "agent", "grpc", capture_content=True)
    secondary = PlatformTraceTarget(base, "secondary", "http")
    aliases = [PlatformTraceTarget(base + suffix, "process", "http") for suffix in ("", "/", "/v1/traces")]
    try:
        async with (
            otel.extra_otel_export((caller, duplicate), provider=provider, app_code="demo"),
            otel.platform_engine_export((target, target, secondary, *aliases)),
        ):
            assert otel.any_target_captures_content()
            with tracer.start_as_current_span(
                "agent.execution",
                attributes={
                    "aidev.engine.code": "pi",
                    "aidev.engine.version": "1.2",
                    "agent.session.input": "synthetic-text",
                },
            ) as span:
                span.set_status(otel.Status(otel.StatusCode.ERROR, "synthetic-error"))
        assert not otel.any_target_captures_content()
        async with otel.platform_engine_export(parse_platform_trace_target("invalid")):
            tracer.start_span("adapter.prepare").end()
        assert await asyncio.to_thread(provider.force_flush)
        reader.assert_called_once()
        assert reader.call_args.kwargs["export_interval_millis"] == 5000
    finally:
        await asyncio.to_thread(provider.shutdown)
        await runner.cleanup()

    deliveries = [
        (token, item)
        for token, request in received + [(m["x-bk-token"], r) for m, r in collector.received]
        for resource in request.resource_spans
        for scope in resource.scope_spans
        for item in scope.spans
    ]
    assert sorted((token, item.name) for token, item in deliveries) == [
        ("agent", "agent.execution"),
        ("caller", "agent.execution"),
        ("process", "adapter.prepare"),
        ("process", "agent.execution"),
        ("secondary", "agent.execution"),
    ]
    for token, item in deliveries:
        assert b"metrics-only" not in item.SerializeToString()
        if item.name == "agent.execution":
            _assert_engine_fields(item, public=token in {"agent", "secondary"})
            assert item.trace_id == span.context.trace_id.to_bytes(16, "big")
            assert item.span_id == span.context.span_id.to_bytes(8, "big")
            assert (b"synthetic-text" in item.SerializeToString()) == (token == "caller")
            assert item.status.message == ("synthetic-error" if token == "caller" else "error")


async def test_direct_agent_only_filters_stage_and_detaches_on_reload(monkeypatch, serving_collector):
    endpoint, collector = serving_collector
    monkeypatch.setattr(otel, "_relay", None)
    monkeypatch.setattr(otel, "_direct", None)
    monkeypatch.delenv("BKAI_AGENT_OTEL_EXPORTER_TYPE", raising=False)
    provider = TracerProvider()
    original = Mock()
    original.export.return_value = SpanExportResult.SUCCESS
    otel._direct = otel._DirectTraceProcessor(original, "demo", provider)
    provider.add_span_processor(otel._direct)
    tracer = provider.get_tracer(__name__)
    try:
        for token in ("first", "second"):
            async with otel.platform_engine_export(_target(endpoint, token)):
                with tracer.start_as_current_span(
                    "adapter.prepare", attributes={"agent.session.input": "private-text"}
                ) as span:
                    span.add_event("private-text")
                    span.set_status(otel.Status(otel.StatusCode.ERROR, "private-text"))
        tracer.start_span("adapter.prepare").end()
    finally:
        await asyncio.to_thread(provider.shutdown)
    assert [metadata["x-bk-token"] for metadata, _ in collector.received] == ["first", "second"]
    assert all(b"private-text" not in request.SerializeToString() for _, request in collector.received)
    assert sum(len(call.args[0]) for call in original.export.call_args_list) == 3
    assert otel._direct is None


@pytest.fixture
def direct_exports(monkeypatch):
    monkeypatch.delenv("AIDEV_OTEL_CAPTURE_CONTENT", raising=False)
    monkeypatch.setattr(otel, "_relay", None)
    provider = TracerProvider()
    process = InMemorySpanExporter()
    direct = otel._DirectTraceProcessor(process, "demo", provider)
    provider.add_span_processor(direct)
    monkeypatch.setattr(otel, "_direct", direct)
    try:
        yield provider, process
    finally:
        provider.shutdown()


@pytest.mark.parametrize("capture", [False, True])
async def test_direct_failed_turn_status_is_per_target(monkeypatch, direct_exports, capture):
    provider, process = direct_exports
    if capture:
        monkeypatch.setenv("AIDEV_OTEL_CAPTURE_CONTENT", "true")
    caller = InMemorySpanExporter()
    monkeypatch.setattr(otel, "create_platform_exporter", lambda _, *, public_apm: caller)
    target = PlatformTraceTarget("https://caller.invalid", "caller", "grpc", capture_content=True)
    async with otel.extra_otel_export((target,), provider=provider):
        with open_turn_spans(
            tracer=provider.get_tracer(__name__),
            engine_code="pi",
            run_id="run",
            thread_id="thread",
            user_input="synthetic-echo",
            settings=SimpleNamespace(agent_code="demo"),
            snapshot=None,
        ) as turn:
            turn.mark_failed(error_type="ModelError", error_message="synthetic-echo")
    assert provider.force_flush()
    for exporter, allowed in ((process, capture), (caller, True)):
        spans = exporter.get_finished_spans()
        assert {s.name for s in spans} == {"agent.execution", "invoke_agent demo"}
        for span in spans:
            assert span.status.status_code is otel.StatusCode.ERROR
            assert span.status.description == ("synthetic-echo" if allowed else "ModelError")
            if not allowed:
                assert "synthetic-echo" not in str(span.attributes)


async def test_direct_platform_keeps_parent_and_omits_queue_error(monkeypatch, direct_exports):
    provider, process = direct_exports
    tracer = provider.get_tracer(__name__)
    platform, caller = InMemorySpanExporter(), InMemorySpanExporter()
    agent = PlatformTraceTarget("https://agent.invalid", "agent", "grpc")
    extra = PlatformTraceTarget("https://caller.invalid", "caller", "grpc")
    monkeypatch.setattr(
        otel, "create_platform_exporter", lambda target, *, public_apm: {agent: platform, extra: caller}[target]
    )
    frame = {"traceparent": f"00-{1:032x}-{2:016x}-01", "serving_trace": {"traceparent": f"00-{1:032x}-{3:016x}-01"}}
    async with otel.extra_otel_export((extra,), provider=provider), otel.platform_engine_export(agent):
        token = context.attach(_turn_context(frame, "run"))
        try:
            attrs = {"aidev.run.id": "run", "aidev.engine.code": "pi"}
            with tracer.start_as_current_span("turn.queue", attributes=attrs) as queue:
                queue.set_status(otel.Status(otel.StatusCode.ERROR, "queue-detail"))
            tracer.start_span("agent.execution", attributes=attrs).end()
        finally:
            context.detach(token)
    assert provider.force_flush()
    for exporter, parent in ((platform, 2), (process, 2), (caller, 3)):
        spans = exporter.get_finished_spans()
        assert [span.name for span in spans] == ["turn.queue", "agent.execution"]
        assert all(span.parent.span_id == parent for span in spans)
        assert spans[0].status.status_code is otel.StatusCode.ERROR
        assert spans[0].status.description == (None if exporter is platform else "queue-detail")


async def test_direct_failed_platform_reserves_identity_until_detached(monkeypatch, direct_exports):
    provider, process = direct_exports
    tracer = provider.get_tracer(__name__)
    caller = InMemorySpanExporter()
    agent = PlatformTraceTarget("https://agent.invalid", "shared", "grpc")
    duplicate = PlatformTraceTarget(agent.endpoint, agent.token, "grpc", capture_content=True)
    factory = Mock(side_effect=[caller, RuntimeError("init failed")])
    monkeypatch.setattr(otel, "create_platform_exporter", factory)
    async with otel.extra_otel_export((duplicate,), provider=provider):
        assert otel.any_target_captures_content()
        async with otel.platform_engine_export(agent):
            assert not otel.any_target_captures_content()
            tracer.start_span("agent.execution", attributes={"aidev.engine.code": "pi"}).end()
        assert otel.any_target_captures_content()
        tracer.start_span("turn.queue").end()
    assert factory.call_count == 2
    assert provider.force_flush()
    assert [s.name for s in caller.get_finished_spans()] == ["turn.queue"]
    assert [s.name for s in process.get_finished_spans()] == ["agent.execution", "turn.queue"]


def test_direct_invalid_error_type_does_not_echo_content(direct_exports):
    provider, process = direct_exports
    with provider.get_tracer(__name__).start_as_current_span(
        "agent.execution", attributes={"aidev.engine.code": "pi", "error.type": "invalid private text"}
    ) as span:
        span.set_status(otel.Status(otel.StatusCode.ERROR, "invalid private text"))
    assert provider.force_flush()
    (exported,) = process.get_finished_spans()
    assert exported.status.description == exported.attributes["error.type"] == "error"
