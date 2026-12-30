"""单轮活跃执行上下文：管理可信主体、模型输出 tool_calls 与工具执行 ID 的精确关联。"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry import trace

from .genai_contract import DEFAULT_MAX_OUTPUT_LENGTH, METADATA_STRING_LIMIT

_TURN_TELEMETRY_KEY = otel_context.create_key("aidev_turn_telemetry")
_MAX_TRACKED_TOOL_CALLS = 512
_MAX_TRACKED_DEFINITIONS = 256
_MAX_ASSISTANT_TEXT_CHARS = DEFAULT_MAX_OUTPUT_LENGTH * 2


@dataclass(frozen=True)
class ModelToolCallRef:
    """模型输出的单条 tool_call 参考，仅用于同轮精确关联。"""

    call_id: str
    name: str | None = None
    description: str | None = None
    is_batch_wrapper: bool = False
    single_wrapped_name: str | None = None


@dataclass(frozen=True)
class ResolvedToolCall:
    """经过精确规则校验后的工具调用关联结果。"""

    call_id: str
    id_source: str  # "model_matched" | "model_alias_matched" | "execution_only" | "synthetic"
    model_name: str | None = None
    description: str | None = None
    parent_call_id: str | None = None


@dataclass(frozen=True)
class TrustedToolMeta:
    """来自可信配置或本地代理的工具扩展元信息，禁止按工具名猜测。"""

    tool_type: str | None = None  # "mcp" | "http_api"
    mcp_server_name: str | None = None
    mcp_transport: str | None = None
    tool_code: str | None = None
    description: str | None = None


class TurnTelemetryState:
    """绑定到单个活跃轮次（trace + run）的可信遥测状态。"""

    def __init__(
        self,
        *,
        engine: str,
        run_id: str = "",
        thread_id: str = "",
        trace_id: str = "",
        subject_attrs: dict[str, Any] | None = None,
        trusted_tools: dict[str, TrustedToolMeta] | None = None,
    ) -> None:
        self.engine = engine
        self.user_stop_requested = False
        self.run_id = run_id
        self.thread_id = thread_id
        self.trace_id = trace_id
        self.subject_attrs: dict[str, Any] = dict(subject_attrs or {})
        self.trusted_tools: dict[str, TrustedToolMeta] = dict(trusted_tools or {})
        self._dispatch_ns: int | None = None
        self._lock = threading.Lock()
        self._stream_ids: set[str] = set()
        self._active_stream_ids: dict[int, set[str]] = {}
        self._active_stream_collisions: dict[int, set[str]] = {}
        self._model_calls: dict[str, ModelToolCallRef] = {}
        self._model_call_collisions: set[str] = set()
        # 仅用于 OpenClaw 已验证的去连字符唯一回填别名；None 表示碰撞拒绝匹配。
        self._no_hyphen_aliases: dict[str, str | None] = {}
        self._feedback_ids: set[str] = set()
        self._tool_descriptions: dict[str, str] = {}
        self._ui_id_by_source: dict[str, str] = {}
        self._tool_call_index = 0
        self.conversation_root_span_id: str = ""
        self._total_input_tokens = 0
        self._total_output_tokens = 0
        self._total_tokens = 0
        self._assistant_text_parts: deque[str] = deque()
        self._assistant_text_chars = 0
        self._assistant_text_evicted_encoded_chars = 0
        self._assistant_text_evicted = False

    def mark_prompt_dispatch(self) -> None:
        if self.engine in ("openclaw", "opencode", "pi"):
            with self._lock:
                self._dispatch_ns = time.time_ns()

    def observe_model_request(self, parent: otel_context.Context, received_ns: int) -> None:
        # Only the first bound proxy ingress ends preparation, never a response or turn teardown.
        with self._lock:
            start = self._dispatch_ns
            if start is None or received_ns < start:
                return
            self._dispatch_ns = None
        protocol = "rpc" if self.engine == "pi" else "acp"
        span = trace.get_tracer(__name__).start_span(
            f"{self.engine}.{protocol}.prompt_to_first_model_request", context=parent, start_time=start
        )
        span.end(end_time=received_ns)

    def set_conversation_root_span_id(self, span_id: str) -> None:
        if isinstance(span_id, str) and len(span_id) == 16:
            with self._lock:
                self.conversation_root_span_id = span_id

    def record_token_usage(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        total_tokens: int = 0,
    ) -> None:
        with self._lock:
            if type(input_tokens) is int and input_tokens > 0:
                self._total_input_tokens += input_tokens
            if type(output_tokens) is int and output_tokens > 0:
                self._total_output_tokens += output_tokens
            if type(total_tokens) is int and total_tokens > 0:
                self._total_tokens += total_tokens
            elif (type(input_tokens) is int and input_tokens > 0) or (type(output_tokens) is int and output_tokens > 0):
                self._total_tokens += max(0, input_tokens if type(input_tokens) is int else 0) + max(
                    0, output_tokens if type(output_tokens) is int else 0
                )

    def token_totals(self) -> tuple[int, int, int]:
        with self._lock:
            return self._total_input_tokens, self._total_output_tokens, self._total_tokens

    def append_assistant_text(self, delta: str) -> None:
        if not isinstance(delta, str) or not delta:
            return
        with self._lock:
            self._assistant_text_parts.append(delta)
            self._assistant_text_chars += len(delta)
            overflow = self._assistant_text_chars - _MAX_ASSISTANT_TEXT_CHARS
            if overflow <= 0:
                return
            evicted_parts: list[str] = []
            while overflow > 0 and self._assistant_text_parts:
                head = self._assistant_text_parts[0]
                if len(head) <= overflow:
                    self._assistant_text_parts.popleft()
                    evicted_parts.append(head)
                    self._assistant_text_chars -= len(head)
                    overflow -= len(head)
                else:
                    evicted_parts.append(head[:overflow])
                    self._assistant_text_parts[0] = head[overflow:]
                    self._assistant_text_chars -= overflow
                    overflow = 0
            if evicted_parts:
                evicted_text = "".join(evicted_parts)
                self._assistant_text_evicted_encoded_chars += len(json.dumps(evicted_text, ensure_ascii=False)) - 2
                self._assistant_text_evicted = True

    def assistant_text(self) -> str:
        with self._lock:
            return "".join(self._assistant_text_parts)

    def assistant_text_tail(self) -> tuple[str, int, bool]:
        """返回 (保留的尾部文本, 已淘汰前缀的 JSON 编码长度增量, 是否发生过头部淘汰)。"""
        with self._lock:
            return (
                "".join(self._assistant_text_parts),
                self._assistant_text_evicted_encoded_chars,
                self._assistant_text_evicted,
            )

    def next_tool_call_index(self) -> int:
        with self._lock:
            self._tool_call_index += 1
            return self._tool_call_index

    def register_tool_definitions(self, descriptions: dict[str, str]) -> None:
        if not descriptions:
            return
        with self._lock:
            for name, desc in descriptions.items():
                if len(self._tool_descriptions) >= _MAX_TRACKED_DEFINITIONS:
                    break
                if isinstance(name, str) and name and isinstance(desc, str) and desc:
                    self._tool_descriptions[name] = desc

    def observe_stream_id(self, call_id: str, *, stream_key: int | None = None) -> None:
        """首个带 ID 的 SSE 帧转发前记录标识，按响应隔离临时状态，名称等分片只在聚合后使用。"""
        if not call_id or len(call_id) > METADATA_STRING_LIMIT:
            return
        with self._lock:
            if stream_key is None:
                # 兼容直接单元测试未传 stream_key 的路径。
                if call_id in self._stream_ids or call_id in self._model_calls:
                    self._model_call_collisions.add(call_id)
                elif len(self._stream_ids) < _MAX_TRACKED_TOOL_CALLS:
                    self._stream_ids.add(call_id)
                return
            ids = self._active_stream_ids.setdefault(stream_key, set())
            collisions = self._active_stream_collisions.setdefault(stream_key, set())
            if call_id in ids or call_id in self._model_calls or call_id in self._stream_ids:
                collisions.add(call_id)
            elif len(ids) < _MAX_TRACKED_TOOL_CALLS:
                ids.add(call_id)

    def invalidate_stream_id(self, call_id: str, *, stream_key: int | None = None) -> None:
        with self._lock:
            if stream_key is None:
                if call_id in self._stream_ids or call_id in self._model_calls:
                    self._model_call_collisions.add(call_id)
                return
            ids = self._active_stream_ids.get(stream_key)
            if (ids and call_id in ids) or call_id in self._model_calls:
                self._active_stream_collisions.setdefault(stream_key, set()).add(call_id)

    def discard_stream(self, stream_key: int) -> None:
        """撤销失败响应在流式阶段产生的临时 ID 与临时碰撞，避免污染同轮重试。"""
        with self._lock:
            self._active_stream_ids.pop(stream_key, None)
            self._active_stream_collisions.pop(stream_key, None)

    def commit_stream(self, stream_key: int, refs: list[ModelToolCallRef]) -> None:
        """提交成功响应的流式碰撞并注册最终工具调用引用，保留真实歧义。"""
        with self._lock:
            stream_collisions = self._active_stream_collisions.pop(stream_key, None)
            stream_ids = self._active_stream_ids.pop(stream_key, None) or set()
            if stream_collisions:
                self._model_call_collisions.update(stream_collisions)
            for call_id in stream_ids:
                if call_id in self._model_calls:
                    self._model_call_collisions.add(call_id)
            seen_ref_ids: set[str] = set()
            for ref in refs:
                if not ref.call_id:
                    continue
                if ref.call_id in self._model_calls or ref.call_id in seen_ref_ids:
                    self._model_call_collisions.add(ref.call_id)
                seen_ref_ids.add(ref.call_id)
            self._register_model_tool_calls_locked(refs)

    def register_model_tool_calls(self, refs: list[ModelToolCallRef]) -> None:
        if not refs:
            return
        with self._lock:
            self._register_model_tool_calls_locked(refs)

    def _register_model_tool_calls_locked(self, refs: list[ModelToolCallRef]) -> None:
        for ref in refs:
            if not ref.call_id or len(ref.call_id) > METADATA_STRING_LIMIT:
                continue
            if ref.call_id in self._model_calls:
                existing = self._model_calls[ref.call_id]
                if existing != ref:
                    self._model_call_collisions.add(ref.call_id)
                continue
            if len(self._model_calls) >= _MAX_TRACKED_TOOL_CALLS:
                break
            self._model_calls[ref.call_id] = ref
            alias = ref.call_id.replace("-", "")
            if alias:
                if alias not in self._no_hyphen_aliases:
                    self._no_hyphen_aliases[alias] = ref.call_id
                elif self._no_hyphen_aliases[alias] != ref.call_id:
                    self._no_hyphen_aliases[alias] = None

    def register_feedback_tool_ids(self, ids: set[str]) -> None:
        if not ids:
            return
        with self._lock:
            for item in ids:
                if len(self._feedback_ids) >= _MAX_TRACKED_TOOL_CALLS:
                    break
                if isinstance(item, str) and 0 < len(item) <= METADATA_STRING_LIMIT:
                    self._feedback_ids.add(item)

    def register_ui_mapping(self, source_id: str, ui_tool_call_id: str) -> None:
        if not source_id or not ui_tool_call_id:
            return
        with self._lock:
            if len(self._ui_id_by_source) < _MAX_TRACKED_TOOL_CALLS:
                self._ui_id_by_source[source_id] = ui_tool_call_id

    def ui_id_for(self, source_id: str) -> str | None:
        with self._lock:
            return self._ui_id_by_source.get(source_id)

    def has_feedback_id(self, call_id: str) -> bool:
        with self._lock:
            if call_id in self._feedback_ids:
                return True
            if self.engine == "openclaw":
                return call_id.replace("-", "") in self._feedback_ids
            return False

    def lookup_description(self, tool_name: str | None) -> str | None:
        if not tool_name:
            return None
        with self._lock:
            if desc := self._tool_descriptions.get(tool_name):
                return desc
        trusted = self.trusted_tools.get(tool_name)
        return trusted.description if trusted else None

    def lookup_trusted_tool(self, tool_name: str | None) -> TrustedToolMeta | None:
        if not tool_name:
            return None
        return self.trusted_tools.get(tool_name)

    def resolve_tool_call(
        self,
        source_id: str | None,
        *,
        is_synthetic: bool = False,
        explicit_parent_id: str | None = None,
    ) -> ResolvedToolCall:
        """按严格规则关联执行侧源 ID 与本轮模型输出 tool_calls[].id。"""
        if is_synthetic or not isinstance(source_id, str) or not source_id:
            return ResolvedToolCall(call_id="", id_source="synthetic", parent_call_id=explicit_parent_id)

        with self._lock:
            active_matches = sum(1 for ids in self._active_stream_ids.values() if source_id in ids)
            active_collided = any(source_id in cols for cols in self._active_stream_collisions.values())
            if source_id in self._model_call_collisions or active_collided or active_matches > 1:
                return ResolvedToolCall(
                    call_id=source_id, id_source="execution_only", parent_call_id=explicit_parent_id
                )
            # 1. 逐字精确匹配且无碰撞；若同时仍有其他活跃流持有同一 ID，则存在并发歧义，拒绝匹配
            if source_id in self._model_calls:
                if active_matches > 0:
                    return ResolvedToolCall(
                        call_id=source_id, id_source="execution_only", parent_call_id=explicit_parent_id
                    )
                ref = self._model_calls[source_id]
                matched_name = (
                    ref.single_wrapped_name if (self.engine == "hermes" and ref.is_batch_wrapper) else ref.name
                )
                desc = ref.description or (self._tool_descriptions.get(matched_name) if matched_name else None)
                return ResolvedToolCall(
                    call_id=ref.call_id,
                    id_source="model_matched",
                    model_name=matched_name,
                    description=desc,
                    parent_call_id=explicit_parent_id,
                )

            if source_id in self._stream_ids or active_matches == 1:
                return ResolvedToolCall(call_id=source_id, id_source="model_matched", parent_call_id=explicit_parent_id)

            # 2. 仅对已验证的 OpenClaw 无连字符回填路径执行唯一别名查找：
            #    要求源 ID 本身不含连字符、模型原始 ID 含连字符且无碰撞、无并发活跃冲突并有本轮回填证据佐证。
            if self.engine == "openclaw" and "-" not in source_id and source_id in self._feedback_ids:
                canonical = self._no_hyphen_aliases.get(source_id)
                if canonical and "-" in canonical and canonical not in self._model_call_collisions:
                    alias_active = any(
                        cid.replace("-", "") == source_id for ids in self._active_stream_ids.values() for cid in ids
                    )
                    alias_collided = any(
                        cid.replace("-", "") == source_id
                        for cols in self._active_stream_collisions.values()
                        for cid in cols
                    )
                    if not alias_active and not alias_collided:
                        ref = self._model_calls.get(canonical)
                        if ref is not None:
                            desc = ref.description or (self._tool_descriptions.get(ref.name) if ref.name else None)
                            return ResolvedToolCall(
                                call_id=ref.call_id,
                                id_source="model_alias_matched",
                                model_name=ref.name,
                                description=desc,
                                parent_call_id=explicit_parent_id,
                            )

        # 3. 未匹配到模型输出 ID：保留本地执行 ID 和明确来源，绝不杜撰模型 ID 或按顺序猜测
        return ResolvedToolCall(
            call_id=source_id,
            id_source="execution_only",
            parent_call_id=explicit_parent_id,
        )


def build_trusted_tools_from_snapshot(snapshot: Any) -> dict[str, TrustedToolMeta]:
    """从快照中经平台认证的 MCP 工具绑定构造可信元信息，禁止靠工具名猜测或跨越歧义碰撞。"""
    bindings = getattr(snapshot, "mcp_tool_bindings", None)
    if not isinstance(bindings, dict) or not bindings:
        return {}
    candidates: dict[str, tuple[str, str, TrustedToolMeta]] = {}
    ambiguous: set[str] = set()
    for server_code, info in bindings.items():
        if not isinstance(server_code, str) or not server_code or not isinstance(info, dict):
            continue
        transport = info.get("transport")
        transport_str = transport if isinstance(transport, str) and transport else "unknown"
        selected = info.get("selected_tools")
        if not isinstance(selected, (list, tuple)):
            continue
        meta = TrustedToolMeta(tool_type="mcp", mcp_server_name=server_code, mcp_transport=transport_str)
        for tool_name in selected:
            if not isinstance(tool_name, str) or not tool_name:
                continue
            identity = (server_code, tool_name)
            for lookup_key in (tool_name, f"{server_code}__{tool_name}"):
                if lookup_key in ambiguous:
                    continue
                existing = candidates.get(lookup_key)
                if existing is None:
                    candidates[lookup_key] = (server_code, tool_name, meta)
                elif (existing[0], existing[1]) != identity or existing[2] != meta:
                    # 统一拦截裸名与裸名、裸名与限定名、不同限定名之间的歧义碰撞，与配置顺序无关。
                    ambiguous.add(lookup_key)
                    candidates.pop(lookup_key, None)
    # 裸名无法证明调用来源，可能与框架内置工具同名。仍用裸名检测限定名碰撞。
    return {key: meta for key, (server, name, meta) in candidates.items() if key == f"{server}__{name}"}


def attach_turn_telemetry(
    state: TurnTelemetryState,
    base_context: otel_context.Context | None = None,
) -> otel_context.Context:
    ctx = base_context if base_context is not None else otel_context.get_current()
    return otel_context.set_value(_TURN_TELEMETRY_KEY, state, context=ctx)


def get_turn_telemetry(ctx: otel_context.Context | None = None) -> TurnTelemetryState | None:
    value = otel_context.get_value(_TURN_TELEMETRY_KEY, context=ctx)
    return value if isinstance(value, TurnTelemetryState) else None


def current_trace_id_hex(ctx: otel_context.Context | None = None) -> str:
    span = trace.get_current_span(ctx)
    sc = span.get_span_context() if span is not None else None
    if sc is not None and sc.is_valid:
        return trace.format_trace_id(sc.trace_id)
    return ""
