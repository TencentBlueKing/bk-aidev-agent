"""智能切块的对外接口。"""

from .chunker import AutoChunker
from .types import (
    AutoChunkError,
    AutoChunkOptions,
    Chunk,
    ChunkInput,
    ChunkResult,
    ChunkStats,
    InvalidOptionsError,
    LLMCallError,
)

__all__ = [
    "AutoChunkError",
    "AutoChunkOptions",
    "AutoChunker",
    "Chunk",
    "ChunkInput",
    "ChunkResult",
    "ChunkStats",
    "InvalidOptionsError",
    "LLMCallError",
]
