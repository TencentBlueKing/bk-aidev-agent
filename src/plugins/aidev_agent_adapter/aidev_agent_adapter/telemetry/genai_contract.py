"""第三方智能体统一 GenAI OpenTelemetry 契约、脱敏裁剪与按目标内容权限控制。"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from opentelemetry.sdk.resources import Resource

AGENT_EXECUTION_SPAN_NAME = "agent.execution"
INVOKE_AGENT_SPAN_PREFIX = "invoke_agent"
CHAT_SPAN_NAME = "chat_model.generate"
TOOL_SPAN_NAME = "tool.execution"
PROVIDER_NAME = "bkaidev"

STANDARD_SPAN_OPERATIONS: dict[str, str] = {
    CHAT_SPAN_NAME: "chat",
    TOOL_SPAN_NAME: "execute_tool",
}
STANDARD_ENGINE_SPANS = frozenset({AGENT_EXECUTION_SPAN_NAME, *STANDARD_SPAN_OPERATIONS})


def is_invoke_agent_span_name(span_name: str) -> bool:
    return span_name == INVOKE_AGENT_SPAN_PREFIX or (
        span_name.startswith(f"{INVOKE_AGENT_SPAN_PREFIX} ") and len(span_name) > len(INVOKE_AGENT_SPAN_PREFIX) + 1
    )


ENGINE_SERVICE_NAMES: dict[str, str] = {
    "openclaw": "openclaw-gateway",
    "hermes": "hermes-agent",
    "opencode": "opencode",
    "pi": "pi-agent",
}

ENGINE_RESOURCES: dict[str, Resource] = {
    engine: Resource.create({"service.name": service_name}) for engine, service_name in ENGINE_SERVICE_NAMES.items()
}

EXPORT_STATUS_KEY = "aidev.otel.export.status"
MODEL_PROXY_SCOPE_NAME = "aidev_agent_adapter.model_proxy"
CONTENT_ATTRIBUTE_KEYS = frozenset(
    {
        "agent.error_message",
        "agent.session.input",
        "gen_ai.input.messages",
        "gen_ai.output.messages",
        "gen_ai.tool.definitions",
        "gen_ai.tool.description",
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.call.result",
        "tool.input",
        "llm.input",
        "llm.output",
    }
)
INPUT_CONTENT_KEYS = frozenset(
    {
        "agent.session.input",
        "gen_ai.input.messages",
        "gen_ai.tool.definitions",
        "gen_ai.tool.call.arguments",
        "tool.input",
        "llm.input",
    }
)

STANDARD_ENGINE_METADATA_KEYS = frozenset(
    {
        "agent.conversation_root_span_id",
        "agent.end_time",
        "agent.end_time_unix_nano",
        "agent.info.agent_info",
        "agent.info.code",
        "agent.info.id",
        "agent.info.name",
        "agent.info.sdk_version",
        "agent.info.service_catalogue",
        "agent.info.type",
        "agent.info.updated_by",
        "agent.session.caller_bk_app_code",
        "agent.session.caller_bk_biz_env",
        "agent.session.caller_bk_biz_id",
        "agent.session.caller_executor",
        "agent.session.caller_order_type",
        "agent.session.executor",
        "agent.session.session_code",
        "agent.session.start_time",
        "agent.session.start_time_unix_nano",
        "agent.session.total_input_tokens",
        "agent.session.total_output_tokens",
        "agent.session.total_tokens",
        "agent.status",
        "aidev.agent.code",
        "aidev.config.prompt_matched",
        "aidev.engine_code",
        "aidev.engine_version",
        "aidev.run.id",
        "aidev.run.outcome",
        "aidev.sandbox.id",
        "aidev.session.code",
        "aidev.telemetry.source",
        "aidev.tool.call_id.parent",
        "aidev.tool.call_id.source",
        "aidev.tool.call_id.ui",
        "aidev.tool.kind",
        "aidev.tool.result.partial",
        "aidev.username",
        "chain.is_top_level",
        "chain.name",
        "chain.type",
        "entity.path",
        "error.type",
        "gen_ai.agent.description",
        "gen_ai.agent.id",
        "gen_ai.agent.name",
        "gen_ai.agent.version",
        "gen_ai.conversation.id",
        "gen_ai.input.messages_original_length",
        "gen_ai.input.messages_truncated",
        "gen_ai.operation.name",
        "gen_ai.output.messages_original_length",
        "gen_ai.output.messages_truncated",
        "gen_ai.provider.name",
        "gen_ai.request.max_tokens",
        "gen_ai.request.model",
        "gen_ai.request.reasoning.level",
        "gen_ai.request.stream",
        "gen_ai.request.temperature",
        "gen_ai.request.top_p",
        "gen_ai.response.finish_reasons",
        "gen_ai.response.id",
        "gen_ai.response.model",
        "gen_ai.response.status",
        "gen_ai.response.time_to_first_chunk",
        "gen_ai.tool.call.id",
        "gen_ai.tool.name",
        "gen_ai.tool.type",
        "gen_ai.usage.cache_read.input_tokens",
        "gen_ai.usage.cache_write.input_tokens",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.usage.reasoning.output_tokens",
        "gen_ai.usage.total_tokens",
        "http.response.status_code",
        "llm.input_original_length",
        "llm.input_truncated",
        "llm.output_original_length",
        "llm.output_truncated",
        "mcp.method.name",
        "mcp.server.name",
        "mcp.transport",
        "tool.call_index",
        "tool.code",
        "tool.name",
        "tool.type",
        "user.id",
        "user.name",
        EXPORT_STATUS_KEY,
    }
)

_PRIORITY_KEYS = (
    "gen_ai.operation.name",
    "gen_ai.provider.name",
    "aidev.engine_code",
    "aidev.engine_version",
    "aidev.sandbox.id",
    "aidev.run.id",
    "aidev.run.outcome",
    "agent.conversation_root_span_id",
    "agent.info.id",
    "agent.info.code",
    "agent.info.name",
    "agent.info.sdk_version",
    "agent.info.type",
    "agent.info.service_catalogue",
    "agent.info.updated_by",
    "agent.info.agent_info",
    "agent.session.session_code",
    "agent.session.executor",
    "agent.session.start_time",
    "agent.session.start_time_unix_nano",
    "agent.session.caller_bk_app_code",
    "agent.session.caller_bk_biz_env",
    "agent.session.caller_bk_biz_id",
    "agent.session.caller_executor",
    "agent.session.caller_order_type",
    "agent.session.total_input_tokens",
    "agent.session.total_output_tokens",
    "agent.session.total_tokens",
    "agent.end_time",
    "agent.end_time_unix_nano",
    "agent.status",
    "agent.error_message",
    "chain.name",
    "chain.type",
    "chain.is_top_level",
    "entity.path",
    "gen_ai.agent.id",
    "gen_ai.agent.name",
    "gen_ai.agent.version",
    "gen_ai.agent.description",
    "gen_ai.conversation.id",
    "user.id",
    "user.name",
    "gen_ai.request.model",
    "gen_ai.request.stream",
    "gen_ai.request.reasoning.level",
    "gen_ai.response.id",
    "gen_ai.response.model",
    "gen_ai.response.status",
    "gen_ai.response.time_to_first_chunk",
    "gen_ai.response.finish_reasons",
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "gen_ai.usage.total_tokens",
    "gen_ai.usage.cache_read.input_tokens",
    "gen_ai.usage.cache_write.input_tokens",
    "gen_ai.usage.reasoning.output_tokens",
    "gen_ai.tool.name",
    "gen_ai.tool.type",
    "gen_ai.tool.call.id",
    "aidev.tool.call_id.source",
    "aidev.tool.call_id.parent",
    "aidev.tool.call_id.ui",
    "aidev.tool.kind",
    "tool.name",
    "tool.call_index",
    "tool.type",
    "tool.code",
    "mcp.method.name",
    "mcp.server.name",
    "mcp.transport",
    "error.type",
    "http.response.status_code",
    EXPORT_STATUS_KEY,
)
_PRIORITY_RANK = {key: index for index, key in enumerate(_PRIORITY_KEYS)}

_BOOL_KEYS = frozenset(
    {
        "aidev.config.prompt_matched",
        "aidev.sandbox.agent_volume.read_only",
        "aidev.skill.visible",
        "aidev.tool.result.partial",
        "chain.is_top_level",
        "gen_ai.input.messages_truncated",
        "gen_ai.output.messages_truncated",
        "gen_ai.request.stream",
        "llm.input_truncated",
        "llm.output_truncated",
    }
)
_INT_KEYS = frozenset(
    {
        "agent.end_time_unix_nano",
        "agent.session.start_time_unix_nano",
        "agent.session.total_input_tokens",
        "agent.session.total_output_tokens",
        "agent.session.total_tokens",
        "aidev.config.generation",
        "aidev.skill.checks",
        "gen_ai.input.messages_original_length",
        "gen_ai.output.messages_original_length",
        "gen_ai.request.max_tokens",
        "gen_ai.usage.cache_read.input_tokens",
        "gen_ai.usage.cache_write.input_tokens",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.usage.reasoning.output_tokens",
        "gen_ai.usage.total_tokens",
        "http.response.status_code",
        "llm.input_original_length",
        "llm.output_original_length",
        "tool.call_index",
    }
)
_NUMERIC_KEYS = frozenset({"gen_ai.request.temperature", "gen_ai.request.top_p"})
_STRING_ARRAY_KEYS = frozenset({"gen_ai.response.finish_reasons"})
_RESPONSE_STATUSES = frozenset({"completed", "failed"})

DEFAULT_MAX_INPUT_LENGTH = 81920
DEFAULT_MAX_OUTPUT_LENGTH = 20480
METADATA_STRING_LIMIT = 256
DESCRIPTION_STRING_LIMIT = 1024
MAX_SPAN_ATTRIBUTES = 64
MAX_SPAN_ATTRIBUTE_BYTES = 256 * 1024
MAX_FINISH_REASONS = 16
MAX_FINISH_REASON_LENGTH = 64
_SAFE_ERROR_TYPE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

_SENSITIVE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(Basic\s+)[A-Za-z0-9+/=]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[REDACTED]"),
    (
        re.compile(
            r'(?i)(["\']?(?:access_token|bk_app_secret|api_key|apikey|x-bk-token|x-api-key|authorization|cookie|set-cookie|password|secret)["\']?\s*[:=]\s*["\']?)([^"\'\s,;}{]+)'
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]+ PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]+ PRIVATE KEY-----"),
        "[REDACTED_PRIVATE_KEY]",
    ),
)


@dataclass(frozen=True)
class ContentCapturePolicy:
    """按导出目标独立控制的内容采集策略，默认关闭。"""

    enabled: bool = False
    max_input_length: int = DEFAULT_MAX_INPUT_LENGTH
    max_output_length: int = DEFAULT_MAX_OUTPUT_LENGTH


def capture_content_enabled() -> bool:
    """全局内容采集采集开关，仅在显式开启时允许采集内容到内存态 Span。"""
    return os.environ.get("AIDEV_OTEL_CAPTURE_CONTENT", "").strip().lower() in {"1", "true", "yes", "on"}


def safe_error_type(value: str | BaseException | None, default: str = "_OTHER") -> str:
    """输出受控的短错误类型名，禁止携带原始异常详情或敏感正文。"""
    if isinstance(value, BaseException):
        candidate = type(value).__name__
    elif isinstance(value, str):
        candidate = value.strip()
    else:
        candidate = ""
    return candidate if _SAFE_ERROR_TYPE_RE.fullmatch(candidate) else default


_SECRET_KEY = re.compile(
    r"(?i)^(?:access_token|bk_app_secret|api_key|apikey|x-bk-token|x-api-key|authorization|cookie|set-cookie|password|secret)$"
)


def _sanitize_value(value: Any, depth: int = 0) -> Any:
    """在编码和裁剪前逐层处理消息、工具响应及其内嵌的 JSON 字符串。"""
    if depth > 16:
        return "[REDACTED]"
    if isinstance(value, dict):
        return {
            k: "[REDACTED]" if _SECRET_KEY.fullmatch(str(k)) else _sanitize_value(v, depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, (tuple, list)):
        return [_sanitize_value(item, depth + 1) for item in value]
    if not isinstance(value, str):
        return value
    if value.lstrip().startswith(("{", "[", '"')):
        try:
            decoded = json.loads(value)
        except (ValueError, RecursionError):
            pass
        else:
            return json.dumps(_sanitize_value(decoded, depth + 1), ensure_ascii=False)
    return _redact_plain(value)


def redact_sensitive_text(text: str) -> str:
    return _sanitize_value(text)


def _redact_plain(text: str) -> str:
    """在内容进入 Span 属性前源头脱敏凭据、鉴权头、Cookie 与私钥。"""
    cleaned = text
    for pattern, replacement in _SENSITIVE_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def truncate_tail(text: str, max_length: int) -> tuple[str, int, bool]:
    """按原生 SDK 口径保留尾部字符，并返回 (截断值, 原长度, 是否截断)。"""
    limit = max(1, max_length)
    original_length = len(text)
    if original_length <= limit:
        return text, original_length, False
    return text[-limit:], original_length, True


def _truncate_part_content(part: dict[str, Any], budget: int) -> dict[str, Any]:
    copied = dict(part)
    for field_name in ("content", "response"):
        raw = copied.get(field_name)
        if isinstance(raw, str) and len(raw) > budget:
            copied[field_name] = raw[-max(1, budget) :]
    if "arguments" in copied:
        args_val = copied["arguments"]
        if isinstance(args_val, str) and len(args_val) > budget:
            copied["arguments"] = args_val[-max(1, budget) :]
        elif not isinstance(args_val, str):
            serialized = json.dumps(args_val, ensure_ascii=False)
            if len(serialized) > budget:
                copied["arguments"] = serialized[-max(1, budget) :]
    return copied


def encode_structured_json(items: list[dict[str, Any]], max_length: int) -> tuple[str, int, bool]:
    """结构化列表按 SDK 口径裁剪后再编码，确保产物始终为合法 JSON，不直接腰斩 JSON 字符串。"""
    limit = max(32, max_length)
    items = _sanitize_value(items)
    sanitized_json = json.dumps(items, ensure_ascii=False)
    original_length = len(sanitized_json)
    if original_length <= limit:
        return sanitized_json, original_length, False

    # 从尾部保留尽可能多的完整条目；单条仍超长时裁剪其文本字段再编码。
    kept: list[dict[str, Any]] = []
    for entry in reversed(items):
        candidate_list = [entry, *kept]
        rendered = json.dumps(candidate_list, ensure_ascii=False)
        if len(rendered) <= limit:
            kept = candidate_list
            continue
        if not kept:
            shrunk_limit = limit
            while shrunk_limit >= 112:
                shrunk = _shrink_entry(entry, shrunk_limit)
                rendered_single = json.dumps([shrunk], ensure_ascii=False)
                if len(rendered_single) <= limit:
                    return rendered_single, original_length, True
                shrunk_limit = (shrunk_limit - 96) // 2 + 96
            return "[]", original_length, True
        break
    return json.dumps(kept, ensure_ascii=False), original_length, True


def _shrink_entry(entry: dict[str, Any], limit: int) -> dict[str, Any]:
    copied = dict(entry)
    budget = max(16, limit - 96)
    if isinstance(copied.get("parts"), list):
        parts = copied["parts"]
        per_part = max(16, budget // max(1, len(parts)))
        copied["parts"] = [
            _truncate_part_content(part, per_part) if isinstance(part, dict) else part for part in parts[-8:]
        ]
    for field_name in ("description", "content"):
        raw = copied.get(field_name)
        if isinstance(raw, str) and len(raw) > budget:
            copied[field_name] = raw[-budget:]
    if "parameters" in copied:
        rendered = json.dumps(copied["parameters"], ensure_ascii=False)
        if len(rendered) > budget:
            copied.pop("parameters", None)
    return copied


def encode_tool_payload(value: Any, max_length: int) -> str:
    """将工具参数或结果安全转为受限长度字符串并源头脱敏。"""
    if isinstance(value, str):
        raw = value
    else:
        try:
            raw = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            raw = str(value)
    cleaned = redact_sensitive_text(raw)
    truncated, _, _ = truncate_tail(cleaned, max_length)
    return truncated


def runtime_attributes() -> dict[str, Any]:
    """从可信环境 AIDEV_TRACE_IDENTITY 提取运行时标识属性。"""
    try:
        identity = json.loads(os.environ.get("AIDEV_TRACE_IDENTITY", "{}"))
    except ValueError:
        return {}
    if not isinstance(identity, dict):
        return {}
    # 兼容平台下发的旧版身份字段，Span 只使用统一后的键。
    if "aidev.engine.code" in identity:
        identity.setdefault("aidev.engine_code", identity["aidev.engine.code"])
    if "aidev.engine.version" in identity:
        identity.setdefault("aidev.engine_version", identity["aidev.engine.version"])
    keys = ("aidev.agent.code", "aidev.username", "aidev.engine_code", "aidev.engine_version", "aidev.sandbox.id")
    return {key: identity[key] for key in keys if type(identity.get(key)) in (str, int)}


def build_subject_attributes(
    *,
    engine: str,
    agent_code: str | None = None,
    agent_id: str | int | None = None,
    agent_name: str | None = None,
    conversation_id: str | None = None,
    username: str | None = None,
) -> dict[str, Any]:
    """按可信上下文构造主体与会话属性：不拿 agent_code 代替数据库 ID，不拿内部 session 代替平台会话。"""
    identity = runtime_attributes()
    attrs: dict[str, Any] = {"aidev.engine_code": engine}
    effective_agent_code = agent_code or identity.get("aidev.agent.code")
    if isinstance(effective_agent_code, str) and effective_agent_code:
        attrs["agent.info.code"] = effective_agent_code
    if agent_id is not None and str(agent_id).strip():
        attrs["gen_ai.agent.id"] = str(agent_id).strip()
    if isinstance(agent_name, str) and agent_name.strip():
        attrs["gen_ai.agent.name"] = agent_name.strip()
    if isinstance(conversation_id, str) and conversation_id.strip():
        attrs["gen_ai.conversation.id"] = conversation_id.strip()
    effective_user = username or identity.get("aidev.username")
    if isinstance(effective_user, str) and effective_user.strip():
        attrs["user.id"] = effective_user.strip()
        attrs["user.name"] = effective_user.strip()
    if isinstance(identity.get("aidev.engine_version"), str) and identity["aidev.engine_version"]:
        attrs["aidev.engine_version"] = identity["aidev.engine_version"]
    if "aidev.sandbox.id" in identity:
        attrs["aidev.sandbox.id"] = identity["aidev.sandbox.id"]
    return attrs


def resolve_engine_code(span_name: str, attributes: Mapping[str, Any] | None) -> str | None:
    """按受信任的引擎身份属性路由，禁止未知前缀盲目回落 OpenClaw。"""
    if isinstance(attributes, Mapping):
        value = attributes.get("aidev.engine_code")
        if isinstance(value, str) and value in ENGINE_RESOURCES:
            return value
    return None


def resolve_engine_resource(span_name: str, attributes: Mapping[str, Any] | None) -> Resource | None:
    engine = resolve_engine_code(span_name, attributes)
    return ENGINE_RESOURCES.get(engine) if engine else None


def is_standard_engine_span(span_name: str, attributes: Mapping[str, Any] | None) -> bool:
    if not isinstance(attributes, Mapping):
        return False
    if span_name == AGENT_EXECUTION_SPAN_NAME:
        return resolve_engine_code(span_name, attributes) is not None
    expected_op = STANDARD_SPAN_OPERATIONS.get(span_name)
    if expected_op is None and is_invoke_agent_span_name(span_name):
        expected_op = "invoke_agent"
    if expected_op is None:
        return False
    return (
        attributes.get("gen_ai.operation.name") == expected_op
        and resolve_engine_code(span_name, attributes) is not None
    )


def _string_limit(key: str, policy: ContentCapturePolicy) -> int:
    if key in {"gen_ai.tool.description", "gen_ai.agent.description", "agent.info.agent_info"}:
        return DESCRIPTION_STRING_LIMIT
    if key in INPUT_CONTENT_KEYS:
        return policy.max_input_length
    if key in CONTENT_ATTRIBUTE_KEYS:
        return policy.max_output_length
    return METADATA_STRING_LIMIT


def _coerce_value(key: str, value: Any, policy: ContentCapturePolicy) -> Any:
    if key in _BOOL_KEYS:
        return value if isinstance(value, bool) else None
    if key in _INT_KEYS:
        return value if type(value) is int else None
    if key in _NUMERIC_KEYS:
        return value if type(value) in (int, float) else None
    if key == "gen_ai.response.time_to_first_chunk":
        if type(value) in (int, float):
            return float(value)
        return "" if value == "" else None
    if key == "gen_ai.response.status":
        return value if isinstance(value, str) and value in _RESPONSE_STATUSES else None
    if key in _STRING_ARRAY_KEYS:
        if not isinstance(value, (list, tuple)):
            return None
        items = tuple(
            item[:MAX_FINISH_REASON_LENGTH] for item in value[:MAX_FINISH_REASONS] if isinstance(item, str) and item
        )
        return items if items else None
    if isinstance(value, str):
        limit = _string_limit(key, policy)
        if key in CONTENT_ATTRIBUTE_KEYS:
            cleaned = redact_sensitive_text(value)
            return cleaned[-limit:] if len(cleaned) > limit else cleaned
        return value[:limit]
    if type(value) in (int, float, bool):
        return value
    return None


def _value_bytes(value: Any) -> int:
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, tuple):
        return sum(len(item.encode("utf-8")) for item in value)
    return 16


def sanitize_span_attributes(
    raw: Mapping[str, Any] | None,
    *,
    allowed: frozenset[str],
    policy: ContentCapturePolicy | None = None,
) -> dict[str, Any]:
    """统一校验属性类型、白名单、内容权限、优先级排序与总字节上限。"""
    if not isinstance(raw, Mapping):
        return {}
    effective_policy = policy or ContentCapturePolicy(enabled=False)
    ordered = sorted(
        raw.items(),
        key=lambda item: _PRIORITY_RANK.get(item[0], len(_PRIORITY_KEYS))
        if isinstance(item[0], str)
        else len(_PRIORITY_KEYS) + 1,
    )
    result: dict[str, Any] = {}
    total_bytes = 0
    for key, value in ordered:
        if len(result) >= MAX_SPAN_ATTRIBUTES:
            break
        if not isinstance(key, str):
            continue
        if key in CONTENT_ATTRIBUTE_KEYS and not effective_policy.enabled:
            continue
        if key not in allowed:
            continue
        coerced = _coerce_value(key, value, effective_policy)
        if coerced is None:
            continue
        size = len(key.encode("utf-8")) + _value_bytes(coerced)
        if total_bytes + size > MAX_SPAN_ATTRIBUTE_BYTES:
            continue
        result[key] = coerced
        total_bytes += size
    return result
