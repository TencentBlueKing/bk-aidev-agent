"""用固定响应验证切块协议，不依赖网络、模型账号或业务文档。"""

import re
from unittest.mock import Mock, call

import pytest
from aidev_rag.exceptions import InvalidOptionsError, LLMCallError
from aidev_rag.protocols import (
    AutoChunkOptions,
    Chunk,
    ChunkInput,
    ChunkStats,
    LLMRequest,
    RuntimeHooks,
)
from aidev_rag.services.autochunk import AutoChunker
from aidev_rag.services.autochunk.prediction import parse_points
from aidev_rag.services.autochunk.prompts import COARSE_PROMPT

_DOCUMENT = ChunkInput("第一行文本\n第二行文本\n第三行文本", "手册.md")


def _chunker(**kwargs) -> AutoChunker:
    """用小阈值复现长文档的粗切和细切，无需引入外部样本。"""
    return AutoChunker(AutoChunkOptions(max_chunk_length=10, min_chunk_length=2, overflow_ratio=1, **kwargs))


@pytest.mark.parametrize("text", ["", "  \n\t", "\n\n"])
def test_empty_document(text):
    llm = Mock()
    result = AutoChunker().chunk(ChunkInput(text), llm)
    assert result.chunks == []
    assert result.stats == ChunkStats()
    llm.assert_not_called()


def test_short_sections_and_heading_paths():
    """短节直接输出；路径保留层级并截断，文末孤儿标题并入上一块。"""
    options = AutoChunkOptions(structure_max_level=2, max_chunk_path_entry_chars=5)
    doc = ChunkInput("前言\n# 部署\n准备\n## 配置中心使用说明\n内容\n# 附录", "部署手册.md")
    llm = Mock()
    result = AutoChunker(options).chunk(doc, llm)
    assert result.chunks == [
        Chunk(0, "前言", ["部署..."]),
        Chunk(1, "# 部署\n准备", ["部署...", "部署"]),
        Chunk(2, "## 配置中心使用说明\n内容\n# 附录", ["部署...", "部署", "配置..."]),
    ]
    llm.assert_not_called()


@pytest.mark.parametrize(
    ("raw", "points"),
    [
        ("<split>p1,p2,p1</split>", {1, 2}),
        ("说明 <split>p1；2，p999</split><split>3</split>", {1, 2, 3}),
        ("<split>p" + "9" * 5000 + "</split>", set()),
        ("<split></split>", set()),
        ("无法解析 p1", set()),
    ],
)
def test_parse_points(raw, points):
    assert parse_points(raw, range(1, 4)) == points


def test_coarse_retry_and_attempt_metrics(monkeypatch):
    sleep = Mock()
    monkeypatch.setattr("aidev_rag.packages.retry.time.sleep", sleep)
    check = Mock()
    attempts = []
    llm = Mock(side_effect=[OSError(), RuntimeError(), "<split>p1,p2</split>"])
    result = _chunker().chunk(_DOCUMENT, llm, RuntimeHooks(check_cancelled=check, on_llm_attempt=attempts.append))
    assert [c.text for c in result.chunks] == _DOCUMENT.text.splitlines()
    assert result.stats == ChunkStats(llm_calls=3)
    assert check.call_count == 6
    assert sleep.call_args_list == [call(5), call(10)]
    assert [(a.stage, a.attempt, a.status) for a in attempts] == [
        ("coarse", 1, "failed"),
        ("coarse", 2, "failed"),
        ("coarse", 3, "succeeded"),
    ]
    request = llm.call_args.args[0]
    assert request == LLMRequest(
        COARSE_PROMPT.format(input="<p000>第一行文本</p000>\n<p001>第二行文本</p001>\n<p002>第三行文本</p002>")
    )
    assert attempts[0].prompt_bytes == len(request.prompt.encode())


def test_exhausted_coarse_preserves_cause():
    error = OSError("网关错误")
    llm = Mock(side_effect=error)
    with pytest.raises(LLMCallError) as caught:
        _chunker(retry_backoff_seconds=0).chunk(_DOCUMENT, llm)
    assert llm.call_count == 3
    assert caught.value.__cause__ is error


def test_refine_fallback_and_no_parse_retry():
    """粗切格式错误不重试；细切调用失败耗尽，机械切分仍需保持正文。"""
    llm = Mock(side_effect=["无切点", OSError(), OSError(), OSError()])
    attempts = []
    result = _chunker(retry_backoff_seconds=0).chunk(_DOCUMENT, llm, RuntimeHooks(on_llm_attempt=attempts.append))
    assert result.stats == ChunkStats(4, 1, 0)
    assert [a.stage for a in attempts] == ["coarse", "refine", "refine", "refine"]
    assert "\n".join(c.text for c in result.chunks) == _DOCUMENT.text


@pytest.mark.parametrize("from_guard", [True, False])
def test_refine_cancellation_is_not_a_fallback(from_guard):
    error = TimeoutError("任务过期")
    llm = Mock(side_effect=["", error])
    guard = Mock(side_effect=[None, None, error]) if from_guard else None
    with pytest.raises(TimeoutError) as caught:
        _chunker().chunk(_DOCUMENT, llm, RuntimeHooks(check_cancelled=guard, fatal_exceptions=(TimeoutError,)))
    assert caught.value is error
    assert llm.call_count == (1 if from_guard else 2)


def test_byte_budget_and_ordered_batches():
    """每批只装得下一行。模拟逆序完成，返回仍按原序，指标在主流程汇总。"""
    budget = len(COARSE_PROMPT.format(input="<p000>第一行文本</p000>").encode())
    chunker = _chunker(model_context_tokens=budget, context_safety_margin=0, max_concurrency=2)
    calls = []

    def ordered(func, items, concurrency):
        calls.append((len(items), concurrency))
        return [func(item) for item in reversed(items)][::-1]

    llm = Mock(return_value="<split></split>")
    result = chunker.chunk(_DOCUMENT, llm, RuntimeHooks(map_ordered=ordered))
    assert calls == [(3, 2)]
    assert [c.text for c in result.chunks] == _DOCUMENT.text.splitlines()
    assert result.stats == ChunkStats(3, 0, 0)
    assert all(len(c.args[0].prompt.encode()) == budget for c in llm.call_args_list)


def test_single_oversized_line_skips_model_once():
    llm = Mock()
    doc = ChunkInput("超长" * 20)
    result = _chunker(model_context_tokens=100, context_safety_margin=0).chunk(doc, llm)
    assert result.stats == ChunkStats(0, 0, 1)
    assert result.chunks == [Chunk(i, "超长" * 5, ["未知文档"]) for i in range(4)]
    llm.assert_not_called()


@pytest.mark.parametrize(
    "text",
    [
        "# 示例\n## 内容\n甲乙丙丁戊己庚辛壬癸\n\n---\n正文。\n# 下一节\n结束",
        "+---+\n| 一 |\n+---+\n| 二 |\n+---+",
        "abcdef ghijkl. more words " * 10,
        "甲" * 2201,
    ],
)
def test_conservation_after_mechanical_and_hard_split(text):
    result = _chunker().chunk(ChunkInput(text), lambda request: "")
    assert [c.chunk_id for c in result.chunks] == list(range(len(result.chunks)))
    assert all(c.text.strip() and len(c.text) <= 10 for c in result.chunks)
    assert re.sub(r"\s", "", "".join(c.text for c in result.chunks)) == re.sub(r"\s", "", text)


def test_strategy():
    baseline = {
        "method": "autochunk",
        "prompt_language": "zh",
        "output": {"fields": ["chunk_id", "text", "chunk_path"]},
    }
    assert AutoChunker().strategy() == baseline
    options = AutoChunkOptions(model_context_tokens=32768, max_retries=0, max_concurrency=2)
    assert AutoChunker(options).strategy() == {**baseline, "params": {"model_context_tokens": 32768}}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_chunk_length": 10},
        {"min_chunk_length": -1},
        {"overflow_ratio": 0.5},
        {"max_retries": -1},
        {"max_concurrency": 0},
        {"model_context_tokens": 8960},
        {"max_chunk_path_entry_chars": 2},
    ],
)
def test_invalid_options(kwargs):
    with pytest.raises(InvalidOptionsError):
        AutoChunker(AutoChunkOptions(**kwargs))
