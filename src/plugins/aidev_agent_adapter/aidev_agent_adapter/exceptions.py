"""Adapter 领域异常。"""


class PlatformError(RuntimeError):
    """面向调用者的脱敏平台接口错误。"""


class PlatformTransportError(PlatformError):
    """未收到可用的 HTTP 响应，如连接失败或超时。"""


class PlatformAPIError(PlatformError):
    """平台业务错误码可用于 Trace，响应正文可能包含用户配置。"""

    def __init__(self, message, payload, *, status_code: int | None = None):
        self.status_code = status_code
        super().__init__(message)
        error = payload.get("error", payload) if isinstance(payload, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        self.api_code = (
            code
            if isinstance(code, str)
            and code
            in {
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
            else None
        )
