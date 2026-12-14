"""平台注入的同步调用协议。模块不持有客户端、线程池或跨请求状态。"""

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from types import TracebackType
from typing import Literal, Protocol, TypeVar

T = TypeVar("T")
R = TypeVar("R")
Stage = Literal["coarse", "refine", "describe"]


@dataclass(frozen=True)
class LLMRequest:
    """平台将文本和有序图片组成一条用户消息，模型与实际采样配置由平台选择。"""

    prompt: str
    images: tuple[str, ...] = ()
    temperature: float = 0
    enable_thinking: bool = False
    max_tokens: int | None = None


LLMInvoker = Callable[[LLMRequest], str]


@dataclass(frozen=True)
class LLMAttempt:
    """单次尝试的指标，字节数不含图片，不携带任何原文。"""

    stage: Stage
    attempt: int
    status: Literal["succeeded", "failed"]
    duration_seconds: float
    prompt_bytes: int


class OrderedMap(Protocol):
    """由平台保证返回顺序与输入一致，允许粗切批次并行完成。"""

    def __call__(self, func: Callable[[T], R], items: list[T], max_concurrency: int, /) -> list[R]: ...


@dataclass(frozen=True)
class RuntimeHooks:
    """取消检查可直接抛出平台异常；致命异常永远优先于重试和降级。"""

    check_cancelled: Callable[[], None] | None = None
    fatal_exceptions: tuple[type[BaseException], ...] = ()
    map_ordered: OrderedMap | None = None
    on_llm_attempt: Callable[[LLMAttempt], None] | None = None


class RetryOptions(Protocol):
    """两套配置共享的运行参数，不参与产物指纹计算。"""

    @property
    def max_retries(self) -> int: ...

    @property
    def retry_backoff_seconds(self) -> float: ...


def valid_retries(options: RetryOptions) -> bool:
    """重试次数必须为整数，退避不能为负数或无穷大。"""
    retries = options.max_retries
    delay = options.retry_backoff_seconds
    return (
        type(retries) is int
        and retries >= 0
        and isinstance(delay, (int, float))
        and math.isfinite(delay)
        and delay >= 0
    )


class _Attempt:
    """只包围单次外部调用和必要的结果校验。取消检查、指标回调自身的异常不参与重试。"""

    def __init__(self, hooks: RuntimeHooks, stage: Stage, number: int, prompt_bytes: int):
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
                    "succeeded" if error is None else "failed",
                    time.perf_counter() - self.started,
                    self.prompt_bytes,
                )
            )
        # 切块失败后也要检查任务状态，避免过期任务继续退避或走机械降级。
        if self.hooks.check_cancelled and (error is None or self.stage != "describe"):
            self.hooks.check_cancelled()
        return error is not None


def invoke(
    call: Callable[[], T],
    request: LLMRequest,
    stage: Stage,
    hooks: RuntimeHooks,
    options: RetryOptions,
    error_type: type[Exception],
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
