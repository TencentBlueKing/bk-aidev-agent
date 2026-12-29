"""Trace-only BK AIDev Agent Info transport for external engines."""

import base64
import binascii
import json
import logging
import os
import time
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

import grpc
import requests
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2_grpc import TraceServiceStub
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from ..api.base import _is_blocked_local_host

logger = logging.getLogger(__name__)
_RETRY_SECONDS = 30
_EXPORT_TIMEOUT_SECONDS = 3
_MAX_RESPONSE_BYTES = 64 * 1024
_MAX_EXTRA_TARGETS = 8
_MAX_TARGET_FIELD_LENGTH = 512
_GRPC_SCHEMES = frozenset({"", "http", "https", "grpc", "grpcs"})
_HTTP_SCHEMES = frozenset({"http", "https"})
_SUPPRESS_WIRE_LOGS = ContextVar("platform_otlp_suppress_wire_logs", default=False)
_WIRE_LOGGERS = (
    "opentelemetry.exporter.otlp.proto.grpc.exporter",
    "opentelemetry.exporter.otlp.proto.grpc.trace_exporter",
    "opentelemetry.exporter.otlp.proto.http.trace_exporter",
)


def _filter_wire_logs(_record: logging.LogRecord) -> bool:
    # Only suppress diagnostics for this Agent Info request on its worker, not other exporters.
    return not _SUPPRESS_WIRE_LOGS.get()


@dataclass(frozen=True)
class PlatformTraceTarget:
    endpoint: str = field(repr=False)
    token: str = field(repr=False)
    protocol: str
    capture_content: bool = False


def target_identity(target: PlatformTraceTarget) -> tuple[str, str, str]:
    endpoint = target.endpoint.rstrip("/")
    if target.protocol == "http" and not endpoint.endswith("/v1/traces"):
        endpoint += "/v1/traces"
    return (endpoint, target.protocol, target.token)


def _validate_trace_target(
    endpoint: object,
    token: object,
    protocol: object,
    *,
    capture_content: object = False,
) -> PlatformTraceTarget | None:
    if not isinstance(endpoint, str) or not isinstance(token, str) or not isinstance(protocol, str):
        return None
    endpoint = endpoint.strip()
    protocol_norm = protocol.strip().lower()
    if (
        protocol_norm not in {"grpc", "http"}
        or not endpoint
        or not token
        or len(endpoint) > _MAX_TARGET_FIELD_LENGTH
        or len(token) > _MAX_TARGET_FIELD_LENGTH
        or not token.isascii()
        or not token.isprintable()
        or token.strip() != token
        or any(not char.isascii() or not char.isprintable() or char.isspace() for char in endpoint)
    ):
        return None
    try:
        parsed = urlsplit(endpoint if "://" in endpoint else "//" + endpoint)
        port = parsed.port
    except ValueError:
        return None
    if (
        not parsed.hostname
        or (port is not None and not 0 < port <= 65535)
        or "@" in parsed.netloc
        or "?" in endpoint
        or "#" in endpoint
        or parsed.scheme not in (_HTTP_SCHEMES if protocol_norm == "http" else _GRPC_SCHEMES)
        or (protocol_norm == "grpc" and parsed.path not in ("", "/"))
        or _is_blocked_local_host(parsed.hostname, allow_loopback=True)
    ):
        return None
    return PlatformTraceTarget(
        endpoint,
        token,
        protocol_norm,
        capture_content=capture_content is True,
    )


def parse_platform_trace_targets(raw: object) -> tuple[PlatformTraceTarget, ...]:
    """Parse base64 JSON `otel_info` (single target or list/targets array). Ignore absent or invalid entries."""
    if not isinstance(raw, str) or not raw or len(raw) > 16384:
        return ()
    try:
        info = json.loads(base64.b64decode(raw, validate=True))
    except (ValueError, UnicodeError, binascii.Error, RecursionError):
        return ()
    default_protocol = os.environ.get("BKAI_AGENT_OTEL_EXPORTER_TYPE", "grpc")
    candidates: list[dict[str, object]] = []
    if isinstance(info, list):
        candidates = [item for item in info if isinstance(item, dict)]
    elif isinstance(info, dict):
        if info.get("otel_url") or info.get("endpoint") or info.get("url"):
            candidates.append(info)
        nested = info.get("targets")
        if isinstance(nested, list):
            candidates.extend(item for item in nested if isinstance(item, dict))
    else:
        return ()

    targets: list[PlatformTraceTarget] = []
    seen: set[tuple[str, str, str]] = set()
    for item in candidates:
        target = _validate_trace_target(
            item.get("otel_url") or item.get("endpoint") or item.get("url"),
            item.get("otel_token") or item.get("token"),
            item.get("protocol") or item.get("exporter_type") or default_protocol,
            capture_content=item.get("capture_content") is True,
        )
        if target is None:
            continue
        identity = target_identity(target)
        if identity in seen:
            continue
        seen.add(identity)
        targets.append(target)
        if len(targets) >= _MAX_EXTRA_TARGETS:
            break
    return tuple(targets)


def parse_platform_trace_target(raw: object) -> PlatformTraceTarget | None:
    """Return the primary platform trace target from base64 JSON `otel_info`, if valid."""
    targets = parse_platform_trace_targets(raw)
    return targets[0] if targets else None


def parse_extra_trace_targets(raw: object) -> tuple[PlatformTraceTarget, ...]:
    """Parse JSON list of extra OTLP targets forwarded by Channel Gateway; ignore absent or invalid items."""
    if not isinstance(raw, str) or not raw or len(raw) > 16384:
        return ()
    try:
        items = json.loads(raw)
    except (ValueError, RecursionError):
        return ()
    if not isinstance(items, list):
        return ()
    targets: list[PlatformTraceTarget] = []
    seen: set[tuple[str, str, str]] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        target = _validate_trace_target(
            item.get("endpoint") or item.get("url"),
            item.get("token"),
            item.get("protocol") or item.get("exporter_type") or "grpc",
            capture_content=item.get("capture_content") is True,
        )
        if target is None:
            continue
        identity = target_identity(target)
        if identity in seen:
            continue
        seen.add(identity)
        targets.append(target)
        if len(targets) >= _MAX_EXTRA_TARGETS:
            break
    return tuple(targets)


def _response_result(response: ExportTraceServiceResponse) -> SpanExportResult:
    # A conforming collector can return HTTP 200 / gRPC OK and reject spans.
    # OTLP explicitly forbids resending partial-success requests.
    return SpanExportResult.FAILURE if response.partial_success.rejected_spans else SpanExportResult.SUCCESS


_PUBLIC_ENGINE_KEYS = {
    "aidev.engine.code": "aidev.engine_code",
    "aidev.engine.version": "aidev.engine_version",
}


def _encode_traces(spans: Sequence[ReadableSpan], *, public_apm: bool) -> ExportTraceServiceRequest:
    request = encode_spans(spans)
    if public_apm:
        # 公共表的 aidev.engine 是标量。只改本次请求，Channel 镜像仍使用原 Span。
        for resource in request.resource_spans:
            for scope in resource.scope_spans:
                for span in scope.spans:
                    for attr in span.attributes:
                        if attr.key in _PUBLIC_ENGINE_KEYS:
                            attr.key = _PUBLIC_ENGINE_KEYS[attr.key]
    return request


class _PlatformGrpcExporter(SpanExporter):
    def __init__(self, target: PlatformTraceTarget, *, public_apm: bool):
        self.public_apm = public_apm
        parsed = urlsplit(target.endpoint if "://" in target.endpoint else "//" + target.endpoint)
        tls = parsed.scheme not in {"http", "grpc"}
        address = parsed.netloc if parsed.port else f"{parsed.netloc}:{443 if tls else 80}"
        options = (("grpc.enable_http_proxy", 0), ("grpc.enable_retries", 0))
        self.channel = (
            grpc.secure_channel(address, grpc.ssl_channel_credentials(), options=options)
            if tls
            else grpc.insecure_channel(address, options=options)
        )
        self.client = TraceServiceStub(self.channel)
        self.metadata = (("x-bk-token", target.token),)

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            response = self.client.Export(
                _encode_traces(spans, public_apm=self.public_apm),
                timeout=_EXPORT_TIMEOUT_SECONDS,
                metadata=self.metadata,
            )
        except grpc.RpcError:
            return SpanExportResult.FAILURE
        return _response_result(response)

    def shutdown(self) -> None:
        self.channel.close()


class _PlatformHttpExporter(SpanExporter):
    def __init__(self, target: PlatformTraceTarget, *, public_apm: bool):
        self.public_apm = public_apm
        endpoint = target.endpoint.rstrip("/")
        self.endpoint = endpoint if endpoint.endswith("/v1/traces") else endpoint + "/v1/traces"
        self.session = requests.Session()
        self.session.trust_env = False
        self.headers = {"x-bk-token": target.token, "Content-Type": "application/x-protobuf"}

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        with self.session.post(
            self.endpoint,
            data=_encode_traces(spans, public_apm=self.public_apm).SerializeToString(),
            headers=self.headers,
            allow_redirects=False,
            stream=True,
            timeout=_EXPORT_TIMEOUT_SECONDS,
        ) as response:
            if not 200 <= response.status_code < 300:
                return SpanExportResult.FAILURE
            body = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                body.extend(chunk)
                if len(body) > _MAX_RESPONSE_BYTES:
                    return SpanExportResult.FAILURE
            return _response_result(ExportTraceServiceResponse.FromString(bytes(body)))

    def shutdown(self) -> None:
        self.session.close()


def create_platform_exporter(target: PlatformTraceTarget, *, public_apm: bool = True) -> SpanExporter:
    if target.protocol == "grpc":
        return _PlatformGrpcExporter(target, public_apm=public_apm)
    return _PlatformHttpExporter(target, public_apm=public_apm)


EngineExportStatus = Literal["direct_transport_ok", "fallback"]


class MirroringSpanExporter(SpanExporter):
    """Attempt Agent Info OTLP, always mirroring the exact same span IDs to Channel."""

    def __init__(self, primary: SpanExporter, mirror: Callable[[Sequence[ReadableSpan], EngineExportStatus], None]):
        self.primary = primary
        self.mirror = mirror
        self.retry_at = 0.0
        self.reported_success = False
        for name in _WIRE_LOGGERS:
            logging.getLogger(name).addFilter(_filter_wire_logs)

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        status: EngineExportStatus = "fallback"
        if time.monotonic() >= self.retry_at:
            log_context = _SUPPRESS_WIRE_LOGS.set(True)
            try:
                result = self.primary.export(spans)
            except Exception:
                result = SpanExportResult.FAILURE
            finally:
                _SUPPRESS_WIRE_LOGS.reset(log_context)
            if result == SpanExportResult.SUCCESS:
                if not self.reported_success:
                    logger.info("Agent Info OTLP transport reported success")
                    self.reported_success = True
                status = "direct_transport_ok"
            else:
                self.retry_at = time.monotonic() + _RETRY_SECONDS
                self.reported_success = False
                logger.warning("Agent Info OTLP unavailable; falling back to Channel span relay")
        # An OK collector response is not proof that these spans appear in the
        # Platform Trace dataset. Preserve the Channel copy even on success.
        self.mirror(spans, status)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        self.primary.shutdown()


class ResilientSpanExporter(SpanExporter):
    """Export spans to an extra caller OTLP target with backoff and wire-log suppression."""

    def __init__(
        self,
        primary: SpanExporter,
        *,
        on_complete: Callable[[Sequence[ReadableSpan]], None] | None = None,
    ):
        self.primary = primary
        self.on_complete = on_complete
        self.retry_at = 0.0
        self.reported_success = False
        for name in _WIRE_LOGGERS:
            logging.getLogger(name).addFilter(_filter_wire_logs)

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            if time.monotonic() >= self.retry_at:
                log_context = _SUPPRESS_WIRE_LOGS.set(True)
                try:
                    result = self.primary.export(spans)
                except Exception:
                    result = SpanExportResult.FAILURE
                finally:
                    _SUPPRESS_WIRE_LOGS.reset(log_context)
                if result == SpanExportResult.SUCCESS:
                    if not self.reported_success:
                        logger.info("Extra OTLP transport reported success")
                        self.reported_success = True
                else:
                    self.retry_at = time.monotonic() + _RETRY_SECONDS
                    self.reported_success = False
                    logger.warning("Extra OTLP transport unavailable; backing off")
            return SpanExportResult.SUCCESS
        finally:
            if self.on_complete is not None:
                self.on_complete(spans)

    def shutdown(self) -> None:
        self.primary.shutdown()
