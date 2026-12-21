"""按全文行号维护结构。所有区间均为左闭右开，切点行属于下一块。"""

import math
import re
from collections.abc import Iterable, Iterator
from itertools import accumulate, pairwise

from ...protocols.autochunk import AutoChunkOptions, Chunk, ChunkInput

_HEADING = re.compile(r"^(#{1,6})\s+(.+)$")
_CONTENT = re.compile(r"[a-zA-Z0-9\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_SEPARATORS = ("\n\n", "\n", "。", "！", "？", "；", ". ", "! ", "? ", "; ", " ")


def partition(span: range, points: Iterable[int]) -> list[range]:
    """去掉边界和重复切点，确保分块无重叠、无缺口。"""
    cuts = sorted({span.start, span.stop, *(p for p in points if p in span)})
    return [range(start, stop) for start, stop in pairwise(cuts)]


def _hard_split(text: str, limit: int) -> Iterator[str]:
    """单行仍然超长时，在窗口后半段依次找空行、换行、句末标点和空格。"""
    start = 0
    while len(text) - start > limit:
        end = start + limit
        for separator in _SEPARATORS:
            pos = text.rfind(separator, start + limit // 2, end)
            if pos >= 0:
                end = pos + len(separator)
                break
        if part := text[start:end].rstrip():
            yield part
        start = end
        while start < len(text) and text[start].isspace():
            start += 1
    if text[start:].strip():
        yield text[start:]


class Document:
    """一篇文档的只读索引。并行预测时只读这些索引，统计值由主流程汇总。"""

    def __init__(self, doc: ChunkInput, options: AutoChunkOptions):
        self.options = options
        self.lines = doc.text.split("\n")
        # 每行额外计一个换行，与算法仓库的合并阈值一致；实际文本少一个末尾换行。
        self.offsets = list(accumulate((len(line) + 1 for line in self.lines), initial=0))
        self.headings: dict[int, int] = {}
        self.paths: list[tuple[str, ...]] = []
        self.sections: list[range] = []
        self._index_headings(doc.doc_name or "未知文档")

    def _index_headings(self, name: str) -> None:
        """预切章节并记录每行生效的路径；更深层的标题只作为候选切点。"""
        stack = {0: name}
        starts = []
        for index, line in enumerate(self.lines):
            if match := _HEADING.match(line.strip()):
                level = len(match[1])
                self.headings[index] = level
                if level <= self.options.structure_max_level:
                    starts.append(index)
                    # 新标题覆盖同级标题并清除它的子节点，保留上级路径。
                    stack = {depth: title for depth, title in stack.items() if depth < level}
                    stack[level] = match[2].strip()
            self.paths.append(tuple(stack.values()))
        self.sections = partition(range(len(self.lines)), starts)

    def size(self, span: range) -> int:
        """通过前缀和计算区间合并长度，避免反复拼接正文。"""
        return self.offsets[span.stop] - self.offsets[span.start]

    def _heading_only(self, span: range) -> bool:
        """只有空白行不算孤儿标题。"""
        found = False
        for index in span:
            if self.lines[index].strip():
                if index not in self.headings:
                    return False
                found = True
        return found

    def _path(self, span: range) -> tuple[str, ...]:
        """归属取首个正文行的路径；纯标题块归属到最后一个有效标题。"""
        for index in span:
            if index not in self.headings and self.lines[index].strip():
                return self.paths[index]
        return self.paths[span.stop - 1]

    def _can_merge(self, left: range, right: range) -> bool:
        """孤立标题向后绑定正文；普通正文只能在同一章节和长度上限内合并。"""
        if self._heading_only(left):
            return True
        if self._heading_only(right) or self.size(left) + self.size(right) > self.options.limit:
            return False
        return self._path(left) == self._path(right)

    def merge(self, spans: list[range]) -> list[range]:
        """节内向后贪心合并；过短的尾块再尝试回并，不跨越标题边界。"""
        merged: list[range] = []
        index = 0
        while index < len(spans):
            current = spans[index]
            index += 1
            while index < len(spans) and self._can_merge(current, spans[index]):
                current = range(current.start, spans[index].stop)
                index += 1
            if merged and self.size(current) < self.options.min_chunk_length and self._can_merge(merged[-1], current):
                merged[-1] = range(merged[-1].start, current.stop)
            else:
                merged.append(current)
        return merged

    def _pack(self, span: range, segments: Iterable[range], enforce_limit: bool) -> Iterator[range]:
        """按目标平均长度打包，避免切出很短的尾巴。整行超过限制交给最终硬切。"""
        size = self.size(span)
        count = math.ceil(size / self.options.limit)
        target = size / count
        start = span.start
        emitted = 0
        for segment in segments:
            current_size = self.offsets[segment.start] - self.offsets[start]
            reached_target = current_size >= target and emitted < count - 1
            would_overflow = enforce_limit and current_size + self.size(segment) > self.options.limit
            if start < segment.start and (reached_target or would_overflow):
                yield range(start, segment.start)
                emitted += 1
                start = segment.start
        yield range(start, span.stop)

    def mechanical(self, span: range) -> Iterator[range]:
        """先在空行、表格分隔线等符号行之前切分，再对超长片段按整行均分。"""
        segments = partition(span, (i for i in span if not _CONTENT.search(self.lines[i])))
        for group in self._pack(span, segments, enforce_limit=True):
            if self.size(group) <= self.options.limit:
                yield group
            else:
                yield from self._pack(group, (range(i, i + 1) for i in group), enforce_limit=False)

    def chunks(self, spans: list[range]) -> list[Chunk]:
        """跨节收拢文末孤儿标题，实施字符硬上限，最后按非空输出连续编号。"""
        merged: list[range] = []
        for span in spans:
            if merged and self._heading_only(span):
                merged[-1] = range(merged[-1].start, span.stop)
            else:
                merged.append(span)
        result = []
        cap = self.options.max_chunk_path_entry_chars
        for span in merged:
            path = [title if len(title) <= cap else title[: cap - 3] + "..." for title in self._path(span)]
            text = "\n".join(self.lines[span.start : span.stop])
            for part in _hard_split(text, self.options.limit):
                result.append(Chunk(len(result), part, path.copy()))
        return result
