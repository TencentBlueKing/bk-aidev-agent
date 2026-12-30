"""已识别值的传播规则。值只保存在当前运行时，不写入配置、消息属性或日志。"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from string import ascii_letters, digits

from .fields import assigned_field, is_metadata
from .findings import Finding

_WORD_CHARS = frozenset(ascii_letters + digits + "_-")
_SINGLE_CASE = re.compile(r"[a-z]+|[A-Z]+")
_TITLE_WORD = re.compile(r"[A-Z][a-z]*")
_PIN = re.compile(r"0*([1-9][0-9]{3,})")
_LONG_NUMBER = re.compile(r"\d{6,}(?:\.0)?")


def is_distinct(value: str) -> bool:
    """单一大小写的 ASCII 短词常见于文件名和环境名，需要更长才跨调用传播。"""
    return len(value) >= 12 or (len(value) >= 6 and not _SINGLE_CASE.fullmatch(value))


class SensitiveValues:
    """匹配完整标量和文本片段。JSON 键及占位符不参与匹配。"""

    def __init__(self, values: Iterable[str | int], truncated: frozenset[tuple[str, ...]] = frozenset()):
        self._truncated = truncated
        # 保留整数来源的类型。字符串 PIN 去掉前导零后至少四位才匹配数值形式。
        values = frozenset(values)
        # 每个值只保存一种匹配策略，避免额外维护一组组分类集合。
        self._kinds: dict[str, str] = dict.fromkeys(filter(None, map(str, values)), "literal")
        for value in values:
            item = str(value)
            if isinstance(value, int):
                self._kinds[item] = "number"
            if pin := _PIN.fullmatch(item):
                self._kinds[pin[1]] = self._kinds[pin[1] + ".0"] = "number"

        self._by_length: dict[int, set[str]] = {}
        for item, kind in self._kinds.items():
            self._by_length.setdefault(len(item), set()).add(item)
            # 长数字在统计字段中也受保护。普通短词、短数字和首字母大写的单词需检查边界。
            if _LONG_NUMBER.fullmatch(item):
                self._kinds[item] = "long_number"
            elif kind == "literal":
                if not is_distinct(item):
                    self._kinds[item] = "short_text"
                elif _TITLE_WORD.fullmatch(item):
                    self._kinds[item] = "title_word"

    def __bool__(self):
        return bool(self._kinds)

    def exact_match(self, text: str) -> Finding | None:
        if text in self._kinds:
            return Finding(0, len(text), "derived", "credential", "exact", 100)
        return None

    def _occurrences(self, text: str) -> Iterator[tuple[int, int]]:
        """同长度的大批票据只遍历文本一次。少量长值使用 str.find 避免大量长切片。"""
        for size, values in self._by_length.items():
            if size > len(text):
                continue
            if len(values) > size:
                for i in range(len(text) - size + 1):
                    if text[i : i + size] in values:
                        yield i, i + size
            else:
                for value in values:
                    offset = 0
                    while (i := text.find(value, offset)) >= 0:
                        yield i, i + size
                        offset = i + size

    def _is_token(self, text: str, start: int, end: int) -> bool:
        """长数字不拆分连续数位。短词还要避开标识符、版本号、文件名和统计字段。"""
        kind = self._kinds[text[start:end]]
        if kind == "long_number":
            return not (text[max(0, start - 1) : start].isdecimal() or text[end : end + 1].isdecimal())
        if kind == "literal":
            return True
        # 句末的点是边界，文件名和版本号中连接单词的点则要看相邻字符。
        left = text[max(0, start - 2) : start].removesuffix(".")[-1:]
        right = text[end : end + 2].removeprefix(".")[:1]
        return left not in _WORD_CHARS and right not in _WORD_CHARS and not is_metadata(assigned_field(text, start))

    def scan(self, text: str, path: tuple[str, ...], *, numeric: bool) -> list[Finding]:
        if exact := self.exact_match(text):
            kind = self._kinds[text]
            if numeric and kind == "short_text":
                return []
            state = text.casefold() in {"true", "false", "null"}
            ambiguous = numeric or state or kind == "number" or text.isdecimal()
            if ambiguous and kind != "long_number" and path and is_metadata(path[-1]):
                return []
            return [exact]
        if numeric:
            return []
        matches = []
        if path in self._truncated and (cut := _cutoff(text, self._kinds)) is not None:
            matches.append(Finding(cut, len(text), "derived.cut", "credential", "exact", 100))
        for start, end in self._occurrences(text):
            if self._is_token(text, start, end):
                matches.append(Finding(start, end, "derived", "registered_secret", "exact", 100))
        return matches


def _cutoff(text: str, values: Iterable[str]) -> int | None:
    """只对确定被截断的输出查找后缀。前缀函数保证重复字符不导致反复回溯。"""
    tail = text.removesuffix("\ufffd")
    overlap = 0
    for value in values:
        size = min(len(tail), len(value) - 1)
        if size <= overlap or value[0] not in tail[-size:]:
            continue
        # 计算值前缀与输出末尾的最长重合。哨兵与任意字符串字符均不相等。
        seq = [*value[:size], None, *tail[-size:]]
        prefix = [0] * len(seq)
        matched = 0
        for i in range(1, len(seq)):
            while matched and seq[matched] != seq[i]:
                matched = prefix[matched - 1]
            if seq[matched] == seq[i]:
                matched += 1
            prefix[i] = matched
        overlap = max(overlap, matched)
    return len(tail) - overlap if overlap else None
