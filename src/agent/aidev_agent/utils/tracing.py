# -*- coding: utf-8 -*-
"""Optional OpenTelemetry helpers shared by Agent SDK integrations."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

try:
    from opentelemetry import context as context_api
    from opentelemetry import trace
    from opentelemetry.trace import SpanKind, Tracer
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
except ImportError:  # OpenTelemetry is an optional Agent SDK extra.
    context_api = None
    trace = None
    SpanKind = None
    Tracer = Any
    TraceContextTextMapPropagator = None

_agent_tracer: Tracer | None = None
CLIENT_SPAN_KIND = SpanKind.CLIENT if SpanKind is not None else None
_W3C_TRACEPARENT_RE = re.compile(r"^[0-9a-fA-F]{2}-([0-9a-fA-F]{32})-[0-9a-fA-F]{16}-[0-9a-fA-F]{2}$")
_ZERO_TRACE_ID = "0" * 32


class _NoOpSpan:
    """Minimal span surface used when the OpenTelemetry extra is absent."""

    @staticmethod
    def is_recording() -> bool:
        return False

    @staticmethod
    def set_attribute(name: str, value: Any) -> None:
        return None

    @staticmethod
    def add_event(name: str, attributes: dict[str, Any] | None = None) -> None:
        return None


def get_current_span() -> Any:
    """Return the active span, including a safe fallback without the OTel extra."""
    return trace.get_current_span() if trace is not None else _NoOpSpan()


def set_agent_tracer(tracer: Tracer | None) -> None:
    """Register the tracer owned by ``BkAidevAgentInstrumentor``.

    The agent exporter intentionally uses a private ``TracerProvider``. Code
    outside the LangChain callback therefore cannot rely on the global tracer
    provider when it needs to create a child span.
    """

    global _agent_tracer
    _agent_tracer = tracer


def get_agent_tracer(name: str) -> Tracer | None:
    """Return the agent tracer, falling back to the global no-op capable API."""

    return _agent_tracer or (trace.get_tracer(name) if trace is not None else None)


def get_current_trace_id() -> str | None:
    """Return the active OpenTelemetry trace ID without requiring the OTel extra."""

    if trace is None:
        return None
    context = trace.get_current_span().get_span_context()
    return format(context.trace_id, "032x") if context.trace_id else None


def extract_trace_id(carrier: Any) -> str | None:
    """从 W3C traceparent 载体提取合法 32 位小写 trace_id，无需依赖 OTel 可选包。"""
    if not isinstance(carrier, Mapping):
        return None
    traceparent = ""
    for key, value in carrier.items():
        if isinstance(key, str) and key.lower() == "traceparent" and isinstance(value, str):
            traceparent = value.strip()
            break
    if not traceparent:
        return None
    match = _W3C_TRACEPARENT_RE.match(traceparent)
    if not match:
        return None
    trace_id = match.group(1).lower()
    return None if trace_id == _ZERO_TRACE_ID else trace_id


def trace_headers() -> dict[str, str]:
    """Capture W3C trace context only; do not propagate credentials or baggage."""
    carrier: dict[str, str] = {}
    if TraceContextTextMapPropagator is not None:
        TraceContextTextMapPropagator().inject(carrier)
    return carrier


@contextmanager
def propagated_trace_context(carrier: Any) -> Iterator[None]:
    """Restore a durable parent, isolating missing/invalid context from the worker."""
    if context_api is None or TraceContextTextMapPropagator is None:
        yield
        return
    carrier = carrier if isinstance(carrier, dict) else {}
    safe = {key: carrier[key] for key in ("traceparent", "tracestate") if isinstance(carrier.get(key), str)}
    token = context_api.attach(TraceContextTextMapPropagator().extract(safe, context=context_api.Context()))
    try:
        yield
    finally:
        context_api.detach(token)


@contextmanager
def recording_span(
    name: str,
    *,
    attributes: dict[str, Any] | None = None,
    kind: Any = None,
    root: bool = False,
    parent_context: Any = None,
    record_exception: bool = True,
    use_global_tracer: bool = False,
) -> Iterator[Any]:
    """Create a span with the selected tracer, or safely no-op without OTel.

    ``use_global_tracer=True`` keeps application-module spans on the global
    provider and its ``service.name`` resource. The default remains the Agent
    provider so existing SDK spans keep their current service identity.

    ``root=True`` starts a new trace even when the caller happens to have an
    active context. This is intended for protocol entrypoints that represent a
    new inbound request rather than a child operation of a long-lived client.
    """

    tracer = trace.get_tracer(__name__) if use_global_tracer and trace is not None else get_agent_tracer(__name__)
    if tracer is None:
        yield _NoOpSpan()
        return

    start_kwargs: dict[str, Any] = {"attributes": attributes or {}}
    if not record_exception:
        start_kwargs.update(record_exception=False, set_status_on_exception=False)
    if kind is not None:
        start_kwargs["kind"] = kind
    if parent_context is not None:
        start_kwargs["context"] = parent_context
    if root and context_api is not None:
        start_kwargs["context"] = context_api.Context()
    with tracer.start_as_current_span(name, **start_kwargs) as span:
        yield span
