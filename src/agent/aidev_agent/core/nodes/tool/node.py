# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making
蓝鲸智云 - AIDev (BlueKing - AIDev) available.
Copyright (C) 2025 THL A29 Limited,
a Tencent company. All rights reserved.
Licensed under the MIT License (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
either express or implied. See the License for the
specific language governing permissions and limitations under the License.
We undertake not to change the open source license (MIT license) applicable
to the current version of the project delivered to anyone in the future.
"""

import logging
from collections.abc import Awaitable, Sequence
from inspect import signature
from typing import Callable, Union, get_type_hints

from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from langchain_core.tools import tool as create_tool
from langgraph.errors import GraphBubbleUp
from langgraph.prebuilt import ToolNode
from langgraph.prebuilt.tool_node import (
    TOOL_CALL_ERROR_TEMPLATE,
    AsyncToolCallWrapper,
    ToolCallRequest,
    ToolCallWrapper,
)
from langgraph.types import Command

from aidev_agent.config import BKAI_TOOL_LOOP_FEEDBACK_ROUNDS, BKAI_TOOL_LOOP_REPEAT_LIMIT
from aidev_agent.core.hook.runner import HookRunner
from aidev_agent.pydantic_models import SecuritySettings
from aidev_agent.utils.tool_result import is_error_content

from .approval_wrapper import itsm_approval_async_wrapper, itsm_approval_sync_wrapper
from .deduplication import KnowledgeToolNode, deduplicate_async, deduplicate_sync
from .hook_wrapper import (
    build_tool_post_async_wrapper,
    build_tool_post_sync_wrapper,
    build_tool_pre_async_wrapper,
    build_tool_pre_sync_wrapper,
)
from .json_repair_wrapper import json_repair_on_error_async_wrapper, json_repair_on_error_sync_wrapper
from .loop_guard import (
    LoopGuardPolicy,
    ToolLoopTerminationError,
    build_loop_guard_async_wrapper,
    build_loop_guard_sync_wrapper,
)
from .pydantic_models import ToolNodeSettings
from .result_limit_wrapper import build_result_limit_async_wrapper, build_result_limit_sync_wrapper
from .security_wrapper import (
    build_redaction_async_wrapper,
    build_redaction_sync_wrapper,
    build_untrusted_sanitize_async_wrapper,
    build_untrusted_sanitize_sync_wrapper,
)
from .timer_wrapper import (
    dispatch_tool_result_event,
    dispatch_tool_result_event_async,
    timer_async_wrapper,
    timer_sync_wrapper,
)
from .tool_call_proxy_wrapper import (
    build_tool_call_unwrap_async_wrapper,
    build_tool_call_unwrap_sync_wrapper,
)

logger = logging.getLogger(__name__)


def default_tool_call_handler(error: Exception) -> str:
    """处理工具执行异常，返回不包含异常类型的错误消息。

    GraphBubbleUp（GraphInterrupt 基类）在此重新抛出，确保 interrupt() 不被
    ToolNode 的 ``except Exception`` 吞掉。此 handler 作为 ``handle_tool_errors``
    的默认值传入 ToolNode，在 ``_handle_tool_error`` 的 callable 路径中被调用，
    异常会穿过 ``except Exception`` 块正确传播。

    Args:
        error: 捕获的异常对象

    Returns:
        去除类型信息的异常消息字符串

    Example:
        handler = ToolErrorHandler()
        # ValueError: Invalid input -> "Invalid input"
        # KeyError: 'missing_key' -> "'missing_key'"
    """
    # GraphBubbleUp（GraphInterrupt 基类）必须透传，不能被转为 error ToolMessage
    if isinstance(error, GraphBubbleUp):
        raise error
    logger.exception("Tool execution error: %s", error)
    error_message = str(error)

    # 如果异常消息为空，尝试获取异常的 args
    if not error_message and hasattr(error, "args") and error.args:
        error_message = str(error.args[0]) if len(error.args) == 1 else str(error.args)

    # 如果仍然为空，返回通用错误消息
    if not error_message:
        error_message = "工具执行失败"

    return error_message


def _with_loop_termination_handler(flag):
    """保持原工具错误策略，仅让循环终止异常穿过 ToolNode 的 wrapper 兜底。"""
    if not flag:
        return flag

    def handler(error: Exception) -> str:
        if isinstance(error, ToolLoopTerminationError):
            raise error
        if isinstance(flag, str):
            return flag
        if callable(flag) and not isinstance(flag, type):
            return flag(error)
        return TOOL_CALL_ERROR_TEMPLATE.format(error=repr(error))

    if isinstance(flag, tuple):
        handled = Union[(*flag, ToolLoopTerminationError)]
    elif isinstance(flag, type) and issubclass(flag, Exception):
        handled = flag | ToolLoopTerminationError
    elif callable(flag):
        parameters = list(signature(flag).parameters.values())
        error_type = get_type_hints(flag).get(parameters[0].name, Exception) if parameters else Exception
        handled = error_type | ToolLoopTerminationError
    else:
        handled = Exception
    handler.__annotations__["error"] = handled
    return handler


def _mark_content_error(result: ToolMessage | Command) -> ToolMessage | Command:
    messages = [result] if isinstance(result, ToolMessage) else []
    if isinstance(result, Command) and isinstance(result.update, dict):
        messages = result.update.get("messages", []) or []
    for message in messages:
        if isinstance(message, ToolMessage) and is_error_content(message.content):
            message.status = "error"
    return result


def _content_error_sync_wrapper(request, execute):
    return _mark_content_error(execute(request))


async def _content_error_async_wrapper(request, execute):
    return _mark_content_error(await execute(request))


# ============================================================================
# 工具节点中间件相关函数
# ============================================================================
def _chain_tool_call_wrappers(
    wrappers: Sequence[ToolCallWrapper],
) -> ToolCallWrapper | None:
    """将多个工具调用包装器组合为中间件栈（第一个为最外层）。

    Args:
        wrappers: 按中间件顺序排列的包装器序列。

    Returns:
        组合后的包装器，如果列表为空则返回 None。

    Example:
        wrapper = _chain_tool_call_wrappers([auth, cache, retry])
        # 请求流向: auth -> cache -> retry -> tool
        # 响应流向: tool -> retry -> cache -> auth
    """
    if not wrappers:
        return None

    if len(wrappers) == 1:
        return wrappers[0]

    def compose_two(outer: ToolCallWrapper, inner: ToolCallWrapper) -> ToolCallWrapper:
        """组合两个包装器，outer 包装 inner。"""

        def composed(
            request: ToolCallRequest,
            execute: Callable[[ToolCallRequest], ToolMessage | Command],
        ) -> ToolMessage | Command:
            # 创建一个可调用对象，使用原始 execute 调用 inner
            def call_inner(req: ToolCallRequest) -> ToolMessage | Command:
                return inner(req, execute)

            # outer 可以多次调用 call_inner
            return outer(request, call_inner)

        return composed

    # 链式组合所有包装器: first -> second -> ... -> last
    result = wrappers[-1]
    for wrapper in reversed(wrappers[:-1]):
        result = compose_two(wrapper, result)

    return result


def _chain_async_tool_call_wrappers(
    wrappers: Sequence[AsyncToolCallWrapper],
) -> AsyncToolCallWrapper | None:
    """将多个异步工具调用包装器组合为中间件栈（第一个为最外层）。

    Args:
        wrappers: 按中间件顺序排列的异步包装器序列。

    Returns:
        组合后的异步包装器，如果列表为空则返回 None。
    """
    if not wrappers:
        return None

    if len(wrappers) == 1:
        return wrappers[0]

    def compose_two(
        outer: AsyncToolCallWrapper,
        inner: AsyncToolCallWrapper,
    ) -> AsyncToolCallWrapper:
        """组合两个异步包装器，outer 包装 inner。"""

        async def composed(
            request: ToolCallRequest,
            execute: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
        ) -> ToolMessage | Command:
            # 创建一个异步可调用对象，使用原始 execute 调用 inner
            async def call_inner(req: ToolCallRequest) -> ToolMessage | Command:
                return await inner(req, execute)

            # outer 可以多次调用 call_inner
            return await outer(request, call_inner)

        return composed

    # 链式组合所有包装器: first -> second -> ... -> last
    result = wrappers[-1]
    for wrapper in reversed(wrappers[:-1]):
        result = compose_two(wrapper, result)

    return result


def build_tool_node(
    tools: Sequence[BaseTool | Callable],
    *,
    name: str = "tools",
    tags: list[str] | None = None,
    handle_tool_errors: bool
    | str
    | Callable[..., str]
    | type[Exception]
    | tuple[type[Exception], ...] = default_tool_call_handler,
    messages_key: str = "messages",
    node_options: ToolNodeSettings | None = None,
    security_settings: SecuritySettings | None = None,
    wrappers: Sequence[ToolCallWrapper] | None = None,
    async_wrappers: Sequence[AsyncToolCallWrapper] | None = None,
    hook_runner: HookRunner | None = None,
) -> ToolNode:
    """构造带有中间件支持的 ToolNode。

    计时元数据（``use_timer``）与结果事件由两个独立 wrapper 提供：计时 wrapper 只写
    ``duration`` / ``description``，关计时时时长口径固定为 0；结果事件 wrapper 无开关，置于链首，
    覆盖包括循环拒绝在内的每一次工具调用，且每次成功返回只派发一次（interrupt / 终止以异常
    抛出，无返回值可派发）。

    Args:
        tools: 可供此节点调用的工具序列。支持 BaseTool 实例和普通函数。
        name: 节点在图中的名称标识符。
        tags: 可选的元数据标签。
        handle_tool_errors: 错误处理配置。True 表示捕获所有错误并返回包含错误信息的 ToolMessage。
        messages_key: 状态字典中包含消息列表的键名。
        node_options: ToolNodeSettings，用于控制内置包装器开关。
        security_settings: 安全配置实例（总配置），供结果脱敏使用。
            由装配层从 ``AgentConfig.security_settings`` 注入；构建边界取其 ``.redaction``
            子配置投影给 redaction wrapper。**不做默认回落**：``security_settings`` 或其
            ``.redaction`` 缺失时，若 ``use_tool_redaction=True`` 则跳过该 wrapper 并记 warning
            （配置缺失不静默降级为默认规则脱敏）。
        wrappers: 可选的自定义同步包装器列表，会在内置包装器之后执行。
        async_wrappers: 可选的自定义异步包装器列表，会在内置包装器之后执行。
        hook_runner: hook 执行器；None 时不改变 wrapper 列表形状（零回归）。

    Returns:
        配置了中间件的 ToolNode 实例。

    Example:
        # 基本用法
        tool_node = build_tool_node(tools=[my_tool])

        # 添加自定义包装器
        def my_wrapper(request, execute):
            logger.info(f"Calling tool: {request.tool_call['name']}")
            return execute(request)

        tool_node = build_tool_node(tools=[my_tool], wrappers=[my_wrapper])

        # 忽略所有错误
        tool_node = build_tool_node(tools=[my_tool], handle_tool_errors=True)
    """

    node_options = node_options or ToolNodeSettings()

    # 组合包装器：按「请求流外→内」顺序一次构造，列表首元素为最外层。
    # dispatch 固定最外层（响应流最后执行，被拒绝的调用也能恰好派发一次）；
    # 其内依次是循环守卫 → 代理解包 → tool_pre → 结果出口净化链 → tool_post（最内层）。
    sync_wrapper_list: list[ToolCallWrapper] = [dispatch_tool_result_event]
    async_wrapper_list: list[AsyncToolCallWrapper] = [dispatch_tool_result_event_async]

    if node_options.enable_tool_loop_guard:
        loop_guard = LoopGuardPolicy(
            repeat_limit=BKAI_TOOL_LOOP_REPEAT_LIMIT,
            feedback_rounds=BKAI_TOOL_LOOP_FEEDBACK_ROUNDS,
            result_limit=node_options.result_limit_thrd,
        )
        # 拒绝不进入内层执行链；拒绝结果由链首事件 wrapper 派发，守卫只负责判定与元数据。
        sync_wrapper_list.append(build_loop_guard_sync_wrapper(loop_guard, messages_key))
        async_wrapper_list.append(build_loop_guard_async_wrapper(loop_guard, messages_key))
        handle_tool_errors = _with_loop_termination_handler(handle_tool_errors)

    # tool_call 代理解包：紧随守卫，其后所有 wrapper 按真实工具判定，返回时改名回 tool_call。
    if node_options.use_tool_call_proxy:
        # 预先实例化，保证解包换入的目标工具与 ToolNode 注册的是同一实例
        tools = [tool if isinstance(tool, BaseTool) else create_tool(tool) for tool in tools]
        tools_by_name = {tool.name: tool for tool in tools}
        sync_wrapper_list.append(build_tool_call_unwrap_sync_wrapper(tools_by_name))
        async_wrapper_list.append(build_tool_call_unwrap_async_wrapper(tools_by_name))

    # tool_pre 直接返回的内容由 hook 负责，改写请求后按实际工具处理。
    if hook_runner is not None:
        sync_wrapper_list.append(build_tool_pre_sync_wrapper(hook_runner))
        async_wrapper_list.append(build_tool_pre_async_wrapper(hook_runner))

    sanitize_options = {
        "clean": node_options.use_tool_pollution_sanitize,
        "scan": node_options.use_tool_threat_scan,
        "wrap": node_options.use_tool_untrusted_wrap,
    }
    sync_wrapper_list.append(build_untrusted_sanitize_sync_wrapper(**sanitize_options))
    async_wrapper_list.append(build_untrusted_sanitize_async_wrapper(**sanitize_options))
    if node_options.use_tool_redaction:
        # 脱敏 wrapper 只消费脱敏配置（小模型）本体：要求 ``security_settings`` 及其
        # ``.redaction`` 均非 None。两者任一缺失时**不构造** wrapper（也不回落默认配置），
        # 记 warning —— 脱敏配置缺失是配置问题，不应被静默降级为「按默认规则脱敏」。
        redaction_settings = security_settings.redaction if security_settings is not None else None
        if redaction_settings is None:
            logger.warning(
                "[ToolNode] use_tool_redaction=True 但缺少脱敏配置"
                "（security_settings=%s, security_settings.redaction=%s），跳过结果脱敏 wrapper",
                security_settings,
                getattr(security_settings, "redaction", None),
            )
        else:
            sync_wrapper_list.append(
                build_redaction_sync_wrapper(settings=redaction_settings, messages_key=messages_key)
            )
            async_wrapper_list.append(
                build_redaction_async_wrapper(settings=redaction_settings, messages_key=messages_key)
            )

    # ITSM 审批 wrapper（直插函数），ask_user 由工具本体直调 interrupt（D-12）
    sync_wrapper_list.append(itsm_approval_sync_wrapper)
    async_wrapper_list.append(itsm_approval_async_wrapper)
    # 是否启用参数校验失败时自动修复重试（响应式）
    if node_options.use_json_repair_on_error:
        sync_wrapper_list.append(json_repair_on_error_sync_wrapper)
        async_wrapper_list.append(json_repair_on_error_async_wrapper)

    # 是否启用工具计时
    if node_options.use_timer:
        sync_wrapper_list.append(timer_sync_wrapper)
        async_wrapper_list.append(timer_async_wrapper)
    # 是否启用返回结果超长限制
    if node_options.use_result_limit:
        sync_wrapper_list.append(build_result_limit_sync_wrapper(node_options.result_limit_thrd))
        async_wrapper_list.append(build_result_limit_async_wrapper(node_options.result_limit_thrd))
    # 其他外部传入的
    if wrappers:
        sync_wrapper_list.extend(wrappers)
    if async_wrappers:
        async_wrapper_list.extend(async_wrappers)
    # Keep approval and custom wrappers outside result reuse.
    sync_wrapper_list.append(deduplicate_sync)
    async_wrapper_list.append(deduplicate_async)
    # 在结果改名、限长、净化和事件发送前识别原始错误内容。
    sync_wrapper_list.append(_content_error_sync_wrapper)
    async_wrapper_list.append(_content_error_async_wrapper)
    # tool_post：链最内层，看到未脱敏原文；输出继续流经 _content_error / 去重 / 截断 / 脱敏 / 净化。
    if hook_runner is not None:
        sync_wrapper_list.append(build_tool_post_sync_wrapper(hook_runner))
        async_wrapper_list.append(build_tool_post_async_wrapper(hook_runner))

    final_sync_wrapper = _chain_tool_call_wrappers(sync_wrapper_list)
    final_async_wrapper = _chain_async_tool_call_wrappers(async_wrapper_list)
    return KnowledgeToolNode(
        tools=tools,
        name=name,
        tags=tags,
        handle_tool_errors=handle_tool_errors,
        messages_key=messages_key,
        wrap_tool_call=final_sync_wrapper,
        awrap_tool_call=final_async_wrapper,
    )
