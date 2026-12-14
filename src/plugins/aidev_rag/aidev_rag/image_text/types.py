"""图生文的数据契约。平台可以只缓存摘要和描述，再由这两个字段还原结果。"""

from dataclasses import dataclass
from typing import Literal

from ..runtime import valid_retries

BLANK_IMAGE_TEXT = "无可提取的有效信息。"


class ImageTextError(Exception):
    """图生文异常基类。"""


class InvalidOptionsError(ImageTextError):
    """图生文参数不合法。"""


class LLMCallError(ImageTextError):
    """模型调用或双行解析连续失败。"""


@dataclass(frozen=True)
class ImageInput:
    """平台提供已校验的单图 data URI；仅入库场景传入所在分块的原文。"""

    image: str
    context: str = ""
    scene: Literal["ingest", "query"] = "ingest"


@dataclass(frozen=True)
class ImageDescription:
    """单张图片的结构化结果，不保存图片或原始响应。"""

    summary: str
    description: str

    @property
    def usable(self) -> bool:
        """模型明确报告无有效信息时，不触发重试，由平台决定是否采用。"""
        return bool(self.summary and self.description and self.description != BLANK_IMAGE_TEXT)

    def as_text(self) -> str:
        """保留固定的两行标签，供平台写入索引副本或拼接用户提问。"""
        return f"摘要：{self.summary}\n描述：{self.description}"


@dataclass(frozen=True)
class ImageTextOptions:
    """上下文按字符截断；最大输出长度随请求交给平台。"""

    max_context_chars: int = 4000
    max_tokens: int = 2048
    max_retries: int = 1
    retry_backoff_seconds: float = 0

    def __post_init__(self) -> None:
        if any(type(value) is not int or value <= 0 for value in (self.max_context_chars, self.max_tokens)):
            raise InvalidOptionsError("上下文长度和最大输出长度必须为正整数")
        if not valid_retries(self):
            raise InvalidOptionsError("重试次数必须为非负整数，退避时间必须非负")
