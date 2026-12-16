# -*- coding: utf-8 -*-
"""延迟工具目录（Catalog）。

目录保留一份可代理工具索引。预加载工具不进入延迟目录，但仍能恢复上轮已发起的代理调用。
快照在构造后不再变化：元工具实例不进入本类（不持有、不登记、不引用），
故本类与元工具、ToolNode 之间不存在任何反向依赖；调用方从 ``meta_tools`` 工厂取元工具二元组。
**是否启用延迟加载不在这里判定**：由装配层（``graph._prepare_agent_tools``）一次性决定，
只有在判定为启用时才会构造本类并安装目录中间件，本类不读任何配置。

目录文本的渲染由 `ToolDirectoryMiddleware` 负责，本类不承担任何 prompt 拼接职责。
"""

from __future__ import annotations

import copy
from typing import Any, List, Optional, Sequence

from langchain_core.tools import BaseTool


def _tool_name(tool: Any) -> str:
    try:
        name = getattr(tool, "name", "")
    except AttributeError:
        return ""
    return name if isinstance(name, str) else ""


class LazyToolCatalog:
    """延迟加载模式下的工具目录。

    仅延迟集合进入目录和 schema 查询。

    deferred_tools 是预加载前的候选集合。preloaded_names 从目录隐藏已直绑项，
    代理仍可通过索引找到它们。固定工具和元工具不进入索引。
    """

    def __init__(self, *, deferred_tools: Sequence[BaseTool], preloaded_names: frozenset[str] = frozenset()) -> None:
        self._by_name = {_tool_name(t): t for t in deferred_tools}
        self._preloaded = preloaded_names

    def is_deferred(self, name: str) -> bool:
        return name in self._by_name and name not in self._preloaded

    def deferred(self) -> List[BaseTool]:
        """延迟工具（描述进目录、schema 按需取）。"""
        return [tool for name, tool in self._by_name.items() if name not in self._preloaded]

    # ------------------------------------------------------------------
    # describe
    # ------------------------------------------------------------------
    def describe(self, names: Sequence[str]) -> List[dict]:
        """按名称返回工具的描述与完整参数 schema（不执行工具、不建立远程连接）。"""
        results: List[dict] = []
        for name in names:
            if not self.is_deferred(name):
                results.append({"name": name, "error": f"工具 {name} 不存在或当前不可见，无法获取参数定义"})
                continue
            tool = self._by_name[name]
            results.append(
                {
                    "name": name,
                    "description": getattr(tool, "description", "") or "",
                    "parameters": self.parameters_schema(tool),
                }
            )
        return results

    def executable(self, name: str) -> Optional[BaseTool]:
        """按当前可见范围解析代理目标，兼容恢复时热度变化。"""
        return self._by_name.get(name)

    @staticmethod
    def parameters_schema(tool: Any) -> dict:
        """工具的完整参数 JSON Schema（不实例化、不触发远程初始化）。

        ``args_schema`` 为 dict 时（MCP / 平台工具常见形态）原样深拷贝返回，required / $defs 不丢。
        """
        schema = getattr(tool, "tool_call_schema", None)
        if isinstance(schema, dict):
            return copy.deepcopy(schema)
        if schema is not None and hasattr(schema, "model_json_schema"):
            return schema.model_json_schema()
        args_schema = getattr(tool, "args_schema", None)
        if isinstance(args_schema, dict):
            return copy.deepcopy(args_schema)
        if isinstance(args_schema, type):
            return args_schema.model_json_schema()
        return {"type": "object", "properties": {}}
