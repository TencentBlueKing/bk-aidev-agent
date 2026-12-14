"""智能切块的公共输入、输出、配置和异常。长度按字符计，上下文预算单独按字节计。"""

import math
from dataclasses import dataclass

from ..runtime import valid_retries


class AutoChunkError(Exception):
    """智能切块异常基类。"""


class InvalidOptionsError(AutoChunkError):
    """切块参数不合法。"""


class LLMCallError(AutoChunkError):
    """模型调用重试耗尽；粗切阶段上抛，细切阶段仅降级当前批次。"""


@dataclass(frozen=True)
class ChunkInput:
    """单篇 Markdown 原文，文件名包含后缀。"""

    text: str
    doc_name: str = ""


@dataclass(frozen=True)
class Chunk:
    """文档内按原文顺序从零编号，路径从文件名开始。"""

    chunk_id: int
    text: str
    chunk_path: list[str]


@dataclass(frozen=True)
class ChunkStats:
    """一次切块的真实调用次数（含重试）、细切失败批次数和上下文超限批次数。"""

    llm_calls: int = 0
    refine_fallbacks: int = 0
    context_overflow_skips: int = 0


@dataclass(frozen=True)
class ChunkResult:
    """空文档返回空列表，由平台决定如何处理。"""

    chunks: list[Chunk]
    stats: ChunkStats


@dataclass(frozen=True)
class AutoChunkOptions:
    """前七项决定切块结果；重试、退避、并发仅影响运行过程。"""

    max_chunk_length: int = 2000
    min_chunk_length: int = 500
    overflow_ratio: float = 1.1
    structure_max_level: int = 1
    model_context_tokens: int = 40960
    context_safety_margin: int = 8960
    max_chunk_path_entry_chars: int = 512
    max_retries: int = 2
    retry_backoff_seconds: float = 5
    max_concurrency: int = 1

    def __post_init__(self) -> None:
        counts = (
            self.max_chunk_length,
            self.min_chunk_length,
            self.structure_max_level,
            self.model_context_tokens,
            self.context_safety_margin,
            self.max_chunk_path_entry_chars,
            self.max_concurrency,
        )
        if any(type(count) is not int for count in counts):
            raise InvalidOptionsError("长度、标题级别、上下文预算和并发数必须为整数")
        if not 0 < self.min_chunk_length <= self.max_chunk_length:
            raise InvalidOptionsError("最小块长必须为正且不超过最大块长")
        if (
            not isinstance(self.overflow_ratio, (int, float))
            or not math.isfinite(self.overflow_ratio)
            or self.overflow_ratio < 1
        ):
            raise InvalidOptionsError("长度超限比例必须为不小于 1 的有限数")
        if not 0 <= self.structure_max_level <= 6 or self.max_chunk_path_entry_chars < 3:
            raise InvalidOptionsError("标题级别必须在 0 到 6 之间，路径长度至少能容纳省略号")
        if not 0 <= self.context_safety_margin < self.model_context_tokens:
            raise InvalidOptionsError("上下文预留量须非负且小于模型上下文上限")
        if self.max_concurrency < 1 or not valid_retries(self):
            raise InvalidOptionsError("并发数必须为正，重试次数与退避时间必须非负")

    @property
    def limit(self) -> int:
        """合并、细切与最终硬切共享同一长度上限。"""
        return int(self.max_chunk_length * self.overflow_ratio)

    @property
    def budget(self) -> int:
        """协议按 UTF-8 字节做保守估算，无需引入模型分词器。"""
        return self.model_context_tokens - self.context_safety_margin
