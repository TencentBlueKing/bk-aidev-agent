"""Adapter 及各引擎的 OpenTelemetry Trace / Metrics 初始化。"""

import logging
import threading
from collections import deque
from pathlib import Path

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ALWAYS_ON, ParentBased
from opentelemetry.trace import format_span_id, format_trace_id

from ..enums import EngineType
from ..protocols.models import Settings

logger = logging.getLogger(__name__)
OTEL_PLUGIN_DIR = Path("/app/otel/node_modules/@openclaw/diagnostics-otel")
# 没有 OTLP 出口时，只把这些阶段 Span 交给 Channel 导出，名称与 Channel 白名单保持一致。
RELAY_SPAN_NAMES = frozenset(
    {
        "adapter.prepare",
        "adapter.config.sync",
        "agent.info",
        "openclaw.gateway.start",
        "openclaw.gateway.wait_ready",
        "runner.connect",
        "turn.queue",
        "agent.run",
    }
)
RELAY_ATTRIBUTE_KEYS = frozenset({"http.request.method", "http.response.status_code"})
RELAY_BUFFER_SIZE = 256
RELAY_STRING_LIMIT = 256
_relay: "RelaySpanProcessor | None" = None


def _relay_attribute(key: str, value) -> bool:
    return (key.startswith("aidev.") or key in RELAY_ATTRIBUTE_KEYS) and type(value) in (str, int, float, bool)


class RelaySpanProcessor(SpanProcessor):
    """缓存已结束的阶段 Span，保留原始 trace_id / span_id / parent_span_id，由 Channel 代为导出。"""

    def __init__(self, maxlen: int = RELAY_BUFFER_SIZE):
        self._spans: deque[dict] = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def on_end(self, span: ReadableSpan) -> None:
        context = span.get_span_context()
        if span.name not in RELAY_SPAN_NAMES or context is None or not context.trace_flags.sampled:
            return
        attributes = {
            key: value[:RELAY_STRING_LIMIT] if isinstance(value, str) else value
            for key, value in (span.attributes or {}).items()
            if _relay_attribute(key, value)
        }
        record = {
            "name": span.name,
            "kind": span.kind.name,
            "trace_id": format_trace_id(context.trace_id),
            "span_id": format_span_id(context.span_id),
            "parent_span_id": format_span_id(span.parent.span_id) if span.parent else "",
            "start_ns": span.start_time,
            "end_ns": span.end_time,
            "status": span.status.status_code.name,
            "status_message": (span.status.description or "")[:64],
            "attributes": attributes,
        }
        with self._lock:
            self._spans.append(record)

    def drain(self, limit: int) -> list[dict]:
        with self._lock:
            return [self._spans.popleft() for _ in range(min(limit, len(self._spans)))]

    def shutdown(self) -> None:
        # 进程退出前仍需把失败阶段的 Span 交给 Channel，关闭 TracerProvider 时不清空缓存。
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


def configure_relay_otel() -> tuple[TracerProvider]:
    """无 OTLP 出口时启用记录型 Span，阶段 Span 由启动进度回调和 Runner 连接转交 Channel。"""
    global _relay
    processor = RelaySpanProcessor()
    provider = TracerProvider(
        resource=Resource.create({"service.name": "aidev-agent-adapter"}), sampler=ParentBased(ALWAYS_ON)
    )
    provider.add_span_processor(processor)
    trace.set_tracer_provider(provider)
    _relay = processor
    return (provider,)


def relay_enabled() -> bool:
    return _relay is not None


def drain_relay_spans(limit: int) -> list[dict]:
    return _relay.drain(limit) if _relay is not None else []


def configure_adapter_otel() -> tuple[TracerProvider, MeterProvider]:
    """初始化 Adapter 进程自身的 OTel TracerProvider 与 MeterProvider。"""
    resource = Resource.create({"service.name": "aidev-agent-adapter"})
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    meter_provider = MeterProvider(
        resource=resource,
        metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter(), export_interval_millis=5000)],
    )
    metrics.set_meter_provider(meter_provider)
    return provider, meter_provider


def configure_otel(settings: Settings, endpoint: str) -> tuple[TracerProvider, MeterProvider]:
    provider, meter_provider = configure_adapter_otel()
    if getattr(settings, "engine", EngineType.OPENCLAW) != EngineType.OPENCLAW:
        return provider, meter_provider
    if not OTEL_PLUGIN_DIR.is_dir():
        logger.warning(
            "OpenClaw diagnostics-otel plugin directory not found (%s); skipping engine OTLP plugin",
            OTEL_PLUGIN_DIR,
        )
        return provider, meter_provider
    plugins = settings.native_config.setdefault("plugins", {})
    allowed = plugins.setdefault("allow", ["openai"])
    if "diagnostics-otel" not in allowed:
        allowed.append("diagnostics-otel")
    plugins.setdefault("entries", {})["diagnostics-otel"] = {"enabled": True}
    load_paths = plugins.setdefault("load", {}).setdefault("paths", [])
    plugin_str = str(OTEL_PLUGIN_DIR)
    if plugin_str not in load_paths:
        load_paths.append(plugin_str)
    settings.native_config["diagnostics"] = {
        "enabled": True,
        "otel": {
            "enabled": True,
            "traces": True,
            "metrics": True,
            "logs": False,
            "captureContent": False,
            "serviceName": "openclaw-gateway",
        },
    }
    settings.engine_env["OTEL_EXPORTER_OTLP_ENDPOINT"] = endpoint
    return provider, meter_provider
