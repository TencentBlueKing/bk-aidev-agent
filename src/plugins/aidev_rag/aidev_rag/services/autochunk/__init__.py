"""智能切块服务子包门面。

外部统一从 ``aidev_rag.services.autochunk`` 导入：
- ``AutoChunker``：Markdown 文档语义切块服务入口。
"""

from .chunker import AutoChunker

__all__ = [
    "AutoChunker",
]
