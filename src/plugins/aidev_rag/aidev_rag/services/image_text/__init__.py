"""图生文服务子包门面。

外部统一从 ``aidev_rag.services.image_text`` 导入：
- ``ImageTextExtractor``：图片入库描述与图片查询描述服务入口。
"""

from .extractor import ImageTextExtractor

__all__ = [
    "ImageTextExtractor",
]
