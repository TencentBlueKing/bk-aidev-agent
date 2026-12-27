# -*- coding: utf-8 -*-
import json
import logging
import re
import traceback
from json.decoder import JSONDecodeError
from typing import Any

from blueapps.core.exceptions import BlueException, ServerBlueException
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler

try:
    from opentelemetry import trace
    from opentelemetry.trace import StatusCode
except ImportError:  # OpenTelemetry 是可选 extras（pip install aidev-bkplugin[opentelemetry]）。
    trace = None
    StatusCode = None

logger = logging.getLogger("app")

# APM 存储的 result_code 是数值字段，无法转换为 64 位整数的值会让整条 span 被拒收。
_RESULT_CODE_RANGE = range(-(2**63), 2**63)
_MAX_SPAN_MESSAGE_LENGTH = 512
_MAX_FORMAT_DEPTH = 4
_SENSITIVE_KEY_PATTERN = (
    r"[A-Za-z0-9_-]{0,32}(?:"
    r"token|secret|password|passwd|pwd|api[-_]?key|authorization|bk_ticket|credential|cookie|session_?id"
    r")\b"
)
_SENSITIVE_PREFIX_RE = re.compile(rf"(?i)(?<![A-Za-z0-9_-]){_SENSITIVE_KEY_PATTERN}[\"']?\s*[:=]\s*")
_AUTH_SCHEME_RE = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+")
_REDACTED_MARKER = "[REDACTED]"
_UNQUOTED_STOP_CHARS = frozenset(",&;\r\n\"'}]){")


def _scan_quoted_value_end(text: str, start: int, quote: str) -> tuple[int, bool]:
    """线性扫描与开引号同类型的未转义闭引号；遇换行或 EOF 视为截断未闭合。"""
    n = len(text)
    idx = start
    while idx < n:
        ch = text[idx]
        if ch in "\r\n":
            return idx, False
        if ch == "\\":
            if idx + 1 < n and text[idx + 1] not in "\r\n":
                idx += 2
                continue
            return idx + 1, False
        if ch == quote:
            return idx + 1, True
        idx += 1
    return n, False


def _redact_sensitive_kv(text: str) -> str:
    """以严格 O(N) 线性单趟扫描脱敏键值对凭据（兼容混合引号、转义引号、截断引号与含空格无引号值）。"""
    matches = list(_SENSITIVE_PREFIX_RE.finditer(text))
    if not matches:
        return text

    out: list[str] = []
    n = len(text)
    cursor = 0
    next_match_idx = 0
    total_matches = len(matches)

    for idx, match in enumerate(matches):
        start = match.start()
        if start < cursor:
            continue

        val_start = match.end()
        if val_start >= n:
            continue

        if text.startswith(_REDACTED_MARKER, val_start):
            end = val_start + len(_REDACTED_MARKER)
            if end == n or text[end] in _UNQUOTED_STOP_CHARS or text[end] in " \t":
                out.append(text[cursor:end])
                cursor = end
                continue

        first = text[val_start]
        if first in ('"', "'"):
            val_end, closed = _scan_quoted_value_end(text, val_start + 1, first)
            out.append(text[cursor:val_start])
            out.append(f"{first}{_REDACTED_MARKER}{first}" if closed else f"{first}{_REDACTED_MARKER}")
            cursor = val_end
            continue

        if first in _UNQUOTED_STOP_CHARS or first.isspace():
            continue

        if next_match_idx <= idx:
            next_match_idx = idx + 1

        scan = val_start
        val_end = val_start
        while scan < n:
            ch = text[scan]
            if ch in _UNQUOTED_STOP_CHARS:
                val_end = scan
                break
            if ch in " \t":
                ws_start = scan
                while scan < n and text[scan] in " \t":
                    scan += 1
                while next_match_idx < total_matches and matches[next_match_idx].start() < scan:
                    next_match_idx += 1
                if next_match_idx < total_matches and matches[next_match_idx].start() == scan:
                    val_end = ws_start
                    break
                val_end = scan
                continue
            scan += 1
            val_end = scan

        out.append(text[cursor:val_start])
        out.append(_REDACTED_MARKER)
        cursor = val_end

    if cursor == 0:
        return text
    out.append(text[cursor:])
    return "".join(out)


def _is_error_envelope(mapping: dict[str, Any]) -> bool:
    has_envelope_code = "code" in mapping and not isinstance(mapping["code"], (list, dict))
    if has_envelope_code or any(key in mapping for key in ("result", "trace_id", "status_code")):
        return True
    if len(mapping) == 1:
        sole_key, sole_val = next(iter(mapping.items()))
        return sole_key in ("detail", "error", "message") and not isinstance(sole_val, list)
    return False


def _sanitized_exception_attributes(exc: BaseException) -> dict[str, str]:
    raw_stacktrace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    return {
        "exception.message": sanitize_error_message(str(exc)),
        "exception.stacktrace": sanitize_error_message(raw_stacktrace, max_length=0),
    }


def _result_code(value: Any) -> int | None:
    if isinstance(value, (bool, float)):
        return None
    try:
        code = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return code if code in _RESULT_CODE_RANGE else None


def sanitize_error_message(message: Any, *, max_length: int = _MAX_SPAN_MESSAGE_LENGTH) -> str:
    """脱敏并截断写入 Span 的错误消息，与平台侧规则保持一致。"""
    if message is None:
        return ""
    text = str(message)
    if not text:
        return ""
    sanitized = _redact_sensitive_kv(text)
    sanitized = _AUTH_SCHEME_RE.sub(r"\1 [REDACTED]", sanitized)
    if max_length > 0 and len(sanitized) > max_length:
        if max_length <= 3:
            return sanitized[:max_length]
        return f"{sanitized[: max_length - 3]}..."
    return sanitized


def _format_error_message(value: Any, *, _depth: int = 0) -> str:
    """将 DRF ValidationError（list/dict）或错误负载扁平化为可读文本。"""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (str, int, float)):
        return str(value)
    if _depth >= _MAX_FORMAT_DEPTH:
        return str(value)
    if isinstance(value, (list, tuple)):
        parts = [_format_error_message(item, _depth=_depth + 1) for item in value]
        return "; ".join(part for part in parts if part)
    if isinstance(value, dict):
        if isinstance(value.get("error"), dict):
            return _format_error_message(value["error"], _depth=_depth + 1)
        is_envelope = _is_error_envelope(value)
        if value.get("message") not in (None, "", [], {}) and (is_envelope or not isinstance(value["message"], list)):
            return _format_error_message(value["message"], _depth=_depth + 1)
        if is_envelope:
            for key in ("detail", "error"):
                if key in value and value[key] not in (None, "", [], {}):
                    return _format_error_message(value[key], _depth=_depth + 1)
        parts = []
        for key, item in value.items():
            formatted = _format_error_message(item, _depth=_depth + 1)
            if not formatted:
                continue
            parts.append(formatted if key == "non_field_errors" else f"{key}: {formatted}")
        return "; ".join(parts)
    return str(value)


def _extract_error_code_and_message(
    payload: Any, *, status_code: int, fallback_code: Any = None, fallback_message: Any = ""
) -> tuple[int | None, str]:
    raw_code: Any = None
    raw_message: Any = None

    if isinstance(payload, dict):
        target = payload["error"] if isinstance(payload.get("error"), dict) else payload
        has_envelope_code = "code" in target and not isinstance(target["code"], (list, dict))
        has_envelope_message = "message" in target and not isinstance(target["message"], list)
        raw_code = target.get("code") if has_envelope_code else None
        is_envelope = _is_error_envelope(target)
        if target.get("message") not in (None, "", [], {}) and (is_envelope or has_envelope_message):
            raw_message = target["message"]
        elif is_envelope or has_envelope_message:
            for key in ("detail", "error"):
                if key in target and target[key] not in (None, "", [], {}):
                    raw_message = target[key]
                    break
        if raw_message is None:
            if (is_envelope or has_envelope_message) and target.get("data") not in (None, "", [], {}):
                raw_message = target["data"]
            elif not is_envelope and not has_envelope_message:
                raw_message = target
    elif payload not in (None, "", []):
        raw_message = payload

    code = _result_code(raw_code)
    if code is None:
        code = _result_code(fallback_code)
    if code is None:
        code = _result_code(status_code)

    formatted = _format_error_message(raw_message)
    if not formatted and fallback_message:
        formatted = _format_error_message(fallback_message)
    return code, sanitize_error_message(formatted)


def record_client_error_on_span(
    *,
    status_code: int,
    message: Any,
    error_type: str = "ClientError",
    result_code: Any = None,
) -> None:
    """将 4xx 客户端错误的脱敏上下文写入当前活跃 Span（不置为 StatusCode.ERROR）。"""
    if (
        trace is None
        or status_code < status.HTTP_400_BAD_REQUEST
        or status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR
    ):
        return

    span = trace.get_current_span()
    if not span.is_recording():
        return

    resolved_code = _result_code(result_code)
    if resolved_code is None:
        resolved_code = _result_code(status_code)
    sanitized_message = sanitize_error_message(_format_error_message(message))

    span.set_attribute("error.type", error_type)
    event_attrs: dict[str, Any] = {
        "error.type": error_type,
        "http.status_code": status_code,
    }
    if resolved_code is not None:
        span.set_attribute("result_code", resolved_code)
        event_attrs["result_code"] = resolved_code
    if sanitized_message:
        span.set_attribute("result_message", sanitized_message)
        event_attrs["result_message"] = sanitized_message
    span.add_event("http.client_error", attributes=event_attrs)


def record_exception_on_span(exc: Exception, response: Response) -> None:
    """在当前活跃 Span 记录 5xx 异常或 4xx 脱敏错误上下文。"""
    if trace is None:
        return
    status_code = getattr(response, "status_code", 0)
    if status_code < status.HTTP_400_BAD_REQUEST:
        return

    span = trace.get_current_span()
    if not span.is_recording():
        return

    if status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
        sanitized_message = sanitize_error_message(str(exc))
        span.record_exception(exc, attributes=_sanitized_exception_attributes(exc))
        if StatusCode is not None:
            span.set_status(StatusCode.ERROR, sanitized_message)
        return

    fallback_message = getattr(exc, "detail", None) or getattr(exc, "message", None) or str(exc)
    result_code, result_message = _extract_error_code_and_message(
        getattr(response, "data", None),
        status_code=status_code,
        fallback_code=getattr(exc, "code", None),
        fallback_message=fallback_message,
    )
    record_client_error_on_span(
        status_code=status_code,
        message=result_message,
        error_type=type(exc).__name__,
        result_code=result_code,
    )


class InternalServerError(ServerBlueException):
    """
    内部服务器错误：用于捕获未处理的系统异常（如 TypeError、ValueError 等）
    区别于一般的 ServerBlueException，使用专属错误码 533 便于问题定位
    """

    MESSAGE = "内部服务器错误"
    ERROR_CODE = "533"


def custom_exception_handler(exc, context):
    """
    分类：
        APIException及子类异常
        app自定义异常和未处理异常
    """
    response = exception_handler(exc, context)
    if response:
        record_exception_on_span(exc, response)
        return response

    # response
    exc_data = None
    exc_message = str(exc)
    code = status_code = status.HTTP_500_INTERNAL_SERVER_ERROR

    if getattr(exc, "response", None) is not None:
        exc_data = exc.response.json()
        if exc_data.get("error") and isinstance(exc_data["error"], dict):
            code = exc_data["error"].get("code")
            exc_message = exc_data["error"].get("message")
            exc_data = exc_data["error"].get("data")
        else:
            exc_message = exc_data.get("message") or exc_data.get("detail") or exc.response.text
            code = exc_data.get("code") or code
    else:
        if hasattr(exc, "data") and exc.data:
            if not isinstance(exc.data, str):
                exc_data = exc.data
            try:
                exc_data = json.loads(exc.data)
            except JSONDecodeError:
                exc_data = exc.data
            except TypeError:
                # 其它内容不能被json解析 忽略
                pass

        if hasattr(exc, "message") and exc.message:
            try:
                exc_message = json.loads(str(exc.message))
            except JSONDecodeError:
                exc_message = str(exc.message)

        if isinstance(exc, BlueException):
            code = exc.code
            status_code = exc.STATUS_CODE

    # 使用json方便提取
    data = {"code": code, "message": exc_message, "status_code": status_code}
    logger.exception(f"exception: {json.dumps(data)}")
    response = Response(data, status=status_code)
    record_exception_on_span(exc, response)
    return response
