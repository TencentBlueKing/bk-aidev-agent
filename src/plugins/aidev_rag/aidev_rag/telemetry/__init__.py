"""可观测性子包门面。

外部统一从 ``aidev_rag.telemetry`` 导入：
- ``LLMAttempt``：单次模型调用尝试的脱敏指标事件。
"""

from .attempt import LLMAttempt

__all__ = [
    "LLMAttempt",
]
