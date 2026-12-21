"""契约回放与公共门面导入校验：锁死模板指纹，核验新分层路径与原有协议完全一致。"""

from dataclasses import fields
from hashlib import sha256

import aidev_rag
import pytest
from aidev_rag.enums import ImageScene, LLMAttemptStatus, LLMStage
from aidev_rag.exceptions import AIDevRAGError, InvalidOptionsError, LLMCallError
from aidev_rag.protocols import (
    BLANK_IMAGE_TEXT,
    AutoChunkOptions,
    Chunk,
    ChunkInput,
    ChunkResult,
    ChunkStats,
    ImageDescription,
    ImageInput,
    ImageTextOptions,
    LLMInvoker,
    LLMRequest,
    OrderedMap,
    RetryOptions,
    RuntimeHooks,
)
from aidev_rag.services.autochunk import AutoChunker
from aidev_rag.services.autochunk.prompts import COARSE_PROMPT, REFINE_PROMPT
from aidev_rag.services.image_text import ImageTextExtractor
from aidev_rag.services.image_text.prompts import INGEST_PROMPT, QUERY_PROMPT
from aidev_rag.telemetry import LLMAttempt


def _digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _replay(responses: dict[str, str]) -> LLMInvoker:
    """切块只哈希文本，图生文额外拼入按顺序排列的图片，和协议录制端一致。"""

    def invoke(request: LLMRequest) -> str:
        return responses[_digest("\n".join((request.prompt, *request.images)))]

    return invoke


def test_facade_imports_and_protocol_field_order():
    """校验包根极简、分层门面导出完整，且所有协议 dataclass 字段顺序不变。"""
    assert not hasattr(aidev_rag, "AutoChunker")
    assert not hasattr(aidev_rag, "ImageTextExtractor")
    assert not hasattr(aidev_rag, "LLMRequest")
    assert OrderedMap is not None and RetryOptions is not None and BLANK_IMAGE_TEXT == "无可提取的有效信息。"
    assert issubclass(InvalidOptionsError, AIDevRAGError) and issubclass(LLMCallError, AIDevRAGError)
    assert [f.name for f in fields(LLMRequest)] == ["prompt", "images", "temperature", "enable_thinking", "max_tokens"]
    assert [f.name for f in fields(LLMAttempt)] == ["stage", "attempt", "status", "duration_seconds", "prompt_bytes"]
    assert [f.name for f in fields(RuntimeHooks)] == [
        "check_cancelled",
        "fatal_exceptions",
        "map_ordered",
        "on_llm_attempt",
    ]
    assert [f.name for f in fields(ChunkInput)] == ["text", "doc_name"]
    assert [f.name for f in fields(Chunk)] == ["chunk_id", "text", "chunk_path"]
    assert [f.name for f in fields(ChunkStats)] == ["llm_calls", "refine_fallbacks", "context_overflow_skips"]
    assert [f.name for f in fields(ChunkResult)] == ["chunks", "stats"]
    assert [f.name for f in fields(AutoChunkOptions)] == [
        "max_chunk_length",
        "min_chunk_length",
        "overflow_ratio",
        "structure_max_level",
        "model_context_tokens",
        "context_safety_margin",
        "max_chunk_path_entry_chars",
        "max_retries",
        "retry_backoff_seconds",
        "max_concurrency",
    ]
    assert [f.name for f in fields(ImageInput)] == ["image", "context", "scene"]
    assert [f.name for f in fields(ImageDescription)] == ["summary", "description"]
    assert [f.name for f in fields(ImageTextOptions)] == [
        "max_context_chars",
        "max_tokens",
        "max_retries",
        "retry_backoff_seconds",
    ]
    assert LLMStage.COARSE == "coarse" and LLMAttemptStatus.SUCCEEDED == "succeeded" and ImageScene.INGEST == "ingest"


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
