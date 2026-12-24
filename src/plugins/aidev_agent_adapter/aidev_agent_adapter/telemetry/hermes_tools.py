"""ACP 工具执行生命周期追踪：对齐标准 tool.execution 契约并保留旧格式灰度回退能力。"""

from __future__ import annotations

import re
from typing import Any, get_args

from acp.schema import ToolCallProgress, ToolCallStart, ToolKind
from opentelemetry import context, trace
from opentelemetry.trace import Status, StatusCode

from . import otel
from .genai_contract import (
    DEFAULT_MAX_INPUT_LENGTH,
    DEFAULT_MAX_OUTPUT_LENGTH,
    DESCRIPTION_STRING_LIMIT,
    TOOL_SPAN_NAME,
    build_subject_attributes,
    encode_tool_payload,
    redact_sensitive_text,
    safe_error_type,
    use_legacy_engine_spans,
)
from .turn_context import TurnTelemetryState, get_turn_telemetry

_TOOL_KINDS = frozenset(get_args(ToolKind))
_TERMINAL = frozenset({"completed", "failed"})
_MAX_TRACED_TOOLS = 256
_SAFE_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")


def _extract_meta(update: Any) -> dict[str, Any]:
    meta = getattr(update, "field_meta", None)
    if isinstance(meta, dict):
        return meta
    return {}


def _extract_structured_tool_name(update: Any) -> str | None:
    meta = _extract_meta(update)
    for key in ("toolName", "tool_name", "name"):
        value = meta.get(key)
        if isinstance(value, str) and value.strip():
            candidate = value.strip()
            if _SAFE_TOOL_NAME_RE.fullmatch(candidate):
                return candidate
    return None


def _extract_explicit_parent_id(update: Any) -> str | None:
    meta = _extract_meta(update)
    for key in ("parentToolCallId", "parent_tool_call_id", "parent_call_id"):
        value = meta.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _extract_content_texts(content: Any) -> list[str]:
    if not isinstance(content, list):
        return []
    texts: list[str] = []
    for item in content:
        if isinstance(item, dict):
            inner = item.get("content")
            if isinstance(inner, dict) and inner.get("type") == "text" and isinstance(inner.get("text"), str):
                texts.append(inner["text"])
            elif item.get("type") == "text" and isinstance(item.get("text"), str):
                texts.append(item["text"])
        else:
            inner = getattr(item, "content", None)
            text = getattr(inner, "text", None) if inner is not None else getattr(item, "text", None)
            if isinstance(text, str) and text:
                texts.append(text)
    return texts


def _extract_tool_result(engine: str, update: Any) -> tuple[Any, bool]:
    """返回 (结果值或 None, 是否仅部分/展示结果)。"""
    raw_output = getattr(update, "raw_output", None)
    content_texts = _extract_content_texts(getattr(update, "content", None))
    if engine == "opencode":
        # OpenCode 完成事件的正文标记主要在 content 中，rawOutput 常为 metadata/error。
        if content_texts:
            return "\n".join(content_texts), raw_output is None
        if raw_output is not None:
            return raw_output, True
        return None, False
    if raw_output is not None:
        return raw_output, False
    if content_texts:
        # Hermes 等框架若仅提供 content 摘要，标注部分可用，不冒充原始结构化结果。
        return "\n".join(content_texts), True
    return None, False


class ToolExecutionSpans:
    def __init__(
        self,
        parent: context.Context,
        *,
        engine: str = "hermes",
        turn_state: TurnTelemetryState | None = None,
        legacy_mode: bool | None = None,
    ):
        self._parent = parent
        self._engine = engine
        self._turn_state = turn_state if turn_state is not None else get_turn_telemetry(parent)
        self._legacy = use_legacy_engine_spans(engine) if legacy_mode is None else legacy_mode
        self._span_name = f"{engine}.tool.execution" if self._legacy else TOOL_SPAN_NAME
        # None marks a completed ID, so a duplicate terminal frame cannot make a second span.
        self._spans: dict[str, trace.Span | None] = {}
        self._names: dict[str, str | None] = {}

    def _start_tool_span(self, tool_id: str, update: Any) -> trace.Span:
        if self._legacy:
            return trace.get_tracer(__name__).start_span(
                self._span_name,
                context=self._parent,
                kind=trace.SpanKind.INTERNAL,
                attributes={"aidev.engine": self._engine},
            )

        explicit_parent = _extract_explicit_parent_id(update)
        structured_name = _extract_structured_tool_name(update)
        if self._turn_state is not None:
            resolved = self._turn_state.resolve_tool_call(tool_id, explicit_parent_id=explicit_parent)
            call_index = self._turn_state.next_tool_call_index()
            ui_id = self._turn_state.ui_id_for(tool_id)
            subject_attrs = dict(self._turn_state.subject_attrs)
        else:
            resolved = None
            call_index = len(self._spans) + 1
            ui_id = None
            subject_attrs = build_subject_attributes(engine=self._engine)

        tool_name = structured_name or (resolved.model_name if resolved is not None else None)
        self._names[tool_id] = tool_name

        attrs: dict[str, Any] = {
            **subject_attrs,
            "aidev.engine.code": self._engine,
            "aidev.telemetry.source": f"{self._engine}.acp",
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.type": "function",
            "tool.call_index": call_index,
        }
        if tool_name:
            attrs["gen_ai.tool.name"] = tool_name
            attrs["tool.name"] = tool_name
        if resolved is not None:
            attrs["gen_ai.tool.call.id"] = resolved.call_id
            attrs["aidev.tool.call_id.source"] = resolved.id_source
            if resolved.parent_call_id:
                attrs["aidev.tool.call_id.parent"] = resolved.parent_call_id
            if otel.any_target_captures_content():
                desc = resolved.description or (
                    self._turn_state.lookup_description(tool_name) if self._turn_state is not None else None
                )
                if desc:
                    attrs["gen_ai.tool.description"] = redact_sensitive_text(desc)[:DESCRIPTION_STRING_LIMIT]
        else:
            attrs["gen_ai.tool.call.id"] = tool_id
            attrs["aidev.tool.call_id.source"] = "execution_only"
            if explicit_parent:
                attrs["aidev.tool.call_id.parent"] = explicit_parent
        if ui_id:
            attrs["aidev.tool.call_id.ui"] = ui_id

        trusted = self._turn_state.lookup_trusted_tool(tool_name) if self._turn_state is not None else None
        if trusted is not None:
            if trusted.tool_type == "mcp" and trusted.mcp_server_name:
                attrs["tool.type"] = "mcp"
                attrs["mcp.method.name"] = "tools/call"
                attrs["mcp.server.name"] = trusted.mcp_server_name
                attrs["mcp.transport"] = trusted.mcp_transport or "unknown"
            elif trusted.tool_type == "http_api" and trusted.tool_code:
                attrs["tool.type"] = "http_api"
                attrs["tool.code"] = trusted.tool_code

        raw_input = getattr(update, "raw_input", None)
        if raw_input is not None and otel.any_target_captures_content():
            encoded_args = encode_tool_payload(raw_input, DEFAULT_MAX_INPUT_LENGTH)
            attrs["gen_ai.tool.call.arguments"] = encoded_args
            attrs["tool.input"] = encoded_args

        return trace.get_tracer(__name__).start_span(
            self._span_name,
            context=self._parent,
            kind=trace.SpanKind.INTERNAL,
            attributes=attrs,
        )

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
            span = self._start_tool_span(tool_id, update)
            self._spans[tool_id] = span

        # ACP titles may contain the actual command, path, or query. Only emit the protocol enum.
        if update.kind in _TOOL_KINDS:
            if self._legacy:
                span.set_attribute("gen_ai.tool.type", update.kind)
            else:
                span.set_attribute("aidev.tool.kind", update.kind)

        if not self._legacy:
            meta = _extract_meta(update)
            if not self._names.get(tool_id):
                late_name = _extract_structured_tool_name(update)
                if late_name:
                    self._names[tool_id] = late_name
                    span.set_attribute("gen_ai.tool.name", late_name)
                    span.set_attribute("tool.name", late_name)
            if self._turn_state is not None and (ui_id := self._turn_state.ui_id_for(tool_id)):
                span.set_attribute("aidev.tool.call_id.ui", ui_id)
            if status in _TERMINAL and not meta.get("partial"):
                result_value, is_partial = _extract_tool_result(self._engine, update)
                if is_partial:
                    span.set_attribute("aidev.tool.result.partial", True)
                if result_value is not None and otel.any_target_captures_content():
                    span.set_attribute(
                        "gen_ai.tool.call.result",
                        encode_tool_payload(result_value, DEFAULT_MAX_OUTPUT_LENGTH),
                    )

        if status in _TERMINAL:
            if status == "failed":
                if not self._legacy:
                    span.set_attribute("error.type", "ToolExecutionError")
                span.set_status(Status(StatusCode.ERROR))
            elif not self._legacy:
                span.set_status(Status(StatusCode.OK))
            span.end()
            self._spans[tool_id] = None

    def close(self, *, reason: str = "MissingToolTerminal") -> None:
        safe_reason = safe_error_type(reason, default="MissingToolTerminal")
        for span in self._spans.values():
            if span is not None:
                # Missing terminal notification (including cancellation) must not look successful.
                if not self._legacy:
                    span.set_attribute("error.type", safe_reason)
                span.set_status(Status(StatusCode.ERROR))
                span.end()
        self._spans.clear()
        self._names.clear()


class HermesToolSpans(ToolExecutionSpans):
    def __init__(
        self,
        parent: context.Context,
        *,
        turn_state: TurnTelemetryState | None = None,
        legacy_mode: bool | None = None,
    ):
        super().__init__(parent, engine="hermes", turn_state=turn_state, legacy_mode=legacy_mode)


__all__ = ["HermesToolSpans", "ToolExecutionSpans"]
