"""接收同一沙箱 OpenClaw diagnostics 发出的 OTLP/HTTP Span，仅转交排障所需字段。"""

import secrets
from contextlib import asynccontextmanager

from aiohttp import web
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Span, Status

from . import otel
from ..packages import handoff_v1

ENGINE_SPANS = frozenset(
    {
        "openclaw.message.processed",
        "openclaw.harness.run",
        "openclaw.run",
        "openclaw.model.call",
        "openclaw.tool.execution",
        "openclaw.exec",
        "openclaw.gateway.rpc.handler",
        "openclaw.gateway.rpc.response",
        "openclaw.gateway.rpc.dispatch",
    }
)
ENGINE_FIELDS = frozenset({"gen_ai.request.model", "gen_ai.tool.name", "openclaw.outcome", "http.response.status_code"})


def engine_records(payload, *, suppress_tool_spans: bool = False):
    batch = ExportTraceServiceRequest.FromString(payload)
    for resource in batch.resource_spans:
        for scope in resource.scope_spans:
            for span in scope.spans:
                if suppress_tool_spans and span.name == "openclaw.tool.execution":
                    continue
                if (
                    span.name not in ENGINE_SPANS
                    or len(span.trace_id) != 16
                    or not any(span.trace_id)
                    or len(span.span_id) != 8
                    or not any(span.span_id)
                    or len(span.parent_span_id) not in (0, 8)
                    or not 0 < span.start_time_unix_nano <= span.end_time_unix_nano
                    or span.status.code
                    not in (Status.STATUS_CODE_UNSET, Status.STATUS_CODE_ERROR, Status.STATUS_CODE_OK)
                ):
                    continue
                attributes = {}
                for field in span.attributes:
                    if field.key not in ENGINE_FIELDS:
                        continue
                    kind = field.value.WhichOneof("value")
                    if kind == "string_value":
                        attributes[field.key] = field.value.string_value[:128]
                    elif kind == "int_value":
                        attributes[field.key] = field.value.int_value
                yield {
                    "name": span.name,
                    "trace_id": span.trace_id.hex(),
                    "span_id": span.span_id.hex(),
                    "parent_span_id": span.parent_span_id.hex(),
                    "start_ns": span.start_time_unix_nano,
                    "end_ns": span.end_time_unix_nano,
                    "kind": "CLIENT" if span.kind == Span.SPAN_KIND_CLIENT else "INTERNAL",
                    "status": Status.StatusCode.Name(span.status.code).removeprefix("STATUS_CODE_"),
                    "attributes": attributes,
                }


@asynccontextmanager
async def engine_trace_receiver(settings, *, suppress_tool_spans: bool = False):
    state = handoff_v1.current()
    token = state.trace_token if state else secrets.token_urlsafe(32)

    async def receive(request):
        if not secrets.compare_digest(request.headers.get("Authorization", "").encode(), f"Bearer {token}".encode()):
            raise web.HTTPUnauthorized()
        try:
            for record in engine_records(await request.read(), suppress_tool_spans=suppress_tool_spans):
                otel.append_engine_record(record)
        except DecodeError:
            raise web.HTTPBadRequest() from None
        return web.Response(content_type="application/x-protobuf")

    app = web.Application(client_max_size=2**20)
    app.router.add_post("/v1/traces", receive)
    server = web.AppRunner(app, access_log=None)
    await server.setup()
    try:
        await handoff_v1.listen(server, "trace")
        endpoint = f"http://127.0.0.1:{server.addresses[0][1]}"
        otel.configure_engine_otel(
            settings, endpoint, metrics_enabled=False, headers={"Authorization": f"Bearer {token}"}
        )
        yield
    finally:
        await server.cleanup()
