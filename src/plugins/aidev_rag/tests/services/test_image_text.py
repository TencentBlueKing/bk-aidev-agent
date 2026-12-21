"""图生文协议样例。仅使用构造的占位输入，验证 SDK 不读取或解码图片。"""

from unittest.mock import Mock

import pytest
from aidev_rag.enums import ImageScene
from aidev_rag.exceptions import InvalidOptionsError, LLMCallError
from aidev_rag.protocols import (
    BLANK_IMAGE_TEXT,
    ImageDescription,
    ImageInput,
    ImageTextOptions,
    LLMRequest,
    RuntimeHooks,
)
from aidev_rag.services.image_text import ImageTextExtractor
from aidev_rag.services.image_text.prompts import INGEST_PROMPT, QUERY_PROMPT

_URI = "data:image/png;base64,AA=="
_TEXT = "摘要：任务状态\n描述：任务名称：发布；状态：成功"


def test_ingest_request_and_cache():
    context = "文" * 4000
    image = ImageInput(_URI, context + "被截断")
    extractor = ImageTextExtractor()
    llm = Mock(return_value="  摘要： 任务状态 \n描述： 任务名称：发布；状态：成功  ")
    attempts = []
    ordered = Mock()
    result = extractor.describe(image, llm, RuntimeHooks(map_ordered=ordered, on_llm_attempt=attempts.append))
    request = LLMRequest(INGEST_PROMPT.replace("{context}", context), (_URI,), max_tokens=2048)
    llm.assert_called_once_with(request)
    ordered.assert_not_called()
    assert attempts[0].stage == "describe"
    assert attempts[0].prompt_bytes == len(request.prompt.encode())
    assert result.usable and result.as_text() == _TEXT
    assert extractor.strategy() == {"prompt_revision": "image-semantics-20260813-v1"}
    assert extractor.cache_identity(image) == f"image-semantics-20260813-v1:{_URI}:{context}"
    assert extractor.cache_identity(image) == extractor.cache_identity(ImageInput(_URI, context))


@pytest.mark.parametrize("scene", ["query", ImageScene.QUERY])
def test_query_uses_two_line_prompt_without_context(scene):
    """纯图片返回两行；用户问题和“图片信息”前缀均由平台拼接。"""
    llm = Mock(return_value=_TEXT)
    image = ImageInput(_URI, scene=scene)
    extractor = ImageTextExtractor()
    result = extractor.describe(image, llm)
    llm.assert_called_once_with(LLMRequest(QUERY_PROMPT, (_URI,), max_tokens=2048))
    assert result == ImageDescription("任务状态", "任务名称：发布；状态：成功")
    assert result.as_text() == _TEXT
    assert extractor.cache_identity(image) == f"image-semantics-20260813-v1:{_URI}:"


def test_invalid_scene_raises():
    with pytest.raises(InvalidOptionsError):
        ImageTextExtractor().describe(ImageInput(_URI, scene="unknown"), Mock())  # type: ignore[arg-type]


def test_blank_is_valid_and_not_retried():
    llm = Mock(return_value=f"摘要：{BLANK_IMAGE_TEXT}\n描述：{BLANK_IMAGE_TEXT}")
    result = ImageTextExtractor().describe(ImageInput(_URI), llm)
    assert not result.usable
    llm.assert_called_once()


@pytest.mark.parametrize("first", ["只有描述", "摘要： \n描述：内容", _TEXT + "\n解释", OSError("请求失败")])
def test_retry_bad_response(first):
    attempts = []
    check = Mock()
    llm = Mock(side_effect=[first, _TEXT])
    hooks = RuntimeHooks(on_llm_attempt=attempts.append, check_cancelled=check)
    result = ImageTextExtractor().describe(ImageInput(_URI), llm, hooks)
    assert result.as_text() == _TEXT
    assert [(a.attempt, a.status) for a in attempts] == [(1, "failed"), (2, "succeeded")]
    assert check.call_count == 3


def test_retry_exhausted():
    llm = Mock(return_value="描述：缺少摘要")
    with pytest.raises(LLMCallError) as caught:
        ImageTextExtractor().describe(ImageInput(_URI), llm)
    assert isinstance(caught.value.__cause__, ValueError)
    assert llm.call_count == 2


def test_fatal_timeout_propagates():
    error = TimeoutError("预算耗尽")
    llm = Mock(side_effect=error)
    with pytest.raises(TimeoutError) as caught:
        ImageTextExtractor().describe(ImageInput(_URI), llm, RuntimeHooks(fatal_exceptions=(TimeoutError,)))
    assert caught.value is error
    llm.assert_called_once()


def test_evidence_format_and_cache_restore():
    cached = {"summary": "任务状态", "description": "任务名称：发布；状态：成功"}
    result = ImageDescription(**cached)
    blank = ImageDescription("空白", BLANK_IMAGE_TEXT)
    extractor = ImageTextExtractor()
    assert extractor.inline_evidence(result) == f"\n<图片信息>{_TEXT}</图片信息>\n"
    assert extractor.append_evidence("正文", []) == "正文"
    assert (
        extractor.append_evidence("正文", [result, blank])
        == f"正文\n图片信息：\n{_TEXT}\n摘要：空白\n描述：{BLANK_IMAGE_TEXT}"
    )


def test_only_output_options_change_identity():
    image = ImageInput(_URI, "上下文")
    default = ImageTextExtractor()
    faster = ImageTextExtractor(ImageTextOptions(max_retries=0))
    changed = ImageTextExtractor(ImageTextOptions(max_context_chars=2, max_tokens=1024))
    assert faster.strategy() == default.strategy()
    assert faster.cache_identity(image) == default.cache_identity(image)
    assert changed.strategy()["params"] == {"max_context_chars": 2, "max_tokens": 1024}
    assert changed.cache_identity(image) != default.cache_identity(image)
    assert changed.cache_identity(image).endswith(":上下")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_context_chars": 0},
        {"max_tokens": -1},
        {"max_retries": -2},
        {"retry_backoff_seconds": -1},
    ],
)
def test_invalid_options(kwargs):
    with pytest.raises(InvalidOptionsError):
        ImageTextExtractor(ImageTextOptions(**kwargs))
