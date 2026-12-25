"""单轮执行双层 Span 生命周期管理：对齐内置 SDK 的 agent.execution + invoke_agent <agent_code>。"""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from typing import Any, Iterator
from zoneinfo import ZoneInfo

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.trace import Span, SpanKind, Status, StatusCode, format_span_id, set_span_in_context

from . import otel
from .genai_contract import (
    AGENT_EXECUTION_SPAN_NAME,
    DEFAULT_MAX_INPUT_LENGTH,
    DEFAULT_MAX_OUTPUT_LENGTH,
    INVOKE_AGENT_SPAN_PREFIX,
    build_subject_attributes,
    encode_structured_json,
    redact_sensitive_text,
    runtime_attributes,
    safe_error_type,
    truncate_tail,
)
from .turn_context import TurnTelemetryState, attach_turn_telemetry, current_trace_id_hex

_BEIJING_TZ = ZoneInfo("Asia/Shanghai")
try:
    ADAPTER_SDK_VERSION = version("aidev-agent-adapter")
except PackageNotFoundError:
    ADAPTER_SDK_VERSION = "unknown"


def _beijing_timestamp() -> tuple[str, int]:
    now = datetime.now(_BEIJING_TZ)
    return now.strftime("%Y-%m-%d %H:%M:%S"), int(now.timestamp() * 1_000_000_000)


def _invoke_span_name(agent_code: str | None) -> str:
    cleaned = agent_code.strip() if isinstance(agent_code, str) else ""
    return f"{INVOKE_AGENT_SPAN_PREFIX} {cleaned}" if cleaned else INVOKE_AGENT_SPAN_PREFIX


@dataclass
class TurnSpanHandle:
    """暴露给执行层的本轮 Span 与可信遥测状态句柄。"""

    execution_span: Span
    invoke_span: Span
    turn_telemetry: TurnTelemetryState
    _outcome: str = "error"
    _error_type: str | None = None
    _error_message: str | None = None

    def mark_completed(self, *, outcome: str = "completed") -> None:
        self._outcome = outcome
        self._error_type = None
        self._error_message = None

    def mark_failed(
        self,
        *,
        outcome: str = "error",
        error_type: str | BaseException | None = None,
        error_message: str | None = None,
    ) -> None:
        self._outcome = outcome
        self._error_type = safe_error_type(error_type, default="ExecutionError")
        if isinstance(error_message, str) and error_message.strip():
            self._error_message = redact_sensitive_text(error_message.strip())[:256]
        else:
            self._error_message = self._error_type

    def finalize(self) -> None:
        capture = otel.any_target_captures_content()
        end_time_str, end_time_unix_nano = _beijing_timestamp()
        total_in, total_out, total_tokens = self.turn_telemetry.token_totals()

        if capture:
            assistant_text, evicted_encoded_chars, was_evicted = self.turn_telemetry.assistant_text_tail()
            if assistant_text:
                encoded_out, tail_orig_len, tail_truncated = encode_structured_json(
                    [{"role": "assistant", "parts": [{"type": "text", "content": assistant_text}]}],
                    DEFAULT_MAX_OUTPUT_LENGTH,
                )
                self.invoke_span.set_attribute("gen_ai.output.messages", encoded_out)
                self.invoke_span.set_attribute(
                    "gen_ai.output.messages_original_length", tail_orig_len + evicted_encoded_chars
                )
                self.invoke_span.set_attribute("gen_ai.output.messages_truncated", tail_truncated or was_evicted)

        if self._error_type is not None:
            status_desc = (self._error_message or self._error_type)[:64] if capture else self._error_type[:64]
            self.invoke_span.set_attribute("error.type", self._error_type)
            self.invoke_span.set_status(Status(StatusCode.ERROR, status_desc))
        else:
            self.invoke_span.set_status(Status(StatusCode.OK))
        self.invoke_span.end()

        self.execution_span.set_attribute("agent.end_time", end_time_str)
        self.execution_span.set_attribute("agent.end_time_unix_nano", end_time_unix_nano)
        self.execution_span.set_attribute("agent.session.total_input_tokens", total_in)
        self.execution_span.set_attribute("agent.session.total_output_tokens", total_out)
        self.execution_span.set_attribute("agent.session.total_tokens", total_tokens)
        self.execution_span.set_attribute("aidev.run.outcome", self._outcome)
        if self._error_type is not None:
            self.execution_span.set_attribute("agent.status", "failed")
            self.execution_span.set_attribute("error.type", self._error_type)
            if capture:
                safe_msg = self._error_message or self._error_type
                self.execution_span.set_attribute("agent.error_message", safe_msg)
                self.execution_span.set_status(Status(StatusCode.ERROR, safe_msg[:64]))
            else:
                self.execution_span.set_status(Status(StatusCode.ERROR, self._error_type[:64]))
        else:
            self.execution_span.set_attribute("agent.status", "completed")
            self.execution_span.set_status(Status(StatusCode.OK))
        self.execution_span.end()


@contextmanager
def open_turn_spans(
    *,
    tracer: trace.Tracer,
    engine_code: str,
    run_id: str,
    thread_id: str,
    user_input: str,
    settings: Any,
    snapshot: Any,
    trusted_tools: dict[str, Any] | None = None,
) -> Iterator[TurnSpanHandle]:
    """打开外层 `agent.execution` (SERVER) 与内层 `invoke_agent <agent_code>` (INTERNAL) 并绑定上下文。"""
    identity = runtime_attributes()
    executor = identity.get("aidev.username") if isinstance(identity.get("aidev.username"), str) else ""
    agent_code = getattr(settings, "agent_code", None) or identity.get("aidev.agent.code") or ""
    agent_id = getattr(snapshot, "agent_id", None)
    agent_name = getattr(snapshot, "agent_name", None)
    agent_type = getattr(snapshot, "agent_type", None) or "third_party"
    service_catalogue = getattr(snapshot, "service_catalogue", None) or "unknown"
    updated_by = getattr(snapshot, "updated_by", None) or "unknown"
    agent_description = getattr(snapshot, "agent_description", None) or ""
    caller_app_code = getattr(settings, "agent_app_code", None) or ""
    start_time_str, start_time_unix_nano = _beijing_timestamp()
    capture = otel.any_target_captures_content()

    agent_info_summary = {
        "agent_id": str(agent_id) if agent_id is not None else "unknown",
        "agent_code": agent_code or "unknown",
        "agent_name": agent_name or "unknown",
        "agent_type": agent_type,
        "service_catalogue": service_catalogue,
        "updated_by": updated_by,
    }
    execution_attrs: dict[str, Any] = {
        **identity,
        "aidev.engine.code": engine_code,
        "aidev.run.id": run_id,
        "aidev.session.code": thread_id,
        "agent.info.id": str(agent_id) if agent_id is not None else "unknown",
        "agent.info.code": agent_code or "unknown",
        "agent.info.name": agent_name or "unknown",
        "agent.info.sdk_version": ADAPTER_SDK_VERSION,
        "agent.info.type": agent_type,
        "agent.info.service_catalogue": service_catalogue,
        "agent.info.updated_by": updated_by,
        "agent.info.agent_info": json.dumps(agent_info_summary, ensure_ascii=False),
        "agent.session.session_code": thread_id,
        "agent.session.executor": executor,
        "agent.session.start_time": start_time_str,
        "agent.session.start_time_unix_nano": start_time_unix_nano,
        "agent.session.caller_bk_app_code": caller_app_code,
        "agent.session.caller_bk_biz_env": "",
        "agent.session.caller_bk_biz_id": "",
        "agent.session.caller_executor": executor,
        "agent.session.caller_order_type": "",
        "gen_ai.conversation.id": thread_id or "",
    }
    if capture and user_input:
        cleaned_input = redact_sensitive_text(user_input)
        truncated_input, _, _ = truncate_tail(cleaned_input, DEFAULT_MAX_INPUT_LENGTH)
        execution_attrs["agent.session.input"] = truncated_input

    execution_span = tracer.start_span(
        AGENT_EXECUTION_SPAN_NAME,
        kind=SpanKind.SERVER,
        attributes=execution_attrs,
    )
    execution_ctx = set_span_in_context(execution_span)

    subject_attrs = build_subject_attributes(
        engine=engine_code,
        agent_code=agent_code or None,
        agent_id=agent_id,
        agent_name=agent_name,
        conversation_id=thread_id,
        username=executor or None,
    )
    invoke_attrs: dict[str, Any] = {
        **identity,
        **subject_attrs,
        "aidev.engine.code": engine_code,
        "aidev.run.id": run_id,
        "aidev.session.code": thread_id,
        "gen_ai.operation.name": "invoke_agent",
        "gen_ai.agent.version": ADAPTER_SDK_VERSION,
        "gen_ai.agent.description": agent_description,
        "chain.name": agent_name or agent_code or f"{engine_code}_agent",
        "chain.type": "workflow",
        "chain.is_top_level": True,
        "entity.path": "",
    }
    if capture and user_input:
        encoded_in, orig_len, truncated = encode_structured_json(
            [{"role": "user", "parts": [{"type": "text", "content": user_input}]}],
            DEFAULT_MAX_INPUT_LENGTH,
        )
        invoke_attrs["gen_ai.input.messages"] = encoded_in
        invoke_attrs["gen_ai.input.messages_original_length"] = orig_len
        invoke_attrs["gen_ai.input.messages_truncated"] = truncated

    invoke_span = tracer.start_span(
        _invoke_span_name(agent_code),
        context=execution_ctx,
        kind=SpanKind.INTERNAL,
        attributes=invoke_attrs,
    )
    invoke_sc = invoke_span.get_span_context()
    invoke_span_id = format_span_id(invoke_sc.span_id) if invoke_sc and invoke_sc.is_valid else ""

    turn_telemetry = TurnTelemetryState(
        engine=engine_code,
        run_id=run_id,
        thread_id=thread_id,
        trace_id=current_trace_id_hex(execution_ctx),
        subject_attrs=subject_attrs,
        trusted_tools=trusted_tools,
    )
    if invoke_span_id:
        turn_telemetry.set_conversation_root_span_id(invoke_span_id)

    invoke_ctx = attach_turn_telemetry(turn_telemetry, set_span_in_context(invoke_span, execution_ctx))
    token = otel_context.attach(invoke_ctx)
    handle = TurnSpanHandle(
        execution_span=execution_span,
        invoke_span=invoke_span,
        turn_telemetry=turn_telemetry,
    )
    try:
        yield handle
    finally:
        otel_context.detach(token)
        handle.finalize()
