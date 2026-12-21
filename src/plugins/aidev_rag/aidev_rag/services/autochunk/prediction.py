"""切分点预测：精确计算请求预算，校验模型返回的全文段落编号。"""

import re
from collections.abc import Iterator
from dataclasses import dataclass

from .structure import Document

_STRICT = re.compile(r"<split>\s*(p\d+(?:\s*,\s*p\d+)*)?\s*</split>", re.IGNORECASE)
_BLOCK = re.compile(r"<split>(.*?)</split>", re.IGNORECASE | re.DOTALL)
_SEPARATOR = re.compile(r"[,，;；、\s]+")
_TOKEN = re.compile(r"p?(\d+)", re.IGNORECASE)


@dataclass(frozen=True)
class Batch:
    """单批原文区间和完整请求。单行本身超预算时不生成请求。"""

    span: range
    prompt: str | None


def batches(doc: Document, span: range, template: str) -> Iterator[Batch]:
    """按 UTF-8 字节分批。预留模板开销，并优先让下一批从标题开始。"""
    budget = doc.options.budget - len(template.format(input="").encode("utf-8"))
    entries = [f"<p{i:03d}>{doc.lines[i]}</p{i:03d}>" for i in span]
    sizes = [len(entry.encode("utf-8")) for entry in entries]
    start = 0
    while start < len(entries):
        if sizes[start] > budget:
            yield Batch(span[start : start + 1], None)
            start += 1
            continue
        end = start
        heading = start
        used = 0
        while end < len(entries):
            # 只有行间才有换行符，正好填满预算的单行仍可发送。
            cost = sizes[end] + int(end > start)
            if used + cost > budget:
                break
            if span[end] in doc.headings:
                heading = end
            used += cost
            end += 1
        if end < len(entries) and heading > start:
            end = heading
        yield Batch(span[start:end], template.format(input="\n".join(entries[start:end])))
        start = end


def parse_points(raw: str, span: range) -> set[int]:
    """先认标准标签，再兼容多个标签、全角分隔符及省略 p 的编号。

    仅接受当前批次内的行号。模型输出不可解析时按无切点处理，不重试、不补写正文。
    """
    match = _STRICT.fullmatch(raw.strip())
    blocks = [match[1] or ""] if match else _BLOCK.findall(raw)
    points = set()
    for block in blocks:
        for token in _SEPARATOR.split(block):
            if item := _TOKEN.fullmatch(token):
                # 先过滤不可能属于本批的超长数字，避免 int 的字符串长度限制。
                digits = item[1].lstrip("0") or "0"
                if len(digits) <= len(str(span.stop)) and (point := int(digits)) in span:
                    points.add(point)
    return points
