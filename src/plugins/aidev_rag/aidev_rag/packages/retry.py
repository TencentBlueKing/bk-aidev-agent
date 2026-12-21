"""统一重试、退避、任务取消与单次尝试指标编排。"""

import time
from collections.abc import Callable
from types import TracebackType
from typing import TypeVar

from ..enums import LLMAttemptStatus, LLMStage
from ..exceptions import LLMCallError
from ..protocols.llm import LLMRequest, RetryOptions, RuntimeHooks
from ..telemetry.attempt import LLMAttempt

T = TypeVar("T")


class _Attempt:
    """只包围单次外部调用和必要的结果校验。取消检查、指标回调自身的异常不参与重试。"""

    def __init__(self, hooks: RuntimeHooks, stage: LLMStage, number: int, prompt_bytes: int):
        self.hooks = hooks
        self.stage = stage
        self.number = number
        self.prompt_bytes = prompt_bytes
        self.error: Exception | None = None

    def __enter__(self) -> None:
        if self.hooks.check_cancelled:
            self.hooks.check_cancelled()
        self.started = time.perf_counter()

    def __exit__(
        self, exc_type: type[BaseException] | None, error: BaseException | None, traceback: TracebackType | None
    ) -> bool:
        # 平台异常类型由调用方决定，不依赖具体网关库。退出信号和致命异常原样传播。
        if error is not None:
            if not isinstance(error, Exception) or isinstance(error, self.hooks.fatal_exceptions):
                return False
            self.error = error
        if self.hooks.on_llm_attempt:
            self.hooks.on_llm_attempt(
                LLMAttempt(
                    self.stage,
                    self.number,
                    LLMAttemptStatus.SUCCEEDED if error is None else LLMAttemptStatus.FAILED,
                    time.perf_counter() - self.started,
                    self.prompt_bytes,
                )
            )
        # 切块失败后也要检查任务状态，避免过期任务继续退避或走机械降级。
        if self.hooks.check_cancelled and (error is None or self.stage != LLMStage.DESCRIBE):
            self.hooks.check_cancelled()
        return error is not None


def invoke(
    call: Callable[[], T],
    request: LLMRequest,
    stage: LLMStage,
    hooks: RuntimeHooks,
    options: RetryOptions,
    error_type: type[Exception] = LLMCallError,
) -> tuple[T, int]:
    """执行单个请求，返回解析结果和实际调用次数。失败时保留最后一个异常作为原因。"""
    prompt_bytes = len(request.prompt.encode("utf-8"))
    for number in range(1, options.max_retries + 2):
        attempt = _Attempt(hooks, stage, number, prompt_bytes)
        with attempt:
            return call(), number
        if number <= options.max_retries and options.retry_backoff_seconds:
            time.sleep(options.retry_backoff_seconds * number)
    raise error_type("模型调用失败，已达最大重试次数") from attempt.error
