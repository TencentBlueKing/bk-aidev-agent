"""统一会话标识校验器（与薄壳插件保持完全一致的正则与路径安全约束）。"""

from __future__ import annotations

import re

SAFE_SESSION_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


class SessionCodeValidator:
    """校验沙箱 session_code / thread_id，防止路径穿越并消除跨层正则漂移。"""

    @staticmethod
    def is_valid(value: str) -> bool:
        return (
            isinstance(value, str) and bool(value) and ".." not in value and bool(SAFE_SESSION_CODE_RE.fullmatch(value))
        )

    @classmethod
    def validate(cls, value: str) -> str:
        if not cls.is_valid(value):
            raise ValueError("invalid session code")
        return value
