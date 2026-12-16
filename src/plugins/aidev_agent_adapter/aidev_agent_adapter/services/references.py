"""在内置 MCP 与 AG-UI 之间传递本轮引用，契约对齐 SDK core.citations 和 reference_documents。"""

import re
import secrets
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from ag_ui.core import CustomEvent

from ..exceptions import PlatformError

_SOURCE = re.compile(r"^来源链接：([^\n]+)", re.MULTILINE)
_PREVIEW = "/agent-develop/knowledgebase"
_INSTRUCTION = (
    "引用规则：仅在使用检索知识的事实句末标注对应编号，如 [1] 或 [1][2]。"
    "不要编造编号或引用不相关内容，无依据时说明知识库未提及。系统会展示引用文档，无需另列链接。"
)


def _url(value: object) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    try:
        parts = urlsplit(value)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") and not (value.startswith("/") and not value.startswith("//")):
        return ""
    if "\\" in value or parts.username is not None or (parts.scheme and not parts.hostname):
        return ""
    prefix, route, suffix = parts.path.rpartition(_PREVIEW)
    if route and (not suffix or suffix.startswith("/")):
        return urlunsplit(parts._replace(path=prefix.rstrip("/") + route + suffix))
    return value


@dataclass
class References:
    """与一次 prompt 同寿命。只为平台返回的来源编号，不从模型文本或通用工具输出生成链接。"""

    emit: Callable[[CustomEvent], None] | None = None
    numbers: dict[str, int] = field(default_factory=dict)
    active: bool = True

    def _emit(self, name: str, value, data: dict) -> None:
        if self.active and self.emit:
            self.emit(
                CustomEvent(name=name, value=value, raw_event={"event": "on_custom_event", "name": name, "data": data})
            )

    @contextmanager
    def retrieval(self) -> Iterator[None]:
        self._emit("knowledge_rag_start", {}, {})
        try:
            yield
        finally:
            self._emit("knowledge_rag_end", {}, {})

    def result(self, result: dict, started: float) -> dict:
        passages = result.get("passages") or []
        links = {}
        for source in result.get("sources") or []:
            if not isinstance(source, dict):
                continue
            path, preview = _url(source.get("path")), _url(source.get("preview_path"))
            if _PREVIEW in urlsplit(path).path and _PREVIEW not in urlsplit(preview).path:
                path, preview = preview, path
            identity = path or preview
            if not identity or not passages:
                continue
            title = next(
                (
                    source[k]
                    for k in ("display_name", "title", "file_name")
                    if isinstance(source.get(k), str) and source[k].strip()
                ),
                identity,
            )
            links.setdefault(identity, (title, path, preview))
        # 同一来源可能用原文或预览链接标注片段。共享的预览地址不能唯一定位文档。
        aliases = {}
        for identity, (_, _, preview) in links.items():
            if preview:
                aliases.setdefault(preview, set()).add(identity)
        numbered = []
        for passage in passages:
            match = _SOURCE.search(passage) if isinstance(passage, str) else None
            link = _url(match[1]) if match else ""
            if link not in links and len(aliases.get(link, ())) == 1:
                link = next(iter(aliases[link]))
            if link in links:
                number = self.numbers.setdefault(link, len(self.numbers) + 1)
                passage = f"引用编号：[{number}]\n{passage}"
            numbered.append(passage)

        display, raw = [], []
        for identity, (title, path, preview) in links.items():
            number = self.numbers.get(identity)
            metadata = {"display_name": title, "path": path, "preview_path": preview}
            saved = {"name": title, "url": path, "originFile": preview}
            if number:
                saved["citation_index"] = number
            raw.append(saved)
            display.append(
                {
                    **saved,
                    "name": f"[{number}] {title}" if number else title,
                    "url": preview or path,
                    "originFile": path if preview and path != preview else "",
                    "metadata": metadata,
                }
            )
        self._emit(
            "knowledge_rag_result",
            display,
            {
                "message_id": uuid4().hex,
                "duration": round((time.monotonic() - started) * 1000, 1),
                "data": raw,
            },
        )
        if "sources" not in result:
            return result
        return {
            **result,
            "passages": numbered,
            "reference_documents": display,
            **({"citation_instruction": _INSTRUCTION} if numbered != passages else {}),
        }


class ReferenceTurns:
    """同一 HTTP MCP 服务可能同时接收多个会话的调用。关联码只在当前轮有效，不作为授权凭证。"""

    def __init__(self) -> None:
        self._active: dict[str, References] = {}

    @contextmanager
    def bind(self, emit: Callable[[CustomEvent], None]) -> Iterator[str]:
        key = secrets.token_hex(8)
        refs = self._active[key] = References(emit)
        try:
            yield key
        finally:
            refs.active = False
            del self._active[key]

    def resolve(self, key: object) -> References:
        if not isinstance(key, str) or key not in self._active:
            raise PlatformError("unknown knowledge reference scope")
        return self._active[key]
