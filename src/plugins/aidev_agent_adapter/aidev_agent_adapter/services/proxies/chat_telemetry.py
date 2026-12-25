"""公共模型代理的零侵入请求/响应旁路解析器：兼容 JSON/SSE、跨块 UTF-8、尾帧 usage 与容错降级。"""

from __future__ import annotations

import codecs
import json
import time
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from ...telemetry.genai_contract import (
    DEFAULT_MAX_INPUT_LENGTH,
    DEFAULT_MAX_OUTPUT_LENGTH,
    DESCRIPTION_STRING_LIMIT,
    METADATA_STRING_LIMIT,
    PROVIDER_NAME,
    encode_structured_json,
    redact_sensitive_text,
    safe_error_type,
)
from ...telemetry.turn_context import ModelToolCallRef, TurnTelemetryState

_MAX_JSON_BODY_BYTES = 4 * 1024 * 1024
_MAX_SSE_LINE_CHARS = 256 * 1024
_MAX_SSE_EVENT_CHARS = 256 * 1024
_MAX_SSE_EVENT_LINES = 4096
_MAX_TOOL_NAME_CHARS = 256
_MAX_TOOL_CALL_ARGS_PROBE_CHARS = 32 * 1024
_MAX_TRACKED_CHOICES = 16
_MAX_CHOICE_INDEX_TRACKING = 4096
_MAX_TRACKED_TOOL_CALLS = 64


def _as_nonneg_int(value: Any) -> int | None:
    if type(value) is int and value >= 0:
        return value
    return None


def extract_usage_attributes(raw_usage: Any) -> dict[str, int]:
    """按原生 SDK 口径提取 token 用量：缺失不填 0，输入含缓存时不重复相加，推理不重复计入输出。"""
    if not isinstance(raw_usage, dict) or not raw_usage:
        return {}

    input_details = raw_usage.get("input_token_details") or raw_usage.get("prompt_tokens_details") or {}
    if not isinstance(input_details, dict):
        input_details = {}
    output_details = raw_usage.get("output_token_details") or raw_usage.get("completion_tokens_details") or {}
    if not isinstance(output_details, dict):
        output_details = {}

    raw_cache_write = (
        raw_usage.get("cache_creation_input_tokens")
        if "cache_creation_input_tokens" in raw_usage
        else input_details.get("cache_creation", input_details.get("cache_creation_input_tokens"))
    )
    raw_cache_read = (
        raw_usage.get("cache_read_input_tokens")
        if "cache_read_input_tokens" in raw_usage
        else input_details.get("cache_read", input_details.get("cached_tokens"))
    )
    has_provider_cache_fields = any(
        key in raw_usage for key in ("cache_creation_input_tokens", "cache_read_input_tokens")
    )
    has_cache_fields = has_provider_cache_fields or any(
        key in input_details for key in ("cache_read", "cached_tokens", "cache_creation", "cache_creation_input_tokens")
    )
    cache_read = _as_nonneg_int(raw_cache_read) or 0
    cache_write = _as_nonneg_int(raw_cache_write) or 0

    attrs: dict[str, int] = {}
    prompt_tokens = _as_nonneg_int(raw_usage.get("prompt_tokens"))
    input_tokens = _as_nonneg_int(raw_usage.get("input_tokens"))
    if prompt_tokens is not None:
        # OpenAI prompt_tokens 已包含缓存部分，不叠加 cache_read/cache_write。
        attrs["gen_ai.usage.input_tokens"] = prompt_tokens
    elif input_tokens is not None:
        if has_provider_cache_fields and not input_details:
            attrs["gen_ai.usage.input_tokens"] = input_tokens + cache_read + cache_write
        else:
            attrs["gen_ai.usage.input_tokens"] = input_tokens

    output_tokens = _as_nonneg_int(raw_usage.get("completion_tokens"))
    if output_tokens is None:
        output_tokens = _as_nonneg_int(raw_usage.get("output_tokens"))
    if output_tokens is not None:
        attrs["gen_ai.usage.output_tokens"] = output_tokens

    total_tokens = _as_nonneg_int(raw_usage.get("total_tokens"))
    if total_tokens is not None:
        attrs["gen_ai.usage.total_tokens"] = total_tokens
    elif "gen_ai.usage.input_tokens" in attrs and "gen_ai.usage.output_tokens" in attrs:
        attrs["gen_ai.usage.total_tokens"] = attrs["gen_ai.usage.input_tokens"] + attrs["gen_ai.usage.output_tokens"]

    if has_cache_fields:
        attrs["gen_ai.usage.cache_read.input_tokens"] = cache_read
        attrs["gen_ai.usage.cache_write.input_tokens"] = cache_write

    raw_reasoning = (
        output_details.get("reasoning")
        if "reasoning" in output_details
        else output_details.get("reasoning_tokens", raw_usage.get("reasoning_tokens"))
    )
    reasoning_tokens = _as_nonneg_int(raw_reasoning)
    if reasoning_tokens is not None:
        attrs["gen_ai.usage.reasoning.output_tokens"] = reasoning_tokens

    return attrs


def _openai_content_to_parts(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "content": content}] if content else []
    if not isinstance(content, list):
        return []
    parts: list[dict[str, Any]] = []
    for block in content:
        if isinstance(block, str):
            if block:
                parts.append({"type": "text", "content": block})
        elif isinstance(block, dict):
            btype = block.get("type")
            if btype == "text":
                text = block.get("text")
                if isinstance(text, str) and text:
                    parts.append({"type": "text", "content": text})
            elif btype == "image_url":
                url = (block.get("image_url") or {}).get("url") if isinstance(block.get("image_url"), dict) else ""
                if isinstance(url, str) and url:
                    parts.append({"type": "uri", "modality": "image", "uri": url})
            elif btype == "reasoning":
                reasoning = block.get("reasoning") or block.get("text")
                if isinstance(reasoning, str) and reasoning.strip():
                    parts.append({"type": "reasoning", "content": reasoning})
            else:
                parts.append({"type": "text", "content": json.dumps(block, ensure_ascii=False)})
    return parts


def _openai_message_to_parts_dict(message: dict[str, Any]) -> dict[str, Any]:
    raw_role = message.get("role")
    role = "system" if raw_role == "developer" else str(raw_role or "user")
    if role == "function":
        role = "tool"
    parts: list[dict[str, Any]] = []
    if role == "tool":
        call_id = str(message.get("tool_call_id") or "")
        raw_content = message.get("content")
        content_str = raw_content if isinstance(raw_content, str) else json.dumps(raw_content, ensure_ascii=False)
        parts.append({"type": "tool_call_response", "id": call_id, "response": content_str})
        return {"role": "tool", "parts": parts}

    reasoning = message.get("reasoning_content") or message.get("reasoning")
    if isinstance(reasoning, str) and reasoning.strip():
        parts.append({"type": "reasoning", "content": reasoning})
    parts.extend(_openai_content_to_parts(message.get("content")))

    tool_calls = message.get("tool_calls")
    if role == "assistant" and isinstance(tool_calls, list):
        for tc in tool_calls:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            args = fn.get("arguments")
            if isinstance(args, str):
                with suppress(ValueError, TypeError):
                    args = json.loads(args)
            part: dict[str, Any] = {
                "type": "tool_call",
                "id": str(tc.get("id") or ""),
                "name": str(fn.get("name") or tc.get("name") or ""),
            }
            if args is not None:
                part["arguments"] = args
            parts.append(part)
    return {"role": role, "parts": parts}


def _extract_reasoning_level(body: dict[str, Any]) -> str | None:
    effort = body.get("reasoning_effort")
    if isinstance(effort, str) and effort.strip():
        return effort.strip()
    reasoning = body.get("reasoning")
    if isinstance(reasoning, str) and reasoning.strip():
        return reasoning.strip()
    if isinstance(reasoning, dict):
        nested = reasoning.get("effort")
        if isinstance(nested, str) and nested.strip():
            return nested.strip()
    return None


@dataclass
class RequestTelemetry:
    attributes: dict[str, Any]
    stream: bool
    tool_descriptions: dict[str, str] = field(default_factory=dict)
    feedback_tool_ids: set[str] = field(default_factory=set)


def extract_request_telemetry(
    body: dict[str, Any],
    *,
    model: str,
    capture_content: bool = False,
    max_input_length: int = DEFAULT_MAX_INPUT_LENGTH,
) -> RequestTelemetry:
    """从最终发送给上游的 /v1/chat/completions 请求体提取标准 GenAI 请求属性。"""
    stream = bool(body.get("stream", False))
    attrs: dict[str, Any] = {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": PROVIDER_NAME,
        "gen_ai.request.model": model,
        "gen_ai.request.stream": stream,
    }
    temperature = body.get("temperature")
    if type(temperature) in (int, float):
        attrs["gen_ai.request.temperature"] = float(temperature)
    max_tokens = body.get("max_tokens")
    if max_tokens is None:
        max_tokens = body.get("max_completion_tokens")
    if type(max_tokens) is int and max_tokens > 0:
        attrs["gen_ai.request.max_tokens"] = max_tokens
    top_p = body.get("top_p")
    if type(top_p) in (int, float):
        attrs["gen_ai.request.top_p"] = float(top_p)
    reasoning_level = _extract_reasoning_level(body)
    attrs["gen_ai.request.reasoning.level"] = reasoning_level or ""

    tool_descriptions: dict[str, str] = {}
    tool_defs: list[dict[str, Any]] = []
    if capture_content:
        raw_tools = []
        if isinstance(body.get("tools"), list):
            raw_tools.extend(body["tools"])
        if isinstance(body.get("functions"), list):
            raw_tools.extend(body["functions"])
        for item in raw_tools:
            if not isinstance(item, dict):
                continue
            fn = item.get("function") if isinstance(item.get("function"), dict) else item
            name = fn.get("name")
            desc = fn.get("description")
            if isinstance(name, str) and name and isinstance(desc, str) and desc:
                tool_descriptions[name] = redact_sensitive_text(desc)[:DESCRIPTION_STRING_LIMIT]
            tool_defs.append(
                {
                    "type": "function",
                    "name": name,
                    "description": desc,
                    "parameters": fn.get("parameters"),
                }
            )
        if tool_defs:
            encoded_defs, _, _ = encode_structured_json(tool_defs, max_input_length)
            attrs["gen_ai.tool.definitions"] = encoded_defs

    feedback_ids: set[str] = set()
    messages = body.get("messages")
    if isinstance(messages, list):
        # 仅采集最近一条用户消息之后的回填证据，排除历史轮次。
        last_user_idx = -1
        for idx, msg in enumerate(messages):
            if isinstance(msg, dict) and msg.get("role") == "user":
                last_user_idx = idx
        for msg in messages[last_user_idx + 1 :]:
            if not isinstance(msg, dict):
                continue
            if msg.get("role") == "tool":
                tcid = msg.get("tool_call_id")
                if isinstance(tcid, str) and tcid:
                    feedback_ids.add(tcid)
            elif msg.get("role") == "assistant" and isinstance(msg.get("tool_calls"), list):
                for tc in msg["tool_calls"]:
                    if isinstance(tc, dict) and isinstance(tc.get("id"), str) and tc["id"]:
                        feedback_ids.add(tc["id"])

        if capture_content:
            parts_messages = [_openai_message_to_parts_dict(msg) for msg in messages if isinstance(msg, dict)]
            encoded_in, orig_len, truncated = encode_structured_json(parts_messages, max_input_length)
            attrs["gen_ai.input.messages"] = encoded_in
            attrs["llm.input_original_length"] = orig_len
            attrs["llm.input_truncated"] = truncated

    return RequestTelemetry(
        attributes=attrs,
        stream=stream,
        tool_descriptions=tool_descriptions,
        feedback_tool_ids=feedback_ids,
    )


@dataclass
class _ToolCallAcc:
    call_id: str = ""
    invalid_id: bool = False
    name_parts: list[str] = field(default_factory=list)
    name_chars: int = 0
    name_overflow: bool = False
    args_parts: list[str] = field(default_factory=list)
    args_chars: int = 0

    def append_name(self, fragment: str, *, is_stream_chunk: bool) -> bool:
        if not is_stream_chunk:
            if len(fragment) > _MAX_TOOL_NAME_CHARS:
                self.name_parts.clear()
                self.name_chars = 0
                self.name_overflow = True
                return False
            self.name_parts = [fragment]
            self.name_chars = len(fragment)
            self.name_overflow = False
            return True
        if self.name_overflow:
            return False
        if self.name_chars + len(fragment) > _MAX_TOOL_NAME_CHARS:
            self.name_parts.clear()
            self.name_chars = 0
            self.name_overflow = True
            return False
        self.name_parts.append(fragment)
        self.name_chars += len(fragment)
        return True

    def resolved_name(self) -> str:
        if self.name_overflow or not self.name_parts:
            return ""
        if len(self.name_parts) > 1:
            self.name_parts = ["".join(self.name_parts)]
        return self.name_parts[0]


@dataclass
class _ChoiceAcc:
    role: str = "assistant"
    text_parts: list[str] = field(default_factory=list)
    text_chars: int = 0
    reasoning_parts: list[str] = field(default_factory=list)
    reasoning_chars: int = 0
    finish_reason: str | None = None
    tool_calls: dict[int, _ToolCallAcc] = field(default_factory=dict)


def _inspect_wrapped_calls(raw_args: str) -> tuple[bool, str | None]:
    """检测 Hermes 包装器形态 arguments.calls；仅单子项时可读唯一内层名，多项绝不杜撰 ID。"""
    if not raw_args or '"calls"' not in raw_args:
        return False, None
    try:
        parsed = json.loads(raw_args)
    except (ValueError, TypeError):
        return False, None
    if not isinstance(parsed, dict):
        return False, None
    calls = parsed.get("calls")
    if not isinstance(calls, list) or not calls:
        return False, None
    if len(calls) == 1 and isinstance(calls[0], dict):
        inner_name = calls[0].get("name")
        if isinstance(inner_name, str) and inner_name.strip():
            return True, inner_name.strip()
    return True, None


class ChatResponseObserver:
    """对实际转发给下游的响应字节做有界旁路解析，任何解析失败仅降级可观测性。"""

    def __init__(
        self,
        *,
        stream_requested: bool,
        engine: str = "",
        turn_state: TurnTelemetryState | None = None,
        started_monotonic: float | None = None,
        capture_content: bool = False,
        max_output_length: int = DEFAULT_MAX_OUTPUT_LENGTH,
        tool_descriptions: dict[str, str] | None = None,
        expected_choices: int = 1,
    ) -> None:
        self.stream_requested = stream_requested
        self.engine = engine
        self._turn_state = turn_state
        self._probe_remaining = _MAX_TOOL_CALL_ARGS_PROBE_CHARS
        self.started_monotonic = time.monotonic() if started_monotonic is None else started_monotonic
        self.capture_content = capture_content
        self.max_output_length = max_output_length
        self.tool_descriptions = dict(tool_descriptions or {})
        self.expected_choices = expected_choices if type(expected_choices) is int and expected_choices > 0 else 1
        self.stream_key = id(self)

        self.status_code: int | None = None
        self.is_sse = stream_requested
        self.response_id: str | None = None
        self.response_model: str | None = None
        self.ttfc_seconds: float | None = None
        self.usage_attrs: dict[str, int] = {}
        self.embedded_error_type: str | None = None
        self.parse_degraded = False
        self.saw_done = False
        self.observed_stream_ids: set[str] = set()

        self._choices: dict[int, _ChoiceAcc] = {}
        self._seen_choice_indices: set[int] = set()
        self._finished_choice_indices: set[int] = set()
        self._choice_tracking_overflow = False
        self._utf8_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._line_parts: list[str] = []
        self._line_chars = 0
        self._skip_oversized_line = False
        self._skip_oversized_event = False
        self._sse_data_lines: list[str] = []
        self._sse_data_chars = 0
        self._json_buf = bytearray()
        self._json_overflow = False
        self._finished = False

    def on_headers(self, status_code: int, content_type: str | None) -> None:
        self.status_code = status_code
        ct = (content_type or "").lower()
        if "text/event-stream" in ct:
            self.is_sse = True
        elif "application/json" in ct:
            self.is_sse = False

    def feed(self, chunk: bytes) -> None:
        if not chunk or self._finished:
            return
        try:
            if self.is_sse:
                self._feed_sse(chunk)
            else:
                self._feed_json(chunk)
        except Exception:  # noqa: BLE001
            self.parse_degraded = True

    def _feed_json(self, chunk: bytes) -> None:
        if self._json_overflow:
            return
        if len(self._json_buf) + len(chunk) > _MAX_JSON_BODY_BYTES:
            self._json_overflow = True
            self._json_buf.clear()
            return
        self._json_buf.extend(chunk)

    def _feed_sse(self, chunk: bytes) -> None:
        text = self._utf8_decoder.decode(chunk, final=False)
        if not text:
            return
        self._consume_sse_text(text)

    def _consume_sse_text(self, text: str) -> None:
        start = 0
        length = len(text)
        while start < length:
            nl = text.find("\n", start)
            if nl == -1:
                segment = text[start:]
                if not self._skip_oversized_line:
                    if self._line_chars + len(segment) > _MAX_SSE_LINE_CHARS:
                        self._line_parts.clear()
                        self._line_chars = 0
                        self._skip_oversized_line = True
                        self._skip_oversized_event = True
                        self._sse_data_lines.clear()
                        self._sse_data_chars = 0
                        self.parse_degraded = True
                    elif segment:
                        self._line_parts.append(segment)
                        self._line_chars += len(segment)
                return

            segment = text[start:nl]
            start = nl + 1
            if self._skip_oversized_line:
                self._skip_oversized_line = False
                self._line_parts.clear()
                self._line_chars = 0
                continue
            if self._line_chars + len(segment) > _MAX_SSE_LINE_CHARS:
                self._line_parts.clear()
                self._line_chars = 0
                self._skip_oversized_event = True
                self._sse_data_lines.clear()
                self._sse_data_chars = 0
                self.parse_degraded = True
                continue
            if self._line_parts:
                if segment:
                    self._line_parts.append(segment)
                line = "".join(self._line_parts)
                self._line_parts.clear()
                self._line_chars = 0
            else:
                line = segment
            self._process_sse_line(line.rstrip("\r"))

    def _process_sse_line(self, line: str) -> None:
        if line == "":
            if self._skip_oversized_event:
                self._skip_oversized_event = False
                self._sse_data_lines.clear()
                self._sse_data_chars = 0
                return
            self._flush_sse_event()
            return
        if self._skip_oversized_event:
            return
        if line.startswith(":"):
            # SSE 心跳注释行，不触发 TTFC。
            return
        if line.startswith("data:"):
            payload = line[5:]
            if payload.startswith(" "):
                payload = payload[1:]
            added_chars = len(payload) + 1
            if (
                len(self._sse_data_lines) >= _MAX_SSE_EVENT_LINES
                or self._sse_data_chars + added_chars > _MAX_SSE_EVENT_CHARS
            ):
                self._sse_data_lines.clear()
                self._sse_data_chars = 0
                self._skip_oversized_event = True
                self.parse_degraded = True
                return
            self._sse_data_lines.append(payload)
            self._sse_data_chars += added_chars

    def _flush_sse_event(self) -> None:
        if not self._sse_data_lines:
            return
        payload = "\n".join(self._sse_data_lines).strip()
        self._sse_data_lines.clear()
        self._sse_data_chars = 0
        if not payload:
            return
        if payload == "[DONE]":
            self.saw_done = True
            return
        try:
            frame = json.loads(payload)
        except (ValueError, TypeError):
            self.parse_degraded = True
            return
        if isinstance(frame, dict):
            self._apply_frame(frame, is_stream_chunk=True)

    def _record_ttfc_if_needed(self) -> None:
        if self.is_sse and self.ttfc_seconds is None:
            self.ttfc_seconds = max(0.0, time.monotonic() - self.started_monotonic)

    def _ensure_choice(self, index: int) -> _ChoiceAcc | None:
        if index not in self._choices:
            if len(self._choices) >= _MAX_TRACKED_CHOICES:
                return None
            self._choices[index] = _ChoiceAcc()
        return self._choices[index]

    def _append_bounded(self, parts: list[str], current_chars: int, value: str, limit: int) -> int:
        if not value or current_chars >= limit:
            return current_chars
        remaining = limit - current_chars
        piece = value[:remaining]
        parts.append(piece)
        return current_chars + len(piece)

    def _apply_frame(self, frame: dict[str, Any], *, is_stream_chunk: bool) -> None:
        if isinstance(frame.get("error"), dict):
            err = frame["error"]
            err_kind = err.get("type") or err.get("code") or "UpstreamEmbeddedError"
            self.embedded_error_type = safe_error_type(str(err_kind), default="UpstreamEmbeddedError")
            return

        if isinstance(frame.get("id"), str) and frame["id"]:
            self.response_id = frame["id"]
        if isinstance(frame.get("model"), str) and frame["model"]:
            self.response_model = frame["model"]

        if isinstance(frame.get("usage"), dict) and frame["usage"]:
            extracted = extract_usage_attributes(frame["usage"])
            if extracted:
                self.usage_attrs = extracted
                if is_stream_chunk:
                    self._record_ttfc_if_needed()

        choices = frame.get("choices")
        if not isinstance(choices, list):
            return
        for pos, choice in enumerate(choices):
            if not isinstance(choice, dict):
                continue
            raw_idx = choice.get("index")
            idx = raw_idx if type(raw_idx) is int and raw_idx >= 0 else pos
            if idx not in self._seen_choice_indices:
                if len(self._seen_choice_indices) < _MAX_CHOICE_INDEX_TRACKING:
                    self._seen_choice_indices.add(idx)
                else:
                    self._choice_tracking_overflow = True

            finish_reason = choice.get("finish_reason")
            if isinstance(finish_reason, str) and finish_reason:
                if idx in self._seen_choice_indices:
                    self._finished_choice_indices.add(idx)
                if is_stream_chunk:
                    self._record_ttfc_if_needed()

            acc = self._ensure_choice(idx)
            if acc is None:
                continue

            if isinstance(finish_reason, str) and finish_reason:
                acc.finish_reason = finish_reason

            payload = choice.get("delta") if is_stream_chunk else choice.get("message")
            if not isinstance(payload, dict):
                payload = choice.get("message") if is_stream_chunk else choice.get("delta")
            if not isinstance(payload, dict):
                continue

            role = payload.get("role")
            if isinstance(role, str) and role:
                acc.role = role

            content = payload.get("content")
            if isinstance(content, str) and content:
                if is_stream_chunk:
                    self._record_ttfc_if_needed()
                if self.capture_content:
                    acc.text_chars = self._append_bounded(
                        acc.text_parts, acc.text_chars, content, self.max_output_length * 2
                    )
            elif isinstance(content, list) and content:
                if is_stream_chunk:
                    self._record_ttfc_if_needed()
                if self.capture_content:
                    for part in _openai_content_to_parts(content):
                        text = part.get("content")
                        if isinstance(text, str) and text:
                            acc.text_chars = self._append_bounded(
                                acc.text_parts, acc.text_chars, text, self.max_output_length * 2
                            )

            reasoning = payload.get("reasoning_content") or payload.get("reasoning")
            if isinstance(reasoning, str) and reasoning:
                if is_stream_chunk:
                    self._record_ttfc_if_needed()
                if self.capture_content:
                    acc.reasoning_chars = self._append_bounded(
                        acc.reasoning_parts, acc.reasoning_chars, reasoning, self.max_output_length * 2
                    )

            tool_calls = payload.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc_pos, tc in enumerate(tool_calls):
                    if not isinstance(tc, dict):
                        continue
                    if is_stream_chunk:
                        self._record_ttfc_if_needed()
                    raw_tc_idx = tc.get("index")
                    tc_idx = raw_tc_idx if type(raw_tc_idx) is int and raw_tc_idx >= 0 else tc_pos
                    if tc_idx not in acc.tool_calls:
                        if len(acc.tool_calls) >= _MAX_TRACKED_TOOL_CALLS:
                            continue
                        acc.tool_calls[tc_idx] = _ToolCallAcc()
                    tc_acc = acc.tool_calls[tc_idx]
                    tc_id = tc.get("id")
                    if isinstance(tc_id, str) and tc_id and not tc_acc.invalid_id:
                        if len(tc_id) > METADATA_STRING_LIMIT or (tc_acc.call_id and tc_id != tc_acc.call_id):
                            if tc_acc.call_id and self._turn_state is not None:
                                self._turn_state.invalidate_stream_id(tc_acc.call_id, stream_key=self.stream_key)
                            tc_acc.invalid_id = True
                            tc_acc.call_id = ""
                            self.parse_degraded = True
                        elif not tc_acc.call_id:
                            tc_acc.call_id = tc_id
                            if is_stream_chunk and self._turn_state is not None and self.status_code == 200:
                                self._turn_state.observe_stream_id(tc_id, stream_key=self.stream_key)
                                self.observed_stream_ids.add(tc_id)
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                    fn_name = fn.get("name") or tc.get("name")
                    if (
                        isinstance(fn_name, str)
                        and fn_name
                        and not tc_acc.append_name(fn_name, is_stream_chunk=is_stream_chunk)
                    ):
                        self.parse_degraded = True
                    fn_args = fn.get("arguments")
                    if not self.capture_content and (self.engine != "hermes" or not self._probe_remaining):
                        continue
                    if isinstance(fn_args, dict):
                        fn_args = json.dumps(fn_args, ensure_ascii=False)
                    if isinstance(fn_args, str) and fn_args:
                        before = tc_acc.args_chars
                        limit = self.max_output_length * 2 if self.capture_content else before + self._probe_remaining
                        tc_acc.args_chars = self._append_bounded(tc_acc.args_parts, before, fn_args, limit)
                        if not self.capture_content:
                            self._probe_remaining -= tc_acc.args_chars - before

    def finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        try:
            if self.is_sse:
                tail = self._utf8_decoder.decode(b"", final=True)
                if tail:
                    self._consume_sse_text(tail)
                if self._line_parts and not self._skip_oversized_line:
                    self._process_sse_line("".join(self._line_parts).rstrip("\r"))
                    self._line_parts.clear()
                    self._line_chars = 0
                if not self._skip_oversized_event:
                    self._flush_sse_event()
            elif self._json_buf and not self._json_overflow:
                parsed = json.loads(self._json_buf.decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    self._apply_frame(parsed, is_stream_chunk=False)
        except Exception:  # noqa: BLE001
            self.parse_degraded = True
        finally:
            self._json_buf.clear()

    @property
    def completed_normally(self) -> bool:
        if self.embedded_error_type is not None:
            return False
        if self.saw_done:
            return True
        if self._choice_tracking_overflow:
            return False
        return (
            len(self._seen_choice_indices) >= self.expected_choices
            and bool(self._seen_choice_indices)
            and self._seen_choice_indices.issubset(self._finished_choice_indices)
        )

    def token_usage(self) -> tuple[int, int, int]:
        return (
            int(self.usage_attrs.get("gen_ai.usage.input_tokens", 0)),
            int(self.usage_attrs.get("gen_ai.usage.output_tokens", 0)),
            int(self.usage_attrs.get("gen_ai.usage.total_tokens", 0)),
        )

    def build_model_tool_call_refs(self) -> list[ModelToolCallRef]:
        refs: list[ModelToolCallRef] = []
        allow_hermes_wrapper = self.engine == "hermes"
        for idx in sorted(self._choices):
            acc = self._choices[idx]
            for tc_idx in sorted(acc.tool_calls):
                tc = acc.tool_calls[tc_idx]
                if not tc.call_id:
                    continue
                tc_name = tc.resolved_name() or None
                is_batch = False
                single_name = None
                if allow_hermes_wrapper:
                    raw_args = "".join(tc.args_parts)
                    is_batch, single_name = _inspect_wrapped_calls(raw_args)
                effective_name = single_name if is_batch and single_name else tc_name
                desc = self.tool_descriptions.get(effective_name) if (self.capture_content and effective_name) else None
                refs.append(
                    ModelToolCallRef(
                        call_id=tc.call_id,
                        name=tc_name,
                        description=desc,
                        is_batch_wrapper=is_batch,
                        single_wrapped_name=single_name,
                    )
                )
        return refs

    def build_response_attributes(self, *, failed: bool = False, error_type: str | None = None) -> dict[str, Any]:
        self.finish()
        attrs: dict[str, Any] = {}
        if self.response_id:
            attrs["gen_ai.response.id"] = self.response_id
        if self.response_model:
            attrs["gen_ai.response.model"] = self.response_model

        if self.is_sse:
            attrs["gen_ai.request.stream"] = True
            if self.ttfc_seconds is not None:
                attrs["gen_ai.response.time_to_first_chunk"] = self.ttfc_seconds
        else:
            attrs["gen_ai.request.stream"] = False
            attrs["gen_ai.response.time_to_first_chunk"] = ""

        finish_reasons = tuple(
            self._choices[idx].finish_reason for idx in sorted(self._choices) if self._choices[idx].finish_reason
        )
        if finish_reasons:
            attrs["gen_ai.response.finish_reasons"] = finish_reasons

        attrs.update(self.usage_attrs)

        if self.capture_content and self._choices:
            output_messages: list[dict[str, Any]] = []
            for idx in sorted(self._choices):
                acc = self._choices[idx]
                parts: list[dict[str, Any]] = []
                reasoning_text = "".join(acc.reasoning_parts)
                if reasoning_text.strip():
                    parts.append({"type": "reasoning", "content": reasoning_text})
                text = "".join(acc.text_parts)
                if text:
                    parts.append({"type": "text", "content": text})
                for tc_idx in sorted(acc.tool_calls):
                    tc = acc.tool_calls[tc_idx]
                    raw_args = "".join(tc.args_parts)
                    parsed_args: Any = raw_args
                    if raw_args:
                        with suppress(ValueError, TypeError):
                            parsed_args = json.loads(raw_args)
                    tc_part: dict[str, Any] = {"type": "tool_call", "id": tc.call_id, "name": tc.resolved_name()}
                    if raw_args:
                        tc_part["arguments"] = parsed_args
                    parts.append(tc_part)
                output_messages.append({"role": acc.role, "parts": parts})
            encoded_out, orig_len, truncated = encode_structured_json(output_messages, self.max_output_length)
            attrs["gen_ai.output.messages"] = encoded_out
            attrs["llm.output_original_length"] = orig_len
            attrs["llm.output_truncated"] = truncated

        effective_failed = failed or self.embedded_error_type is not None
        attrs["gen_ai.response.status"] = "failed" if effective_failed else "completed"
        if effective_failed:
            attrs["error.type"] = safe_error_type(error_type or self.embedded_error_type, default="UpstreamError")
        return attrs
