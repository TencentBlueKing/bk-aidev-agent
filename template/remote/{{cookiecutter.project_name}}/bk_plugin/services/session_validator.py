# -*- coding: utf-8 -*-
"""统一会话与执行标识校验器（与 aidev-agent-adapter 保持一致，避免跨层正则漂移）。"""

from __future__ import annotations

import re

SAFE_SESSION_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class SessionCodeValidator:
    """校验 session_code / thread_id / run_id 的格式与路径安全性。"""

    @staticmethod
    def is_safe_session_code(value: str) -> bool:
        return bool(value) and ".." not in value and bool(SAFE_SESSION_CODE_RE.fullmatch(value))

    @classmethod
    def validate_session_code(cls, value: str) -> str:
        if not isinstance(value, str) or not cls.is_safe_session_code(value):
            raise ValueError("session_code 格式非法")
        return value

    @staticmethod
    def is_safe_run_id(value: str) -> bool:
        return bool(value) and bool(SAFE_RUN_ID_RE.fullmatch(value))
