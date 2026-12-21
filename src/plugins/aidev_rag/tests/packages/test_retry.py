"""公共重试、退避、取消检查与致命异常传播单测。"""

from dataclasses import dataclass
from unittest.mock import Mock, call

import pytest
from aidev_rag.enums import LLMAttemptStatus, LLMStage
from aidev_rag.exceptions import LLMCallError
from aidev_rag.packages.retry import invoke
from aidev_rag.protocols import LLMRequest, RuntimeHooks


@dataclass(frozen=True)
class _RetryConfig:
    max_retries: int = 2
    retry_backoff_seconds: float = 5


def test_invoke_retries_with_linear_backoff_and_emits_attempts(monkeypatch):
    sleep = Mock()
    monkeypatch.setattr("aidev_rag.packages.retry.time.sleep", sleep)
    check = Mock()
    attempts = []
    call_fn = Mock(side_effect=[OSError("net"), RuntimeError("tmp"), "ok"])
    request = LLMRequest("hello")
    hooks = RuntimeHooks(check_cancelled=check, on_llm_attempt=attempts.append)

    result, count = invoke(call_fn, request, LLMStage.COARSE, hooks, _RetryConfig(), LLMCallError)

    assert result == "ok" and count == 3
    assert check.call_count == 6
    assert sleep.call_args_list == [call(5), call(10)]
    assert [(a.stage, a.attempt, a.status, a.prompt_bytes) for a in attempts] == [
        (LLMStage.COARSE, 1, LLMAttemptStatus.FAILED, 5),
        (LLMStage.COARSE, 2, LLMAttemptStatus.FAILED, 5),
        (LLMStage.COARSE, 3, LLMAttemptStatus.SUCCEEDED, 5),
    ]


def test_invoke_describe_failure_skips_post_check_cancelled():
    check = Mock()
    call_fn = Mock(side_effect=[OSError("fail"), "ok"])
    hooks = RuntimeHooks(check_cancelled=check)

    result, count = invoke(call_fn, LLMRequest("img"), LLMStage.DESCRIBE, hooks, _RetryConfig(1, 0), LLMCallError)

    assert result == "ok" and count == 2
    assert check.call_count == 3


def test_invoke_fatal_exception_propagates_without_retry_or_attempt():
    attempts = []
    error = TimeoutError("expired")
    hooks = RuntimeHooks(fatal_exceptions=(TimeoutError,), on_llm_attempt=attempts.append)

    with pytest.raises(TimeoutError) as caught:
        invoke(Mock(side_effect=error), LLMRequest("x"), LLMStage.COARSE, hooks, _RetryConfig(2, 0), LLMCallError)

    assert caught.value is error
    assert attempts == []
