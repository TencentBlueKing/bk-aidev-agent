"""Model entry point and authorized Runtime-side tool invocation."""

from __future__ import annotations

import json
from functools import partial
from typing import Annotated, Any

from jsonschema import validators
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import BaseTool, InjectedToolArg, ToolException
from langgraph.prebuilt.tool_node import ToolRuntime
from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema
from referencing import Registry

from aidev_agent.core.tools.tool_lazy_loading.catalog import LazyToolCatalog
from aidev_agent.packages.interrupt_manager import is_approval_configured
from aidev_agent.utils.loop import run_coro_sync

from . import PTC_TOOL_NAME
from .protocol import RESERVED_ARGUMENTS, PtcError, encode
from .results import tool_result
from .session import ResultFinalizer

DISALLOWED_TOOLS = frozenset(
    {
        PTC_TOOL_NAME,
        "tool_call",
        "tool_describe",
        "execute",
        "ask_user_question",
        "Agent",
        "sendMessages",
        "activate_skill",
        "write_file",
        "edit_file",
    }
)


_BASE_DESCRIPTION = (
    "在隔离沙箱的全新 Python 进程中执行代码，一步编排多次工具调用。\n"
    "适用：循环/批量调用工具、在沙箱内过滤或聚合大量中间数据、后续调用参数依赖前序结果。"
    "单次工具调用即可完成的任务请直接调用该工具，不要使用本工具。\n"
    "用法：\n"
    "  from agent_tools import call, ToolCallError\n"
    '  value = call("<工具名>", {...})  # 参数按该工具的 schema 传入\n'
    "  # 工具返回 JSON 文本时 value 为解析后的对象，否则为字符串\n"
    "  # 调用失败抛出 ToolCallError，e.code 取值：TOOL_NOT_ALLOWED / INVALID_ARGUMENTS / "
    "TOOL_FAILED / INVALID_TOOL_RESULT\n"
    "  result = {...}  # 唯一回传给你的值，必须可 JSON 序列化（不含 NaN、datetime 等），请先裁剪聚合\n"
    "规则：\n"
    "- 同一时间只能运行一个 execute_python，并行调用会返回 EXECUTION_BUSY；需要多步时合并为一段脚本或顺序调用。\n"
    "- 每次执行都是新进程，变量不会跨调用保留；需要传入数据请使用 inputs 参数。\n"
    "- 不要传入由 Runtime 托管的参数（config、state、runtime、tool_call_id 及各类凭据）。\n"
    "- 需要审批、用户交互、子智能体、文件写入的工具在沙箱内不可调用。"
)


def render_ptc_description(executor: "PtcToolExecutor", *, lazy_loading: bool = False) -> str:
    """按绑定后的可调工具与预算渲染面向模型的中文描述，避免文案与实际配置脱节。"""
    settings = executor.settings
    names = "、".join(sorted(executor.tools)) or "（无）"
    lines = [
        _BASE_DESCRIPTION,
        f"限制：单次执行最多 {settings.max_tool_calls} 次工具调用、总时长 {settings.execution_seconds} 秒、"
        f"单次工具调用 {settings.tool_seconds} 秒、result 与单个工具返回值不超过 {settings.max_result_bytes // 1024} KB、"
        f"本会话最多执行 {settings.max_executions} 次。",
        f"沙箱内可调用的工具：{names}",
    ]
    if lazy_loading:
        lines.append("部分工具未直接展示参数 schema，调用前请先通过 tool_describe 查询其参数。")
    return "\n".join(lines)


class ExecutePythonInput(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    code: str = Field(
        description="Python 代码。通过 agent_tools.call(工具名, 参数字典) 调用工具，并把最终 JSON 结果赋值给变量 result。"
    )
    inputs: dict = Field(default_factory=dict, description="JSON 输入数据，在代码中以变量 inputs 访问。")
    runtime: Annotated[ToolRuntime, SkipJsonSchema(), InjectedToolArg] = None


class ExecutePythonTool(BaseTool):
    name: str = PTC_TOOL_NAME
    description: str = _BASE_DESCRIPTION
    args_schema: type[BaseModel] = ExecutePythonInput
    executor: Any = Field(exclude=True)
    finalize: ResultFinalizer | None = Field(default=None, exclude=True, repr=False)

    def _run(self, code: str, inputs: dict | None = None, runtime: Any = None):
        return run_coro_sync(lambda: self._arun(code, inputs, runtime))

    async def _arun(self, code: str, inputs: dict | None = None, runtime: Any = None):
        if runtime is None or not runtime.tool_call_id:
            raise ToolException("execute_python requires a Runtime-bound tool call")
        try:
            event = await self.executor.execute(
                runtime.tool_call_id, code, inputs or {}, runtime, finalize=self.finalize
            )
            return ToolMessage(
                content=json.dumps(event, ensure_ascii=False, allow_nan=False),
                name=self.name,
                tool_call_id=runtime.tool_call_id,
                status="success" if event["type"] == "finished" else "error",
            )
        except PtcError as error:
            raise ToolException(f"PTC {error.code}: {error}") from error


class PtcToolExecutor:
    """Same target instances, hooks and approvals as ToolNode; private messages."""

    def __init__(self, manager, settings, *, tool_node_factory):
        self.manager = manager
        self.settings = settings
        self._tool_node_factory = tool_node_factory
        self.tools = {}
        self.validators = {}
        self.node = None

    def bind(self, tools):
        self.tools = {
            tool.name: tool
            for tool in tools
            if tool.name not in DISALLOWED_TOOLS and not is_approval_configured(tool) and not tool.return_direct
        }
        self.validators = {}
        for name, tool in self.tools.items():
            schema = LazyToolCatalog.parameters_schema(tool)
            # Explicit registry prevents JSON Schema references from causing network I/O.
            validator = validators.validator_for(schema)
            validator.check_schema(schema)
            self.validators[name] = validator(schema, registry=Registry())
        self.node = self._tool_node_factory(list(self.tools.values()))

    async def execute(self, key, code, inputs, runtime, *, finalize: ResultFinalizer | None = None):
        execute_kwargs = runtime.config.get("configurable", {}).get("execute_kwargs")
        if getattr(execute_kwargs, "resume", None):
            raise PtcError("RESUME_UNSUPPORTED", "PTC does not yet support human-interrupt or cross-Worker resume")

        invoke = partial(self._invoke, runtime=runtime)
        return await self.manager.execute(key, code, inputs, invoke, runtime_state=runtime.state, finalize=finalize)

    async def _invoke(self, event, *, runtime):
        name, arguments = event["name"], event["arguments"]
        if name not in self.tools:
            return {
                "ok": False,
                "error": {"code": "TOOL_NOT_ALLOWED", "message": "Tool is not available to this PTC execution"},
            }
        forbidden = RESERVED_ARGUMENTS | {"authorization", "access_token", "app_secret", "x_bkapi_authorization"}
        if any(key.lower().replace("-", "_").split("__")[-1] in forbidden for key in arguments):
            return {
                "ok": False,
                "error": {"code": "INVALID_ARGUMENTS", "message": "Runtime-owned parameters cannot be supplied"},
            }
        try:
            encode(arguments, 64 * 1024)
            self.validators[name].validate(arguments)
        except Exception:
            return {
                "ok": False,
                "error": {"code": "INVALID_ARGUMENTS", "message": "Tool arguments do not match the schema"},
            }
        call = {"id": event["call_id"], "name": name, "args": arguments, "type": "tool_call"}
        state = {**runtime.state, "messages": [AIMessage(content="", tool_calls=[call])]}
        config = {
            **runtime.config,
            "metadata": {
                **runtime.config.get("metadata", {}),
                "parent_tool_call_id": runtime.tool_call_id,
                "ptc_internal": True,
            },
        }
        output = await self.node.ainvoke(state, config)
        messages = output.get("messages", []) if isinstance(output, dict) else []
        if len(messages) != 1:
            raise PtcError("UNSUPPORTED_RESULT", "PTC tool must return one ToolMessage")
        return tool_result(messages[0], max_bytes=self.settings.max_result_bytes)
