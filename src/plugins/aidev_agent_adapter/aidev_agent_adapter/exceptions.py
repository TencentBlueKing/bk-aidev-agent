"""Adapter 领域异常。"""

import re
from dataclasses import dataclass
from typing import Any

DISCOVERY_METHOD = "POST"
DISCOVERY_PATH = "/openapi/aidev/agents/v1/runtime/tools/"
_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_NUMERIC_CODE_RE = re.compile(r"^[1-9]\d{0,11}$")
_KNOWN_API_CODES = frozenset(
    {
        "INVALID_ARGUMENT",
        "INVALID_REQUEST",
        "OUT_OF_RANGE",
        "FAILED_PRECONDITION",
        "UNAUTHENTICATED",
        "IAM_NO_PERMISSION",
        "NO_PERMISSION",
        "NOT_FOUND",
        "ABORTED",
        "REQUEST_TIMEOUT",
        "RATELIMIT_EXCEED",
        "RESOURCE_EXHAUSTED",
        "INTERNAL",
        "UNKNOWN",
    }
)
_DISCOVERY_REASONS = frozenset(
    {
        "route_not_found",
        "auth_failed",
        "timeout",
        "unavailable",
        "invalid_response",
        "rejected",
        "failed",
    }
)


def sanitize_request_id(value: object) -> str | None:
    """校验并返回可用于日志与 Trace 排障的安全请求 ID，拒绝空白、路径及任意自由文本。"""
    if isinstance(value, str):
        candidate = value.strip()
        if _SAFE_REQUEST_ID_RE.fullmatch(candidate):
            return candidate
    return None


def sanitize_gateway_code(value: object) -> str | None:
    """校验并返回白名单业务错误码或正整数网关数字错误码（如 1640401）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        text = str(value)
        return text if _SAFE_NUMERIC_CODE_RE.fullmatch(text) else None
    if isinstance(value, str):
        candidate = value.strip()
        if candidate in _KNOWN_API_CODES or _SAFE_NUMERIC_CODE_RE.fullmatch(candidate):
            return candidate
    return None


class PlatformError(RuntimeError):
    """面向调用者的脱敏平台接口错误。"""


class AccessRevoked(PlatformError):
    """平台已明确拒绝访问，禁止恢复旧授权。"""


class PlatformTransportError(PlatformError):
    """未收到可用的 HTTP 响应，如连接失败或超时。"""

    def __init__(self, message: str = "AIDev request failed", *, is_timeout: bool = False):
        super().__init__(message)
        self.is_timeout = bool(is_timeout)


class PlatformResponseFormatError(PlatformError):
    """上游响应信封或数据结构不符合契约。"""

    def __init__(self, message: str, *, status_code: int | None = None, request_id: str | None = None):
        super().__init__(message)
        self.status_code = status_code if type(status_code) is int and 100 <= status_code <= 599 else None
        self.request_id = sanitize_request_id(request_id)


class PlatformAPIError(PlatformError):
    """平台业务错误码与网关错误码可用于 Trace，响应正文可能包含用户配置。"""

    def __init__(self, message, payload, *, status_code: int | None = None, request_id: str | None = None):
        self.status_code = status_code if type(status_code) is int and 100 <= status_code <= 599 else None
        super().__init__(message)
        error = payload.get("error", payload) if isinstance(payload, dict) else None
        raw_code = error.get("code") if isinstance(error, dict) else None
        if raw_code is None and isinstance(payload, dict):
            raw_code = payload.get("code")
        self.api_code = raw_code if isinstance(raw_code, str) and raw_code in _KNOWN_API_CODES else None
        self.gateway_code = sanitize_gateway_code(raw_code)
        body_request_id = payload.get("request_id") if isinstance(payload, dict) else None
        self.request_id = sanitize_request_id(request_id) or sanitize_request_id(body_request_id)

    @property
    def error_code(self) -> str | None:
        return self.api_code or self.gateway_code


@dataclass(frozen=True)
class BuiltinMCPDiscoveryDiagnostic:
    """内置 MCP 工具发现失败的结构化脱敏诊断，不含响应体、凭据或用户输入。"""

    reason: str
    method: str = DISCOVERY_METHOD
    path: str = DISCOVERY_PATH
    http_status: int | None = None
    error_code: str | None = None
    request_id: str | None = None

    def __post_init__(self) -> None:
        if self.reason not in _DISCOVERY_REASONS:
            object.__setattr__(self, "reason", "failed")
        object.__setattr__(self, "method", DISCOVERY_METHOD)
        object.__setattr__(self, "path", DISCOVERY_PATH)
        status = self.http_status if type(self.http_status) is int and 100 <= self.http_status <= 599 else None
        object.__setattr__(self, "http_status", status)
        object.__setattr__(self, "error_code", sanitize_gateway_code(self.error_code))
        object.__setattr__(self, "request_id", sanitize_request_id(self.request_id))

    @property
    def detail_code(self) -> str:
        return f"mcp_discover_{self.reason}"

    @property
    def legacy_detail_code(self) -> str:
        if self.http_status is not None:
            return f"api_http_{self.http_status}"
        if self.reason in {"timeout", "unavailable"}:
            return "api_unavailable"
        if self.reason == "invalid_response":
            return "invalid_envelope"
        if self.reason in {"auth_failed", "rejected", "route_not_found"}:
            return "api_rejected"
        return "PlatformError"

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": "builtin_mcp_discovery",
            "reason": self.reason,
            "method": self.method,
            "path": self.path,
        }
        if self.http_status is not None:
            payload["http_status"] = self.http_status
        if self.error_code:
            payload["error_code"] = self.error_code
        if self.request_id:
            payload["request_id"] = self.request_id
        return payload


class BuiltinMCPDiscoveryError(PlatformError):
    """启动期内置 MCP 工具发现失败的根因异常，避免被后续通用子进程 EOF 覆盖。"""

    def __init__(self, diagnostic: BuiltinMCPDiscoveryDiagnostic, *, elapsed_ms: int = 0):
        self.diagnostic = diagnostic
        self.elapsed_ms = max(0, int(elapsed_ms))
        super().__init__(diagnostic.detail_code)
