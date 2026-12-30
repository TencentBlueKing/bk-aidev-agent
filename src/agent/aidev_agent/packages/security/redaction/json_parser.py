"""识别可独立解析的 JSON 文档、JSONL 和文本中嵌入的对象、数组。"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any


def _valid_json(text: str) -> bool:
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return False
    return True


def is_json_text(text: str) -> bool:
    """单个数值、布尔值或 null 直接按标量处理，避免递归解析自身。"""
    first = text.lstrip()[:1]
    if not first or first not in '{["-0123456789tfn':
        return False
    if first in '{["' and _valid_json(text):
        return True
    if "\n" not in text:
        return False
    records = 0
    for line in text.split("\n"):
        if line.strip():
            if not _valid_json(line):
                return False
            records += 1
    return records > 1


# 过滤普通的 [INFO]、宏变量等。括号配平只负责定位，语法由标准库判断。
_CONTAINER_START = re.compile(r'\{(?=\s*["}])|\[(?=\s*[\[\]{"tfn0-9-])')
_DELIMITER = re.compile(r'\\.|["\[\]{}]')


def _valid_container(text: str, start: int, end: int, children: list[tuple[int, int]]) -> bool:
    """已确认合法的子容器占据一个值的位置，校验外层时无需反复解析子树。"""
    if not children:
        return _valid_json(text[start:end])
    parts = []
    for left, right in children:
        parts.extend((text[start:left], "null"))
        start = right
    parts.append(text[start:end])
    return _valid_json("".join(parts))


def iter_json_fragments(text: str) -> Iterator[tuple[int, int]]:
    """返回互不重叠的最外层合法区间。无效或未闭合的外围文案不吞掉有效 JSON。"""
    cursor = 0
    while opening := _CONTAINER_START.search(text, cursor):
        fragments: list[tuple[int, int]] = []
        stack = [(opening.start(), 0)]
        invalid = -1
        quoted = False
        for match in _DELIMITER.finditer(text, opening.end()):
            token = match[0]
            if token == '"':
                quoted = not quoted
            elif not quoted and token in ("[", "{"):
                stack.append((match.start(), len(fragments)))
            elif not quoted and token in ("]", "}"):
                start, first = stack.pop()
                end = match.end()
                # 子容器不合法时其祖先也不合法。保留已核验的片段，不在每个开括号重扫。
                if start > invalid and _valid_container(text, start, end, fragments[first:]):
                    fragments[first:] = [(start, end)]
                else:
                    invalid = start
                if not stack:
                    cursor = end
                    break
        yield from fragments
        if stack:
            return


_JSON_TOKEN = re.compile(r"[^\s,:]")
_JSON_COLON = re.compile(r"\s*:\s*")


def iter_json_values(
    text: str, *, key_name: Callable[[str, Mapping[str, Any]], str] | None = None
) -> Iterator[tuple[int, int, tuple[str, ...], Any, Mapping[str, Any]]]:
    """迭代已校验 JSON/JSONL 的标量，保留原文区间和重复键。

    路径不含数组下标。各层键携带所属对象，等对象闭合后再解析标签，字段顺序不影响结果。
    同级容器仅记录键名，不复制子树。无 key_name 时返回原始键路径。
    """
    decoder = json.JSONDecoder()
    cursor = object_depth = 0
    stack: list[tuple[int, dict[str, Any]]] = []
    path: list[tuple[str, dict[str, Any]]] = []
    pending = []
    key = None
    while token := _JSON_TOKEN.search(text, cursor):
        start = token.start()
        char = text[start]
        cursor = start + 1
        if char in "[{":
            depth = len(path)
            if key is not None:
                siblings = stack[-1][1]
                siblings[key] = None
                path.append((key, siblings))
                key = None
            stack.append((depth, {}))
            if char == "{":
                object_depth += 1
        elif char in "]}":
            depth, _ = stack.pop()
            del path[depth:]
            if char == "}":
                object_depth -= 1
        else:
            value, cursor = decoder.raw_decode(text, start)
            if colon := _JSON_COLON.match(text, cursor):
                key = value
                cursor = colon.end()
                continue
            if key is None:
                fields = tuple(path)
            else:
                siblings = stack[-1][1]
                siblings[key] = value
                fields = (*path, (key, siblings))
                key = None
            pending.append((start, cursor, fields, value))
        # 根数组中每个对象可独立释放。数组中的标量沿用所属字段的同级对象。
        if not object_depth and pending:
            for left, right, fields, value in pending:
                keys = tuple(key_name(k, owner) if key_name else k for k, owner in fields)
                yield left, right, keys, value, fields[-1][1] if fields else {}
            pending.clear()
