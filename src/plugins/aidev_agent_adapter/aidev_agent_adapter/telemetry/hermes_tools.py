"""Metadata-only spans for the tool lifecycle reported over ACP."""

from typing import get_args

from acp.schema import ToolCallProgress, ToolCallStart, ToolKind
from opentelemetry import context, trace

_TOOL_KINDS = frozenset(get_args(ToolKind))
_TERMINAL = frozenset({"completed", "failed"})
_MAX_TRACED_TOOLS = 256


class ToolExecutionSpans:
    def __init__(self, parent: context.Context, *, engine: str = "hermes"):
        self._parent = parent
        self._engine = engine
        self._span_name = f"{engine}.tool.execution"
        # None marks a completed ID, so a duplicate terminal frame cannot make a second span.
        self._spans: dict[str, trace.Span | None] = {}

    def observe(self, update) -> None:
        if not isinstance(update, (ToolCallStart, ToolCallProgress)):
            return
        tool_id, status = update.tool_call_id, update.status
        if not tool_id or (tool_id in self._spans and self._spans[tool_id] is None):
            return
        span = self._spans.get(tool_id)
        if span is None:
            if (
                not isinstance(update, ToolCallStart)
                and status not in _TERMINAL
                and status not in {"in_progress", "pending"}
            ):
                return
            if len(self._spans) >= _MAX_TRACED_TOOLS:
                return
            # ACP notifications run on the transport's task, not the task running agent.run.
            span = trace.get_tracer(__name__).start_span(
                self._span_name, context=self._parent, attributes={"aidev.engine": self._engine}
            )
            self._spans[tool_id] = span
        # ACP titles may contain the actual command, path, or query. Only emit the protocol enum.
        if update.kind in _TOOL_KINDS:
            span.set_attribute("gen_ai.tool.type", update.kind)
        if status in _TERMINAL:
            if status == "failed":
                span.set_status(trace.StatusCode.ERROR)
            span.end()
            self._spans[tool_id] = None

    def close(self) -> None:
        for span in self._spans.values():
            if span is not None:
                # Missing terminal notification (including cancellation) must not look successful.
                span.set_status(trace.StatusCode.ERROR)
                span.end()
        self._spans.clear()


class HermesToolSpans(ToolExecutionSpans):
    def __init__(self, parent: context.Context):
        super().__init__(parent, engine="hermes")
