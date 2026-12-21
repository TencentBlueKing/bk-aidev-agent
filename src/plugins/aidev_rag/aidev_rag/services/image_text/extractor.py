"""单图信息提取。平台负责读取、鉴权、缓存、多图并发和最终的文本插入。"""

import json
import re

from .prompts import INGEST_PROMPT, QUERY_PROMPT
from ...enums import ImageScene, LLMStage
from ...exceptions import InvalidOptionsError, LLMCallError
from ...packages.retry import invoke
from ...protocols.image_text import ImageDescription, ImageInput, ImageTextOptions
from ...protocols.llm import LLMInvoker, LLMRequest, RuntimeHooks

_PROMPT_REVISION = "image-semantics-20260813-v1"
_RESPONSE = re.compile(r"摘要：([^\r\n]+)\n描述：([^\r\n]+)")


def _parse(content: str) -> ImageDescription:
    """严格验证两行格式；不从解释性文本中猜测字段，也不补写缺失的摘要。"""
    match = _RESPONSE.fullmatch(content.strip())
    if not match or not match[1].strip() or not match[2].strip():
        raise ValueError("模型须按摘要、描述两行返回非空图片信息")
    return ImageDescription(match[1].strip(), match[2].strip())


class ImageTextExtractor:
    """入库和查询共享输出格式与重试策略，分别选用带上下文和不带上下文的模板。"""

    def __init__(self, options: ImageTextOptions | None = None):
        self.options = options or ImageTextOptions()

    def _params(self) -> dict[str, int]:
        """只纳入改变请求内容的非默认参数，不因重试配置变化清空缓存。"""
        defaults = ImageTextOptions()
        return {
            key: getattr(self.options, key)
            for key in ("max_context_chars", "max_tokens")
            if getattr(self.options, key) != getattr(defaults, key)
        }

    def strategy(self) -> dict:
        """只声明入库侧策略，首版保留平台约定的指纹。"""
        strategy = {"prompt_revision": _PROMPT_REVISION}
        if params := self._params():
            strategy["params"] = params
        return strategy

    def cache_identity(self, image: ImageInput) -> str:
        """按协议返回未哈希的标识。含图片和上下文，不可记录日志；平台另加场景命名空间。"""
        context = image.context[: self.options.max_context_chars]
        revision = _PROMPT_REVISION
        if params := self._params():
            revision += ":" + json.dumps(params, sort_keys=True, separators=(",", ":"))
        return f"{revision}:{image.image}:{context}"

    def describe(self, image: ImageInput, llm: LLMInvoker, hooks: RuntimeHooks | None = None) -> ImageDescription:
        """提取单张图片中的检索信息。

        Args:
            image: 入库时携带所在分块原文，查询时只提供图片。
            llm: 平台提供的单次视觉模型调用，图片按原样透传。
            hooks: 单图预算、任务取消和指标回调。多图调度不在此处执行。

        Returns:
            模型输出的摘要和描述。无有效信息时 usable 为 False。
        """
        # 1. 查询没有文档上下文，使用专用双行短模板，用户文本始终由平台拼接。
        if image.scene == ImageScene.INGEST:
            prompt = INGEST_PROMPT.replace("{context}", image.context[: self.options.max_context_chars])
        elif image.scene == ImageScene.QUERY:
            prompt = QUERY_PROMPT
        else:
            raise InvalidOptionsError("图片场景只支持 ingest 或 query")

        # 2. 不解码图片，不创建客户端，模型参数由平台在调用时配置。
        request = LLMRequest(prompt=prompt, images=(image.image,), max_tokens=self.options.max_tokens)

        # 3. 格式错误和调用失败使用同一个重试预算；无有效信息是成功响应。
        result, _ = invoke(
            lambda: _parse(llm(request)),
            request,
            LLMStage.DESCRIBE,
            hooks or RuntimeHooks(),
            self.options,
            LLMCallError,
        )
        return result

    @staticmethod
    def inline_evidence(description: ImageDescription) -> str:
        """生成图片节点旁的文本片段；不查找、不替换原文节点。"""
        return f"\n<图片信息>{description.as_text()}</图片信息>\n"

    @staticmethod
    def append_evidence(text: str, descriptions: list[ImageDescription]) -> str:
        """按传入顺序生成文档附录。是否过滤不可用结果由平台决定。"""
        if not descriptions:
            return text
        return text + "\n图片信息：\n" + "\n".join(item.as_text() for item in descriptions)
