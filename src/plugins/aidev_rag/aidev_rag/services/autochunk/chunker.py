"""智能切块入口。模型只选切点，正文始终从原文切片得到。"""

from dataclasses import dataclass
from typing import Literal

from .prediction import Batch, batches, parse_points
from .prompts import COARSE_PROMPT, REFINE_PROMPT
from .structure import Document, partition
from ...enums import LLMStage
from ...exceptions import LLMCallError
from ...packages.retry import invoke
from ...protocols.autochunk import AutoChunkOptions, ChunkInput, ChunkResult, ChunkStats
from ...protocols.llm import LLMInvoker, LLMRequest, RuntimeHooks


@dataclass(frozen=True)
class _Prediction:
    """并发任务只返回自身的切点和指标，不能修改文档级计数器。"""

    points: set[int]
    stats: ChunkStats


class _Session:
    """单篇文档的处理过程。每次 chunk 创建新实例，避免多个任务之间共享状态。"""

    def __init__(self, doc: Document, llm: LLMInvoker, hooks: RuntimeHooks):
        self.doc = doc
        self.options = doc.options
        self.llm = llm
        self.hooks = hooks
        self.stats = ChunkStats()

    def _predict(self, batch: Batch, stage: Literal[LLMStage.COARSE, LLMStage.REFINE] = LLMStage.COARSE) -> _Prediction:
        """粗切调用失败使整篇失败；细切重试耗尽时，仅放弃本批模型切点。"""
        if batch.prompt is None:
            return _Prediction(set(), ChunkStats(context_overflow_skips=1))
        request = LLMRequest(prompt=batch.prompt)
        try:
            raw, calls = invoke(lambda: self.llm(request), request, stage, self.hooks, self.options, LLMCallError)
        except self.hooks.fatal_exceptions:
            raise
        except LLMCallError:
            if stage == LLMStage.COARSE:
                raise
            return _Prediction(set(), ChunkStats(self.options.max_retries + 1, refine_fallbacks=1))
        return _Prediction(parse_points(raw, batch.span), ChunkStats(llm_calls=calls))

    def _record(self, stats: ChunkStats) -> None:
        """仅从主流程按原文顺序累计，含模型失败的所有实际尝试。"""
        self.stats = ChunkStats(
            self.stats.llm_calls + stats.llm_calls,
            self.stats.refine_fallbacks + stats.refine_fallbacks,
            self.stats.context_overflow_skips + stats.context_overflow_skips,
        )

    def _pack(self, span: range, points: set[int]) -> list[range]:
        """将全部层级标题补为切点，避免模型在标题后切分导致标题落入上一块。"""
        points.update(i for i in span if i in self.doc.headings)
        return self.doc.merge(partition(span, points))

    def _refine(self, span: range) -> list[range]:
        """串行细切。先按模型建议重组，剩余超长部分退回符号行与长度切分。"""
        points: set[int] = set()
        for batch in batches(self.doc, span, REFINE_PROMPT):
            prediction = self._predict(batch, LLMStage.REFINE)
            self._record(prediction.stats)
            if batch.span.start != span.start:
                points.add(batch.span.start)
            points.update(prediction.points)
        if not points:
            return list(self.doc.mechanical(span))
        result = []
        for part in self._pack(span, points):
            if self.doc.size(part) > self.options.limit:
                result.extend(self.doc.mechanical(part))
            else:
                result.append(part)
        return result

    def _section(self, section: range) -> list[range]:
        """短章节直接输出，长章节按批粗切、节内合并，再细切超长块。"""
        if not any(self.doc.lines[i].strip() for i in section):
            return []
        if self.doc.size(section) - 1 <= self.options.limit:
            return [section]

        jobs = list(batches(self.doc, section, COARSE_PROMPT))
        if self.hooks.map_ordered and self.options.max_concurrency > 1 and len(jobs) > 1:
            predictions = self.hooks.map_ordered(self._predict, jobs, self.options.max_concurrency)
        else:
            predictions = [self._predict(job) for job in jobs]

        points: set[int] = set()
        skipped: set[int] = set()
        for job, prediction in zip(jobs, predictions, strict=True):
            self._record(prediction.stats)
            points.add(job.span.start)
            points.update(prediction.points)
            if job.prompt is None:
                skipped.add(job.span.start)

        refined = []
        for part in self._pack(section, points):
            if self.doc.size(part) <= self.options.limit:
                refined.append(part)
            elif skipped and any(i in skipped for i in part):
                # 单行超预算已在粗切计数，不能再用同一段发起细切。
                refined.extend(self.doc.mechanical(part))
            else:
                refined.extend(self._refine(part))
        return self.doc.merge(refined)

    def run(self) -> ChunkResult:
        """处理各节后统一收尾，保证全篇编号连续。"""
        spans = [part for section in self.doc.sections for part in self._section(section)]
        return ChunkResult(self.doc.chunks(spans), self.stats)


class AutoChunker:
    """按 Markdown 标题结构和模型预测的语义边界切分文档。"""

    def __init__(self, options: AutoChunkOptions | None = None):
        self.options = options or AutoChunkOptions()

    def strategy(self) -> dict:
        """返回协议规定的首版快照；仅输出会改变产物的非默认配置。"""
        strategy = {
            "method": "autochunk",
            "prompt_language": "zh",
            "output": {"fields": ["chunk_id", "text", "chunk_path"]},
        }
        defaults = AutoChunkOptions()
        keys = (
            "max_chunk_length",
            "min_chunk_length",
            "overflow_ratio",
            "structure_max_level",
            "model_context_tokens",
            "context_safety_margin",
            "max_chunk_path_entry_chars",
        )
        params = {
            key: getattr(self.options, key) for key in keys if getattr(self.options, key) != getattr(defaults, key)
        }
        if params:
            strategy["params"] = params
        return strategy

    def chunk(self, doc: ChunkInput, llm: LLMInvoker, hooks: RuntimeHooks | None = None) -> ChunkResult:
        """同步切分单篇文档。

        Args:
            doc: 平台已清理内嵌图片的 Markdown 原文和文件名。
            llm: 发起一次模型请求并返回文本的回调，平台侧无需重试。
            hooks: 可选的取消检查、有序并发和指标回调。

        Returns:
            按原文排序的分块及本次统计。
        """
        return _Session(Document(doc, self.options), llm, hooks or RuntimeHooks()).run()
