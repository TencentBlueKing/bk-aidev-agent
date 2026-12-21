"""可观测性事件模型单测。"""

from aidev_rag.enums import LLMAttemptStatus, LLMStage
from aidev_rag.telemetry import LLMAttempt


def test_llm_attempt_fields_and_string_equality():
    attempt = LLMAttempt(LLMStage.COARSE, 1, LLMAttemptStatus.SUCCEEDED, 0.25, 128)
    assert attempt.stage == "coarse"
    assert attempt.attempt == 1
    assert attempt.status == "succeeded"
    assert attempt.duration_seconds == 0.25
    assert attempt.prompt_bytes == 128
