"""单次模型调用尝试的指标定义。字节数不含图片，不携带任何原文。"""

from dataclasses import dataclass

from ..enums import LLMAttemptStatus, LLMStage


@dataclass(frozen=True)
class LLMAttempt:
    """单次尝试的指标，字节数不含图片，不携带任何原文。"""

    stage: LLMStage
    attempt: int
    status: LLMAttemptStatus
    duration_seconds: float
    prompt_bytes: int
