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
from urllib.parse import urlsplit

import requests
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter as GRPCSpanExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter as HTTPSpanExporter
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

logger = logging.getLogger(__name__)
_RETRY_SECONDS = 30
_EXPORT_TIMEOUT_SECONDS = 3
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


def parse_platform_trace_target(raw: object) -> PlatformTraceTarget | None:
    """The platform sends base64 JSON, not encrypted data. Ignore absent or invalid telemetry settings."""
    if not isinstance(raw, str) or not raw or len(raw) > 16384:
        return None
    try:
        info = json.loads(base64.b64decode(raw, validate=True))
        if not isinstance(info, dict):
            return None
        endpoint, token = info.get("otel_url"), info.get("otel_token")
        protocol = os.environ.get("BKAI_AGENT_OTEL_EXPORTER_TYPE", "grpc").lower()
        if (
            protocol not in {"grpc", "http"}
            or not isinstance(endpoint, str)
            or not endpoint
            or not isinstance(token, str)
            or not token
            or not token.isascii()
            or not token.isprintable()
            or token.strip() != token
            or any(not char.isascii() or not char.isprintable() or char.isspace() for char in endpoint)
        ):
            return None
        parsed = urlsplit(endpoint if "://" in endpoint else "//" + endpoint)
        if (
            not parsed.hostname
            or (parsed.port is not None and not 0 < parsed.port <= 65535)
            or "@" in parsed.netloc
            or "?" in endpoint
            or "#" in endpoint
            or parsed.scheme not in ({"http", "https"} if protocol == "http" else {"", "http", "https"})
            or (protocol == "grpc" and parsed.path not in ("", "/"))
        ):
            return None
    except (ValueError, UnicodeError, binascii.Error, RecursionError):
        return None
    return PlatformTraceTarget(endpoint, token, protocol)


class _NoRedirectSession(requests.Session):
    """OTLP auth is intended for the configured collector, not redirects or a default proxy."""

    def send(self, request, **kwargs):
        kwargs["allow_redirects"] = False
        # The exporter must not log a response body which could reflect the token.
        response = super().send(request, **kwargs)
        if not 200 <= response.status_code < 300:
            response.close()
            raise requests.HTTPError("platform OTLP collector rejected export")
        return response


def create_platform_exporter(target: PlatformTraceTarget) -> SpanExporter:
    headers = {"x-bk-token": target.token}
    if target.protocol == "grpc":
        return GRPCSpanExporter(
            endpoint=target.endpoint,
            insecure=urlsplit(target.endpoint).scheme == "http",
            headers=headers,
            timeout=_EXPORT_TIMEOUT_SECONDS,
            channel_options=(("grpc.enable_http_proxy", 0),),
        )
    endpoint = target.endpoint.rstrip("/")
    if not endpoint.endswith("/v1/traces"):
        endpoint += "/v1/traces"
    session = _NoRedirectSession()
    session.trust_env = False
    return HTTPSpanExporter(endpoint=endpoint, headers=headers, session=session, timeout=_EXPORT_TIMEOUT_SECONDS)


class FallbackSpanExporter(SpanExporter):
    """Try direct reporting; immediately relay new batches while a failed collector cools down."""

    def __init__(self, primary: SpanExporter, fallback: Callable[[Sequence[ReadableSpan]], None]):
        self.primary = primary
        self.fallback = fallback
        self.retry_at = 0.0
        self.reported_success = False
        for name in _WIRE_LOGGERS:
            logging.getLogger(name).addFilter(_filter_wire_logs)

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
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
                    logger.info("Engine spans sent via Agent Info OTLP")
                    self.reported_success = True
                return result
            self.retry_at = time.monotonic() + _RETRY_SECONDS
            self.reported_success = False
            logger.warning("Agent Info OTLP unavailable; falling back to Channel span relay")
        self.fallback(spans)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        self.primary.shutdown()
