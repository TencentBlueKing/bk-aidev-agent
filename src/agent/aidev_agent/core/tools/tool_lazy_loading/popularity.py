"""可丢弃的工具热度快照。每次执行独立收集，只有同步生产者访问存储。"""

from __future__ import annotations

import logging
from threading import Lock
from typing import Protocol, Sequence

from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from langgraph.types import Command

from aidev_agent.core.tools.ptc.tool import PTC_TOOL_NAME
from aidev_agent.packages.interrupt_manager import ASK_USER_QUESTION_TOOL_NAME

from .catalog import LazyToolCatalog

logger = logging.getLogger(__name__)

# 仅固定本次装配过滤后仍可见的工具，元工具已在外层预留名额。
PINNED_TOOL_NAMES = frozenset(
    {
        PTC_TOOL_NAME,
        ASK_USER_QUESTION_TOOL_NAME,
        "activate_skill",
        "read_file",
        "execute",
        "knowledge_retrieval",
    }
)


class ToolPopularityStore(Protocol):
    def get_scores(self, agent_code: str) -> dict[str, float]: ...
    def record_usage(self, agent_code: str, names: set[str]) -> None: ...


class ToolUsage:
    def __init__(self, store: ToolPopularityStore, agent_code: str):
        self.agent_code = agent_code
        self.store = store
        self._catalog: LazyToolCatalog | None = None
        self._used: set[str] = set()
        self._lock = Lock()

    def select(self, external: Sequence[BaseTool], builtin: Sequence[BaseTool], budget: int) -> LazyToolCatalog:
        """固定工具直接绑定，剩余内置和外部工具共用热度排名。"""
        tools = [*external, *builtin]
        candidates = [t for t in tools if t.name not in PINNED_TOOL_NAMES]
        pinned_count = len(tools) - len(candidates)
        slots = max(0, budget - pinned_count)
        default = frozenset(t.name for t in builtin)
        try:
            scores = self.store.get_scores(self.agent_code)
            ranked = sorted(
                (t.name for t in candidates if scores.get(t.name, 0) > 0),
                key=lambda name: (-scores[name], name),
            )
            # 冷启动和缓存故障沿用原内置绑定。已晋升的工具仍可恢复之前的代理请求。
            direct = frozenset(ranked[:slots]) if ranked else default
            self._catalog = LazyToolCatalog(deferred_tools=candidates, preloaded_names=direct)
            return self._catalog
        except Exception:
            logger.warning("Using default lazy tool selection", exc_info=True)
            self._catalog = None
            return LazyToolCatalog(deferred_tools=candidates, preloaded_names=default)

    def _remember(self, request, result):
        name = request.tool_call["name"]
        if self._catalog is not None and self._catalog.executable(name) is not None:
            messages = [result]
            if isinstance(result, Command) and isinstance(result.update, dict):
                messages = result.update.get("messages") or []
                if not isinstance(messages, (tuple, list)):
                    messages = [messages]
            if any(isinstance(m, ToolMessage) and m.status == "success" for m in messages):
                with self._lock:
                    self._used.add(name)
        return result

    def wrap(self, request, execute):
        return self._remember(request, execute(request))

    async def awrap(self, request, execute):
        return self._remember(request, await execute(request))

    def flush(self):
        with self._lock:
            names, self._used = self._used, set()
        if names:
            try:
                self.store.record_usage(self.agent_code, names)
            except Exception:
                logger.warning("Skipping tool popularity update", exc_info=True)
