"""Adapter 及各引擎的 OpenTelemetry Trace / Metrics 初始化。"""

import asyncio
import logging
import os
import re
import threading
from collections import deque
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from time import monotonic

from opentelemetry import context as otel_context
from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON, ParentBased
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import SpanContext, SpanKind, Status, StatusCode, TraceFlags, format_span_id, format_trace_id
from opentelemetry.util.re import parse_env_headers

from .genai_contract import (
    AGENT_EXECUTION_SPAN_NAME,
    CONTENT_ATTRIBUTE_KEYS,
    ENGINE_RESOURCES,
    EXPORT_STATUS_KEY,
    MODEL_PROXY_SCOPE_NAME,
    STANDARD_ENGINE_METADATA_KEYS,
    STANDARD_ENGINE_SPANS,
    ContentCapturePolicy,
    capture_content_enabled,
    is_standard_engine_span,
    resolve_engine_resource,
    safe_error_type,
    sanitize_span_attributes,
)
from .platform_otlp import (
    EngineExportStatus,
    MirroringSpanExporter,
    PlatformTraceTarget,
    ResilientSpanExporter,
    create_platform_exporter,
    target_identity,
)
from ..enums import EngineType
from ..protocols.models import Settings

logger = logging.getLogger(__name__)
OTEL_PLUGIN_DIR = Path("/app/runtime/node_modules/openclaw/dist/extensions/diagnostics-otel")
# 旧阶段保留原有属性协议，新阶段走独立的诊断规则。
RELAY_SPAN_NAMES = frozenset(
    {
        "adapter.prepare",
        "adapter.model.request",
        "adapter.model.fallback",
        "adapter.config.sync",
        "adapter.mcp.discover",
        "adapter.session.load",
        *(
            f"{engine}.acp.{phase}"
            for engine in ("openclaw", "opencode")
            for phase in ("connect", "new_session", "prewarm.wait", "prompt.prepare", "prompt_to_first_model_request")
        ),
        *(
            f"pi.rpc.{phase}"
            for phase in (
                "process.start",
                "process.handshake",
                "new_session",
                "switch_session",
                "prompt.prepare",
                "prompt_to_first_model_request",
            )
        ),
        "hermes.home.prepare",
        "hermes.prompt.refresh",
        "hermes.gateway.ready",
        "hermes.acp.initialize",
        "hermes.acp.new_session",
        "hermes.acp.prewarm.wait",
        "hermes.acp.prompt.prepare",
        "hermes.acp.prompt_to_first_api_request",
        "hermes.model.rebind",
        "agent.info",
        "adapter.skill.visibility",
        "adapter.skill.download",
        "openclaw.lock_recover",
        "openclaw.gateway.reload",
        "openclaw.gateway.start",
        "openclaw.gateway.wait_ready",
        "engine.start",
        "engine.wait_ready",
        "runner.connect",
        "turn.queue",
    }
)
RELAY_ATTRIBUTE_KEYS = frozenset(
    {
        *(
            f"aidev.{engine}.prewarm.{key}"
            for engine in ("openclaw", "opencode")
            for key in ("enabled", "trace_id", "span_id")
        ),
        "aidev.hermes.prewarm.trace_id",
        "aidev.hermes.prewarm.span_id",
        "aidev.hermes.prewarm.enabled",
        "aidev.agent.code",
        "gen_ai.request.model",
        "aidev.api.error_code",
        "aidev.config.generation",
        "aidev.config.mode",
        "aidev.config.prompt_matched",
        "aidev.engine",
        "aidev.engine.code",
        "aidev.engine.version",
        "aidev.reason",
        "aidev.reload.result",
        "aidev.reload.skip_reason",
        "aidev.reload.failed_stage",
        "aidev.reload.timeout_seconds",
        *(
            f"aidev.reload.{stage}.{field}"
            for stage in ("connect", "config_get", "wait_applied", "skills_status", "disconnect", "process_check")
            for field in ("duration_ms", "result")
        ),
        "aidev.run.id",
        "aidev.run.outcome",
        "aidev.sandbox.agent_volume.read_only",
        "aidev.sandbox.id",
        "aidev.skill.code",
        "aidev.skill.version",
        "aidev.skill.source",
        "aidev.skill.checks",
        "aidev.skill.visible",
        "aidev.session.code",
        "aidev.username",
        "bk.apigw.request_id",
        "http.request.method",
        "http.response.status_code",
        "url.path",
    }
)
FRAMEWORK_SPANS = STANDARD_ENGINE_SPANS
FRAMEWORK_ATTRIBUTES = STANDARD_ENGINE_METADATA_KEYS
_FRAMEWORK_SCOPE = InstrumentationScope("aidev_agent_adapter.engine")
_ADAPTER_SCOPE = InstrumentationScope("aidev_agent_adapter")
_ADAPTER_RESOURCE = Resource.create({"service.name": "aidev-agent-adapter"})
_ENGINE_RESOURCES = ENGINE_RESOURCES
RELAY_BUFFER_SIZE = 256
RELAY_STRING_LIMIT = 256
_relay: "RelaySpanProcessor | None" = None
_direct: "_DirectTraceProcessor | None" = None


# 双端使用相同的静态阶段名和诊断指标语法。禁止动态编号、自由文本和专用协议字段。
_PHASE_NAME = re.compile(r"[a-z]+(?:\.[a-z][a-z_]{0,23}){1,4}")
_METRIC = re.compile(r"aidev\.(?:[a-z][a-z_]{0,19}\.){0,2}(cache_hit|enabled|success|count|duration_ms)")
_RESERVED = frozenset(
    {
        "reload",
        "prewarm",
        "gen_ai",
        "invoke_agent",
        "execution",
        "chat_model",
        "model",
        "tool",
        "prompt",
        "secret",
        "token",
        "password",
        "credential",
        "exception",
        "content",
        "input",
        "output",
    }
)
_PROTECTED = _RESERVED | {
    "gen",
    "agent",
    "engine",
    "sandbox",
    "user",
    "username",
    "session",
    "run",
    "trace",
    "span",
    "request",
    "tenant",
    "app",
    "id",
    "code",
}


@lru_cache(maxsize=16)
def _minute_budget(namespace: str, minute: int) -> tuple[set[str], set[str]]:
    # 每个进程按命名空间分开计数，窗口轮换后自动恢复，不访问外部存储。
    return set(), set()


def _admit(values: set[str], value: str) -> bool:
    if value in values:
        return True
    if len(values) >= 128:
        return False
    values.add(value)
    return True


def _diagnostic_name(name: str) -> bool:
    if len(name) > 72 or not _PHASE_NAME.fullmatch(name):
        return False
    namespace, *parts = name.split(".")
    return (
        (namespace == "adapter" or namespace in ENGINE_RESOURCES)
        and not _RESERVED.intersection(parts)
        and not any(part.endswith("_") or "__" in part for part in parts)
        # 仅保护已有 ACP/RPC 专用阶段，普通阶段可继续派生子阶段。
        and not (parts[0] in {"acp", "rpc"} and any(name.startswith(base + ".") for base in RELAY_SPAN_NAMES))
    )


def _diagnostic_attributes(name: str, raw) -> dict | None:
    names, keys = _minute_budget(name.partition(".")[0], int(monotonic() // 60))
    if not _admit(names, name):
        return None
    result = {}
    if not isinstance(raw, dict):
        return result
    for index, (key, value) in enumerate(raw.items()):
        if index >= 128 or len(result) >= 16:
            break
        if not isinstance(key, str) or len(key) > 64:
            continue
        match = _METRIC.fullmatch(key)
        if not match or _PROTECTED.intersection(re.split(r"[._]", key[: match.start(1)])):
            continue
        field = match[1]
        if field == "duration_ms":
            valid = type(value) in (int, float) and 0 <= value <= 86_400_000
        elif field == "count":
            valid = type(value) is int and 0 <= value <= 1_000_000_000
        else:
            valid = type(value) is bool
        if valid and _admit(keys, key):
            result[key] = value
    return result


def _allowed_attributes_for_engine_span(name: str, attributes: dict | None, *, capture_content: bool) -> frozenset[str]:
    if is_standard_engine_span(name, attributes):
        return (
            STANDARD_ENGINE_METADATA_KEYS | CONTENT_ATTRIBUTE_KEYS if capture_content else STANDARD_ENGINE_METADATA_KEYS
        )
    return STANDARD_ENGINE_METADATA_KEYS


def _record_attributes_for_target(record: dict, *, capture_content: bool) -> dict:
    raw = record.get("attributes") or {}
    allowed = _allowed_attributes_for_engine_span(record["name"], raw, capture_content=capture_content)
    return sanitize_span_attributes(
        raw,
        allowed=allowed,
        policy=ContentCapturePolicy(enabled=capture_content),
    )


def _status_message_for_target(record: dict, attrs: dict, *, capture_content: bool) -> str | None:
    if record.get("status") != StatusCode.ERROR.name:
        return None
    if capture_content:
        message = record.get("status_message")
        return message[:64] if isinstance(message, str) and message else None
    return _safe_error_description(attrs.get("error.type"))


def _safe_error_description(err_type: object) -> str:
    if isinstance(err_type, str) and err_type:
        return safe_error_type(err_type, default="error")[:64]
    return "error"


def _wire_record(record: dict, *, capture_content: bool = False) -> dict:
    """生成发往 Channel 中转的 JSON 安全字典（将数组转为 list 以便 JSON 序列化）。"""
    attrs = _record_attributes_for_target(record, capture_content=capture_content)
    serializable = {key: list(value) if isinstance(value, tuple) else value for key, value in attrs.items()}
    status_message = _status_message_for_target(record, attrs, capture_content=capture_content) or ""
    return {**record, "status_message": status_message, "attributes": serializable}


def _span_record(
    span: ReadableSpan,
    *,
    allowed: frozenset[str],
    include_status: bool = False,
    capture_content: bool = False,
) -> dict:
    attrs = sanitize_span_attributes(
        dict(span.attributes or {}),
        allowed=allowed,
        policy=ContentCapturePolicy(enabled=capture_content),
    )
    return _record_fields(span, attrs, include_status=include_status)


def _record_fields(span: ReadableSpan, attrs: dict, *, include_status: bool = False) -> dict:
    return {
        "name": span.name,
        "kind": span.kind.name,
        "trace_id": format_trace_id(span.context.trace_id),
        "span_id": format_span_id(span.context.span_id),
        "parent_span_id": format_span_id(span.parent.span_id) if span.parent else "",
        "start_ns": span.start_time,
        "end_ns": span.end_time,
        "status": span.status.status_code.name,
        "status_message": (span.status.description or "")[:64] if include_status else "",
        "attributes": attrs,
    }


def _diagnostic_record(span: ReadableSpan) -> dict | None:
    attrs = _diagnostic_attributes(span.name, dict(span.attributes or {}))
    if attrs is None:
        return None
    return _record_fields(span, attrs)


def _direct_phase(span: ReadableSpan) -> ReadableSpan | None:
    if span.name in RELAY_SPAN_NAMES:
        return span
    namespace = span.name.partition(".")[0]
    if namespace != "adapter" and namespace not in ENGINE_RESOURCES:
        return span
    record = _diagnostic_record(span) if _diagnostic_name(span.name) else None
    return _adapter_span(record) if record is not None else None


SERVING_PARENT = otel_context.create_key("serving_parent")


def _application_record(record: dict) -> dict:
    """仅本轮直接挂在 relay 下的两个入口可跨过平台中间层。"""
    turn = otel_context.get_value(SERVING_PARENT)
    if turn and record["name"] in {"turn.queue", AGENT_EXECUTION_SPAN_NAME}:
        run_id, relay, client = turn
        if (
            record["attributes"].get("aidev.run.id") == run_id
            and record["trace_id"] == format_trace_id(client.trace_id)
            and record["parent_span_id"] == format_span_id(relay.span_id)
            and record["span_id"] != format_span_id(client.span_id)
        ):
            return {**record, "parent_span_id": format_span_id(client.span_id)}
    return record


def _engine_span(record: dict, *, app_code: str = "", capture_content: bool = False) -> ReadableSpan | None:
    attrs = _record_attributes_for_target(record, capture_content=capture_content)
    resource = resolve_engine_resource(record["name"], attrs)
    if resource is None:
        return None
    trace_id, span_id = int(record["trace_id"], 16), int(record["span_id"], 16)
    parent_id = int(record["parent_span_id"], 16) if record.get("parent_span_id") else 0
    sampled = TraceFlags(TraceFlags.SAMPLED)
    parent = SpanContext(trace_id, parent_id, is_remote=True, trace_flags=sampled) if parent_id else None
    status_code = StatusCode[record["status"]]
    description = _status_message_for_target(record, attrs, capture_content=capture_content)
    status = Status(status_code, description) if status_code is StatusCode.ERROR else Status(status_code)
    return ReadableSpan(
        name=record["name"],
        context=SpanContext(trace_id, span_id, is_remote=False, trace_flags=sampled),
        parent=parent,
        resource=resource.merge(Resource({"service.name": app_code})) if app_code else resource,
        attributes=attrs,
        kind=SpanKind[record["kind"]],
        status=status,
        start_time=record["start_ns"],
        end_time=record["end_ns"],
        instrumentation_scope=_FRAMEWORK_SCOPE,
    )


def _adapter_span(record: dict, app_code: str = "") -> ReadableSpan:
    trace_id, span_id = int(record["trace_id"], 16), int(record["span_id"], 16)
    parent_id = int(record["parent_span_id"], 16) if record.get("parent_span_id") else 0
    sampled = TraceFlags(TraceFlags.SAMPLED)
    parent = SpanContext(trace_id, parent_id, is_remote=True, trace_flags=sampled) if parent_id else None
    status_code = StatusCode[record["status"]]
    description = record.get("status_message") or None
    status = Status(status_code, description) if status_code is StatusCode.ERROR else Status(status_code)
    return ReadableSpan(
        name=record["name"],
        context=SpanContext(trace_id, span_id, is_remote=False, trace_flags=sampled),
        parent=parent,
        resource=_ADAPTER_RESOURCE.merge(Resource({"service.name": app_code}))
        if app_code and record["name"] == "turn.queue"
        else _ADAPTER_RESOURCE,
        attributes=record["attributes"],
        kind=SpanKind[record["kind"]],
        status=status,
        start_time=record["start_ns"],
        end_time=record["end_ns"],
        instrumentation_scope=_ADAPTER_SCOPE,
    )


_ENGINE_EXPORT_STATUS = EXPORT_STATUS_KEY


def _mark_engine_mirror(record: dict, status: EngineExportStatus) -> dict:
    return {**record, "attributes": {**record["attributes"], _ENGINE_EXPORT_STATUS: status}}


class _PlatformEngineProcessor(BatchSpanProcessor):
    """Bound direct export without allowing its SDK batch queue to discard the Channel copy."""

    def __init__(
        self,
        primary: SpanExporter,
        mirror: Callable[[Sequence[ReadableSpan], EngineExportStatus], None],
        *,
        capacity: int = RELAY_BUFFER_SIZE,
        target_key: tuple[str, str, str] | None = None,
        capture_content: bool = False,
    ):
        pending = threading.BoundedSemaphore(capacity)

        def publish(spans: Sequence[ReadableSpan], status: EngineExportStatus) -> None:
            try:
                # 队列在 on_end 已交给 Channel，批量回执仅镜像引擎 Span。
                engines = [span for span in spans if span.name != "turn.queue"]
                if engines:
                    mirror(engines, status)
            finally:
                pending.release(len(spans))

        self._pending = pending
        self.target_key = target_key
        self.capture_content = capture_content
        super().__init__(
            MirroringSpanExporter(primary, publish),
            max_queue_size=capacity,
            max_export_batch_size=min(64, capacity),
            schedule_delay_millis=1000,
        )

    def try_submit(self, span: ReadableSpan) -> bool:
        if not self._pending.acquire(blocking=False):
            return False
        self.on_end(span)
        return True


class _ExtraOtelProcessor(BatchSpanProcessor):
    """Bounded OTLP processor for Agent Info and caller-forwarded targets."""

    def __init__(
        self,
        primary: SpanExporter,
        *,
        target_key: tuple[str, str, str],
        app_code: str = "",
        capacity: int = RELAY_BUFFER_SIZE,
        capture_content: bool = False,
        platform: bool = False,
    ):
        pending = threading.BoundedSemaphore(capacity)
        self._pending = pending
        self.app_code = app_code
        self.target_key = target_key
        self.capture_content = capture_content
        self.platform = platform
        super().__init__(
            ResilientSpanExporter(primary, on_complete=lambda spans: pending.release(len(spans))),
            max_queue_size=capacity,
            max_export_batch_size=min(64, capacity),
            schedule_delay_millis=1000,
        )

    def try_submit(self, span: ReadableSpan) -> bool:
        context = span.get_span_context()
        if context is None or not context.trace_flags.sampled:
            return False
        if not self._pending.acquire(blocking=False):
            return False
        try:
            super().on_end(span)
        except Exception:
            self._pending.release()
            raise
        return True

    def on_end(self, span: ReadableSpan) -> None:
        # Direct provider callbacks and relayed spans share one bounded queue.
        engine = is_standard_engine_span(span.name, dict(span.attributes or {}))
        if span.name == "turn.queue" or engine:
            record = _span_record(
                span,
                allowed=STANDARD_ENGINE_METADATA_KEYS | CONTENT_ATTRIBUTE_KEYS if engine else RELAY_ATTRIBUTE_KEYS,
                include_status=engine or not self.platform,
                capture_content=self.capture_content,
            )
            if not self.platform:
                record = _application_record(record)
            projected = (
                _engine_span(record, app_code=self.app_code, capture_content=self.capture_content)
                if engine
                else _adapter_span(record, self.app_code)
            )
            if projected is not None:
                self.try_submit(projected)
            return
        projected = _direct_phase(span)
        if projected is None:
            return
        # Diagnostic spans are already projected with their own metric allowlist.
        if self.platform and projected is span:
            projected = _adapter_span(_span_record(span, allowed=RELAY_ATTRIBUTE_KEYS))
        self.try_submit(projected)


class RelaySpanProcessor(SpanProcessor):
    """缓存已结束的阶段 Span，保留原始 trace_id / span_id / parent_span_id，由 Channel 代为导出。"""

    def __init__(self, maxlen: int = RELAY_BUFFER_SIZE, *, app_code: str = ""):
        self.app_code = app_code
        self._spans: deque[dict] = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._run_traces: deque[str] = deque(maxlen=maxlen)
        self._platform: _PlatformEngineProcessor | None = None
        self._secondary_platforms: tuple[_ExtraOtelProcessor, ...] = ()
        self._reserved_platform_keys: frozenset[tuple[str, str, str]] = frozenset()
        self._extra_processors: tuple[_ExtraOtelProcessor, ...] = ()

    def on_start(self, span, parent_context=None) -> None:
        if span.name == AGENT_EXECUTION_SPAN_NAME and span.context.trace_flags.sampled:
            with self._lock:
                self._run_traces.append(format_trace_id(span.context.trace_id))

    def set_platform(
        self,
        processor: _PlatformEngineProcessor | None,
        secondary: Sequence[_ExtraOtelProcessor] = (),
        *,
        reserved_keys: Sequence[tuple[str, str, str]] = (),
    ) -> None:
        with self._lock:
            self._platform = processor
            self._secondary_platforms = tuple(secondary)
            self._reserved_platform_keys = frozenset(reserved_keys)

    def set_extra_processors(self, processors: Sequence[_ExtraOtelProcessor]) -> None:
        with self._lock:
            self._extra_processors = tuple(processors)

    def any_content_target_enabled(self) -> bool:
        with self._lock:
            if self._platform is not None and self._platform.capture_content:
                return True
            if any(processor.capture_content for processor in self._secondary_platforms):
                return True
            return any(
                processor.capture_content
                for processor in self._extra_processors
                if processor.target_key not in self._reserved_platform_keys
            )

    def append_engine(self, record: dict, *, trusted_local: bool = False) -> None:
        # 外部接收的引擎 Span 必须属于本 Adapter 启动的采样 Trace；
        # 本进程公共模型代理在并发归属不明时生成的隔离根 chat Span 仅在存在活跃/已启动 run 时放行，避免漏报且不猜会话。
        handled_keys: set[tuple[str, str, str]] = set()
        channel_capture = capture_content_enabled()
        with self._lock:
            if record["trace_id"] not in self._run_traces and not (trusted_local and bool(self._run_traces)):
                return
            secondary = self._secondary_platforms
            reserved_platform_keys = self._reserved_platform_keys
            extra = self._extra_processors
            platform = self._platform
            if platform is None:
                if resolve_engine_resource(record["name"], record.get("attributes")) is None:
                    return
                self._spans.append(_wire_record(record, capture_content=channel_capture))
            else:
                # 平台目标一旦接管该 (endpoint, protocol, token) 身份，即便队列饱和走 Channel fallback，
                # 也不得回落到同身份、内容策略更宽松的附加处理器重复投递。
                if platform.target_key is not None:
                    handled_keys.add(platform.target_key)
                direct_span = _engine_span(record, app_code=self.app_code, capture_content=platform.capture_content)
                if direct_span is None:
                    return
                if not platform.try_submit(direct_span):
                    self._spans.append(
                        _mark_engine_mirror(_wire_record(record, capture_content=channel_capture), "fallback")
                    )
        for processor in secondary:
            if processor.target_key in handled_keys:
                continue
            handled_keys.add(processor.target_key)
            extra_span = _engine_span(record, app_code=self.app_code, capture_content=processor.capture_content)
            if extra_span is not None:
                processor.try_submit(extra_span)
        # 所有已配置的平台目标身份（包含构造初始化失败的目标）均不得由同身份应用处理器绕过内容策略重投。
        handled_keys.update(reserved_platform_keys)
        for processor in extra:
            if processor.target_key in handled_keys:
                continue
            handled_keys.add(processor.target_key)
            extra_span = _engine_span(
                _application_record(record), app_code=self.app_code, capture_content=processor.capture_content
            )
            if extra_span is not None:
                processor.try_submit(extra_span)

    def mirror_engine_spans(self, spans: Sequence[ReadableSpan], status: EngineExportStatus) -> None:
        channel_capture = capture_content_enabled()
        with self._lock:
            for span in spans:
                raw_attrs = dict(span.attributes or {})
                allowed = _allowed_attributes_for_engine_span(span.name, raw_attrs, capture_content=channel_capture)
                record = _span_record(span, allowed=allowed, include_status=True, capture_content=channel_capture)
                wire = _wire_record(record, capture_content=channel_capture)
                self._spans.append(_mark_engine_mirror(wire, status))

    def on_end(self, span: ReadableSpan) -> None:
        context = span.get_span_context()
        if context is None or not context.trace_flags.sampled:
            return
        raw_attrs = dict(span.attributes or {})
        if is_standard_engine_span(span.name, raw_attrs):
            # 内存态保留内容供显式授权的目标裁剪，不授权目标在出口阶段独立剥离。
            allow_content = capture_content_enabled() or self.any_content_target_enabled()
            allowed = _allowed_attributes_for_engine_span(span.name, raw_attrs, capture_content=allow_content)
            scope = getattr(span, "instrumentation_scope", None)
            trusted_local = getattr(scope, "name", None) == MODEL_PROXY_SCOPE_NAME
            self.append_engine(
                _span_record(span, allowed=allowed, include_status=True, capture_content=allow_content),
                trusted_local=trusted_local,
            )
        elif span.name in RELAY_SPAN_NAMES or _diagnostic_name(span.name):
            record = (
                _span_record(span, allowed=RELAY_ATTRIBUTE_KEYS, include_status=True)
                if span.name in RELAY_SPAN_NAMES
                else _diagnostic_record(span)
            )
            if record is None:
                return
            with self._lock:
                self._spans.append(record)
                secondary = self._secondary_platforms
                extra = self._extra_processors
                reserved = self._reserved_platform_keys
                primary = self._platform
            seen = set()
            if primary is not None and span.name == "turn.queue":
                primary.try_submit(_adapter_span(record, self.app_code))
                seen.add(primary.target_key)
            for processor in secondary:
                if processor.target_key not in seen:
                    seen.add(processor.target_key)
                    processor.try_submit(_adapter_span(record, self.app_code))
            if span.name == "turn.queue":
                seen.update(reserved)
            for processor in extra:
                if processor.target_key not in seen:
                    seen.add(processor.target_key)
                    processor.try_submit(_adapter_span(_application_record(record), self.app_code))

    def append(self, record: dict) -> None:
        with self._lock:
            self._spans.append(record)

    def restore(self, records: list[dict]) -> None:
        # 重连优先重发未送出的旧批次，满载时仍保持缓冲区有界。
        with self._lock:
            self._spans.extendleft(reversed(records))

    def drain(self, limit: int) -> list[dict]:
        with self._lock:
            return [self._spans.popleft() for _ in range(min(limit, len(self._spans)))]

    def shutdown(self) -> None:
        # 进程退出前仍需把失败阶段的 Span 交给 Channel，关闭 TracerProvider 时不清空缓存。
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


def configure_relay_otel(app_code: str = "") -> tuple[TracerProvider]:
    """无 OTLP 出口时启用记录型 Span，阶段 Span 由启动进度回调和 Runner 连接转交 Channel。"""
    global _relay
    processor = RelaySpanProcessor(app_code=app_code)
    provider = TracerProvider(
        resource=Resource.create({"service.name": "aidev-agent-adapter"}), sampler=ParentBased(ALWAYS_ON)
    )
    provider.add_span_processor(processor)
    trace.set_tracer_provider(provider)
    _relay = processor
    return (provider,)


@asynccontextmanager
async def platform_engine_export(target: PlatformTraceTarget | Sequence[PlatformTraceTarget] | None):
    """Install one or more platform exporters for this generation without replacing the global tracer provider."""
    relay = _relay
    if target is None:
        yield
        return
    if isinstance(target, PlatformTraceTarget):
        targets: list[PlatformTraceTarget] = [target]
    else:
        targets = [item for item in target if isinstance(item, PlatformTraceTarget)]
    if relay is None:
        if _direct is not None:
            async with _direct.export_targets(targets, platform=True):
                yield
        else:
            yield
        return
    if not targets:
        yield
        return
    primary_processor: _PlatformEngineProcessor | None = None
    secondary_processors: list[_ExtraOtelProcessor] = []
    reserved_keys: list[tuple[str, str, str]] = []
    seen_keys: set[tuple[str, str, str]] = set()
    for item in targets:
        key = target_identity(item)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        reserved_keys.append(key)
        try:
            exporter = create_platform_exporter(item, public_apm=True)
        except Exception:
            logger.warning("Agent Info OTLP initialization failed; skipping target")
            continue
        if primary_processor is None:
            primary_processor = _PlatformEngineProcessor(
                exporter,
                relay.mirror_engine_spans,
                target_key=key,
                capture_content=item.capture_content,
            )
        else:
            secondary_processors.append(
                _ExtraOtelProcessor(
                    exporter,
                    target_key=key,
                    capture_content=item.capture_content,
                )
            )
    relay.set_platform(primary_processor, secondary_processors, reserved_keys=reserved_keys)
    try:
        yield
    finally:
        relay.set_platform(None, (), reserved_keys=())
        if primary_processor is not None:
            await asyncio.to_thread(primary_processor.shutdown)
        for processor in secondary_processors:
            await asyncio.to_thread(processor.shutdown)


@asynccontextmanager
async def extra_otel_export(
    targets: Sequence[PlatformTraceTarget],
    *,
    provider: TracerProvider | None = None,
    app_code: str = "",
):
    """Attach caller-forwarded OTLP exporters for the sandbox lifetime without replacing global tracing."""
    valid_targets = [target for target in targets if isinstance(target, PlatformTraceTarget)]
    if not valid_targets:
        yield
        return
    relay = _relay
    if relay is None and _direct is not None and provider is _direct.provider:
        async with _direct.export_targets(valid_targets, platform=False):
            yield
        return
    processors = _create_extra_processors(valid_targets, app_code)
    if not processors:
        yield
        return
    if relay is not None:
        relay.set_extra_processors(processors)
        try:
            yield
        finally:
            relay.set_extra_processors(())
            for processor in processors:
                await asyncio.to_thread(processor.shutdown)
        return
    if provider is not None:
        for processor in processors:
            provider.add_span_processor(processor)
        yield
        return
    for processor in processors:
        await asyncio.to_thread(processor.shutdown)
    yield


def _create_extra_processors(
    valid_targets: Sequence[PlatformTraceTarget], app_code: str, *, platform: bool = False
) -> list[_ExtraOtelProcessor]:
    processors: list[_ExtraOtelProcessor] = []
    seen_keys = set()
    for target in valid_targets:
        key = target_identity(target)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        try:
            primary = create_platform_exporter(target, public_apm=platform)
        except Exception:
            logger.warning("OTLP exporter initialization failed; skipping target")
            continue
        processors.append(
            _ExtraOtelProcessor(
                primary,
                target_key=key,
                capture_content=target.capture_content,
                app_code=app_code,
                platform=platform,
            )
        )
    return processors


def any_target_captures_content() -> bool:
    if capture_content_enabled():
        return True
    if _relay is not None:
        return _relay.any_content_target_enabled()
    return _direct is not None and any(processor.capture_content for processor in _direct.active_targets)


def relay_enabled() -> bool:
    return _relay is not None


def drain_relay_spans(limit: int) -> list[dict]:
    return _relay.drain(limit) if _relay is not None else []


def restore_relay_spans(records: list[dict]) -> None:
    if _relay is not None:
        _relay.restore(records)


class _DirectTraceProcessor(BatchSpanProcessor):
    """只为直报的队列和引擎 Span 构造资源副本，不改变共享 Span 或指标身份。"""

    def __init__(self, exporter: SpanExporter, app_code: str, provider: TracerProvider):
        super().__init__(exporter)
        self.provider = provider
        self.app_code = app_code
        self.platform: list[_ExtraOtelProcessor] = []
        self.extra: list[_ExtraOtelProcessor] = []
        self.reserved: set[tuple[str, str, str]] = set()
        self.active_targets: tuple[_ExtraOtelProcessor, ...] = ()
        endpoint = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or (
            os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").rstrip("/") + "/v1/traces"
        )
        headers = os.getenv("OTEL_EXPORTER_OTLP_TRACES_HEADERS") or os.getenv("OTEL_EXPORTER_OTLP_HEADERS", "")
        token = parse_env_headers(headers, liberal=True).get("x-bk-token", "")
        self.process_key = (endpoint.rstrip("/"), "http", token)

    def _refresh_targets(self) -> None:
        self.active_targets = (*self.platform, *(p for p in self.extra if p.target_key not in self.reserved))

    @asynccontextmanager
    async def export_targets(self, targets: Sequence[PlatformTraceTarget], *, platform: bool):
        distinct = [target for target in targets if target_identity(target) != self.process_key]
        processors = _create_extra_processors(distinct, self.app_code, platform=platform)
        if platform:
            self.platform = processors
            self.reserved = {target_identity(target) for target in distinct}
        else:
            self.extra = processors
        self._refresh_targets()
        try:
            yield
        finally:
            if platform:
                self.platform = []
                self.reserved = set()
            else:
                self.extra = []
            self._refresh_targets()
            for processor in processors:
                await asyncio.to_thread(processor.shutdown)

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        flushed = super().force_flush(timeout_millis)
        for processor in self.active_targets:
            flushed = processor.force_flush(timeout_millis) and flushed
        return flushed

    def shutdown(self) -> None:
        global _direct
        if _direct is self:
            _direct = None
        super().shutdown()

    def on_end(self, span: ReadableSpan) -> None:
        span = _direct_phase(span)
        if span is None:
            return
        for processor in self.active_targets:
            processor.on_end(span)
        service = ""
        attributes = span.attributes
        status = span.status
        if span.name == "turn.queue":
            service = self.app_code
        elif is_standard_engine_span(span.name, span.attributes or {}):
            if not capture_content_enabled():
                attributes = {
                    key: value for key, value in (attributes or {}).items() if key not in CONTENT_ATTRIBUTE_KEYS
                }
                if status.status_code is StatusCode.ERROR:
                    description = _safe_error_description(attributes.get("error.type"))
                    if "error.type" in attributes:
                        attributes["error.type"] = description
                    status = Status(StatusCode.ERROR, description)
            engine = resolve_engine_resource(span.name, span.attributes)
            if engine is not None:
                service = self.app_code or engine.attributes["service.name"]
        if service or attributes is not span.attributes or status is not span.status:
            span = ReadableSpan(
                name=span.name,
                context=span.context,
                parent=span.parent,
                resource=span.resource.merge(Resource({"service.name": service})) if service else span.resource,
                attributes=attributes,
                events=span.events,
                links=span.links,
                kind=span.kind,
                status=status,
                start_time=span.start_time,
                end_time=span.end_time,
                instrumentation_scope=span.instrumentation_scope,
            )
        super().on_end(span)


def configure_adapter_otel(app_code: str = "") -> tuple[TracerProvider, MeterProvider]:
    """初始化 Adapter 进程自身的 OTel TracerProvider 与 MeterProvider。"""
    global _direct
    resource = Resource.create({"service.name": "aidev-agent-adapter"})
    provider = TracerProvider(resource=resource)
    _direct = _DirectTraceProcessor(OTLPSpanExporter(), app_code, provider)
    provider.add_span_processor(_direct)
    trace.set_tracer_provider(provider)
    meter_provider = MeterProvider(
        resource=resource,
        metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter(), export_interval_millis=5000)],
    )
    metrics.set_meter_provider(meter_provider)
    return provider, meter_provider


def configure_otel(settings: Settings, endpoint: str) -> tuple[TracerProvider, MeterProvider]:
    provider, meter_provider = configure_adapter_otel(getattr(settings, "agent_app_code", ""))
    configure_engine_otel(settings, endpoint, metrics_enabled=True)
    return provider, meter_provider


def configure_engine_otel(settings: Settings, endpoint: str, *, metrics_enabled: bool, headers=None) -> None:
    if getattr(settings, "engine", EngineType.OPENCLAW) != EngineType.OPENCLAW:
        return
    if not OTEL_PLUGIN_DIR.is_dir():
        logger.warning(
            "OpenClaw diagnostics-otel plugin directory not found (%s); skipping engine OTLP plugin",
            OTEL_PLUGIN_DIR,
        )
        return
    plugins = settings.native_config.setdefault("plugins", {})
    allowed = plugins.setdefault("allow", ["openai"])
    if "diagnostics-otel" not in allowed:
        allowed.append("diagnostics-otel")
    plugins.setdefault("entries", {})["diagnostics-otel"] = {"enabled": True}
    settings.native_config["diagnostics"] = {
        "enabled": True,
        "otel": {
            "enabled": True,
            "traces": True,
            "metrics": metrics_enabled,
            "protocol": "http/protobuf",
            **({"headers": headers} if headers else {}),
            "logs": False,
            "captureContent": False,
            "serviceName": "openclaw-gateway",
        },
    }
    settings.engine_env["OTEL_EXPORTER_OTLP_ENDPOINT"] = endpoint


def append_engine_record(record: dict) -> None:
    if _relay is not None:
        _relay.append_engine(record)
