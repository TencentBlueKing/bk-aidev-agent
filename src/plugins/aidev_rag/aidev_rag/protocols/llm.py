"""平台注入的同步调用协议与配置校验契约。模块不持有客户端、线程池或跨请求状态。"""

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, TypeVar

from ..telemetry.attempt import LLMAttempt

T = TypeVar("T")
R = TypeVar("R")


@dataclass(frozen=True)
class LLMRequest:
    """平台将文本和有序图片组成一条用户消息，模型与实际采样配置由平台选择。"""

    prompt: str
    images: tuple[str, ...] = ()
    temperature: float = 0
    enable_thinking: bool = False
    max_tokens: int | None = None


LLMInvoker = Callable[[LLMRequest], str]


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
