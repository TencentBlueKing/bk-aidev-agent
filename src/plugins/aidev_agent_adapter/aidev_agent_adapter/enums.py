"""Adapter 领域枚举。"""

from enum import StrEnum


class EngineType(StrEnum):
    OPENCLAW = "openclaw"
    HERMES = "hermes"
    OPENCODE = "opencode"
    PI = "pi"
