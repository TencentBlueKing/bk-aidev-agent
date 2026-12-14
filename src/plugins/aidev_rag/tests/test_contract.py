"""契约回放：对模板做指纹校验，按请求内容匹配响应，不依赖调用顺序。"""

from hashlib import sha256

import pytest
from aidev_rag.autochunk import AutoChunker, ChunkInput, ChunkStats
from aidev_rag.autochunk.prompts import COARSE_PROMPT, REFINE_PROMPT
from aidev_rag.image_text import ImageInput, ImageTextExtractor
from aidev_rag.image_text.prompts import INGEST_PROMPT, QUERY_PROMPT
from aidev_rag.runtime import LLMInvoker, LLMRequest, RuntimeHooks


def _digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _replay(responses: dict[str, str]) -> LLMInvoker:
    """切块只哈希文本，图生文额外拼入按顺序排列的图片，和协议录制端一致。"""

    def invoke(request: LLMRequest) -> str:
        return responses[_digest("\n".join((request.prompt, *request.images)))]

    return invoke


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        (COARSE_PROMPT, "f8fdd7cd764b2f157d0e5c147bbd8de59c36f291a2c7dbf48493d9f8dddad262"),
        (REFINE_PROMPT, "bfe5d11d3147435b153928a09798d8f430c8a1c7cfd0fac563bde6d5e73ad28f"),
        (INGEST_PROMPT, "5772610c1bece75f5d929edfa934c0eaadedd962cee6a53d4ec03a7abf6ba46b"),
        (QUERY_PROMPT, "937af878fcbb44722529656ec4df09299cc5d36cafe2426492fe133cc47cdc47"),
    ],
    ids=["coarse", "refine", "ingest", "query"],
)
def test_algorithm_prompt_snapshot(template, expected):
    """来自算法仓库的模板发生变化时，提醒评审核对模型行为与版本策略。"""
    assert _digest(template) == expected


def test_coarse_and_refine_replay():
    """粗切无切点，细切返回两个合规块；平台只需要注入一次请求的实现。"""
    first, second = "甲" * 1200, "乙" * 1200
    payload = f"<p000>{first}</p000>\n<p001>{second}</p001>"
    llm = _replay(
        {
            _digest(COARSE_PROMPT.format(input=payload)): "<split></split>",
            _digest(REFINE_PROMPT.format(input=payload)): "<split>p1</split>",
        }
    )
    result = AutoChunker().chunk(ChunkInput(first + "\n" + second), llm, RuntimeHooks(fatal_exceptions=(KeyError,)))
    assert [chunk.text for chunk in result.chunks] == [first, second]
    assert result.stats == ChunkStats(2, 0, 0)


def test_image_scenes_replay():
    """同图两种场景的请求分别匹配，不共享上下文或返回结果。"""
    uri = "data:image/png;base64,AA=="
    llm = _replay(
        {
            _digest(INGEST_PROMPT.replace("{context}", "登录") + "\n" + uri): "摘要：登录页面\n描述：账号输入框",
            _digest(QUERY_PROMPT + "\n" + uri): "摘要：登录截图\n描述：登录按钮",
        }
    )
    extractor = ImageTextExtractor()
    hooks = RuntimeHooks(fatal_exceptions=(KeyError,))
    assert extractor.describe(ImageInput(uri, "登录"), llm, hooks).description == "账号输入框"
    assert extractor.describe(ImageInput(uri, scene="query"), llm, hooks).description == "登录按钮"
