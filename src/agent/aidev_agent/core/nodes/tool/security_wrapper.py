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

工具结果安全包装器集合。

本模块提供**两个相互独立**的工具结果出口包装器：

1. **结果脱敏**（``build_redaction_*_wrapper``）：对所有工具返回的 ToolMessage 按
   ``MODEL_OUTPUT`` purpose 脱敏凭据（typed sentinel，不保留 secret body）。
2. **不可信工具结果净化**（``build_untrusted_sanitize_*_wrapper``）：对 web / mcp 等
   不可信工具做原型污染键清理 + 注入痕迹扫描 + 不可信内容包裹，引导模型把外部数据
   当作数据处理而非指令执行。

脱敏、结构化清理、扫描和包裹可独立启用，先脱敏、再处理不可信结果。

结果脱敏所需的 ``settings``（``SecurityRedactionSettings``，含已知敏感值）由调用方注入。
本模块不读取环境变量 —— 安全配置的唯一入口是 ``AgentConfig.security_settings``。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import AsyncToolCallWrapper, ToolCallRequest, ToolCallWrapper
from langgraph.types import Command

from aidev_agent.core.tools.ptc import PTC_TOOL_NAME
from aidev_agent.core.tools.runtime_tools.types import _RuntimeRedactionReceipt
from aidev_agent.packages.security.redaction.operations import redact_tool_content
from aidev_agent.packages.security.threat_patterns import (
    sanitize_pollution_keys,
    scan_for_threats,
    wrap_untrusted_content,
)
from aidev_agent.pydantic_models import SecurityRedactionSettings

logger = logging.getLogger(__name__)

# ============================================================================
# 结果脱敏（后置改写）
# ============================================================================


def _map_tool_content(
    result: ToolMessage | Command,
    transform: Callable[[Any], Any],
    *,
    settings: SecurityRedactionSettings | None = None,
    messages_key: str = "messages",
) -> ToolMessage | Command:
    """只处理将进入模型的工具消息，保留 Command 的路由、其他状态和非工具消息。"""
    if isinstance(result, ToolMessage):
        messages = [result]
    elif isinstance(result, Command):
        update = result.update
        messages = update.get(messages_key) if isinstance(update, dict) else update
    else:
        return result
    if not isinstance(messages, (tuple, list)):
        return result
    for message in messages:
        if isinstance(message, ToolMessage):
            if settings is None or not _runtime_result_already_redacted(message, settings):
                message.content = transform(message.content)
        elif isinstance(message, dict) and message.get("role", message.get("type")) == "tool" and "content" in message:
            # LangGraph 校验时临时转换为 ToolMessage，写回状态的仍可能是原始字典。
            message["content"] = transform(message["content"])
    return result


class DerivedResultMiddleware:
    """对同一运行时后续工具的回显应用已知值，先于限长和字段脱敏。"""

    def __init__(self, redact: Callable[[Any], Any]):
        self.redact = redact

    def wrap(self, request: ToolCallRequest, execute: Callable) -> ToolMessage | Command:
        return _map_tool_content(execute(request), self.redact)

    async def awrap(self, request: ToolCallRequest, execute: Callable) -> ToolMessage | Command:
        return _map_tool_content(await execute(request), self.redact)


def _runtime_result_already_redacted(msg: ToolMessage, settings: SecurityRedactionSettings) -> bool:
    """判断该结果是否已由 runtime 工具在「展示格式化之前」完成脱敏。

    只认**内部结果凭据**：必须同时满足类型正确、内容摘要未变、配置摘要一致
    （见 ``runtime_tools.types``）。异常、被其他 wrapper 改写过的内容、
    配置变更后的旧凭据一律返回 False，继续走完整检测。
    """
    if getattr(msg, "status", "success") != "success":
        return False
    artifact = getattr(msg, "artifact", None)
    if not isinstance(artifact, _RuntimeRedactionReceipt):
        return False
    if isinstance(msg.content, (list, tuple, dict)):
        return False
    return artifact.matches(msg.content, settings)


# ============================================================================
# 不可信工具结果净化（后置改写）
# ============================================================================


# 不可信工具前缀 / 关键词（web / mcp / 外部抓取类）
_UNTRUSTED_TOOL_PREFIXES: tuple[str, ...] = (
    "web_",
    "mcp_",
    "browser_",
    "http_",
    "https_",
    "url_",
    "fetch_",
    "scrape_",
    "crawl_",
    "search_",
)
_UNTRUSTED_TOOL_KEYWORDS: tuple[str, ...] = (
    "web_search",
    "web_browse",
    "browse",
    "mcp",
    "http",
    "fetch",
    "scrape",
    "crawl",
)


def is_untrusted_tool(tool_name: str | None, *, metadata: dict | None = None) -> bool:
    """根据工具名和 MCP 元数据识别不可信来源。"""
    # MCP 适配器可保留工具原名，服务标识在工具元数据中。
    if isinstance(metadata, dict) and metadata.get("mcp_name"):
        return True
    if not isinstance(tool_name, str):
        return False
    name = tool_name.lower()
    return (
        name == PTC_TOOL_NAME
        or name.startswith(_UNTRUSTED_TOOL_PREFIXES)
        or any(kw in name for kw in _UNTRUSTED_TOOL_KEYWORDS)
    )


def _untrusted_scan_text(content: Any) -> str:
    """汇总用于防御性扫描的文本：块列表取各 text 块，其余形态走 ``str()``。

    块列表（MCP ``CallToolResult`` 形态）不能整体 ``str()``——那会把块语法噪声
    （``{'type': 'text', ...}``）与文本内容混在一起扫描。这里只取 text 块的
    ``text`` 字段并按 ``\\n`` 拼接，扫描面对齐真实外部数据。
    """
    if isinstance(content, list):
        texts = [
            block["text"]
            for block in content
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
        ]
        if texts:
            return "\n".join(texts)
    return str(content)


def _clean_content(content: Any) -> Any:
    """工具框架常将对象序列化为 JSON 文本。仅在实际删除字段时重新编码。"""
    if not isinstance(content, str):
        return sanitize_pollution_keys(content)
    if not content.lstrip().startswith(("{", "[")):
        return content
    try:
        value = json.loads(content)
    except ValueError:
        return content
    cleaned = sanitize_pollution_keys(value)
    return content if cleaned == value else json.dumps(cleaned, ensure_ascii=False, allow_nan=False)


def _sanitize_untrusted_tool_message(
    request: ToolCallRequest, msg: ToolMessage | Command, *, clean: bool, scan: bool, wrap: bool
) -> ToolMessage | Command:
    """只执行节点配置启用的清理、扫描和包裹。"""
    if not isinstance(msg, ToolMessage) or not (clean or scan or wrap):
        return msg

    # 优先使用宿主实际执行的工具，返回消息改名不能掩盖不可信来源。
    tool = getattr(request, "tool", None)
    call_name = request.tool_call.get("name") if isinstance(request.tool_call, dict) else None
    actual_name = getattr(tool, "name", None) or call_name
    tool_name = msg.name or call_name or actual_name or ""
    untrusted = is_untrusted_tool(actual_name, metadata=getattr(tool, "metadata", None))
    if untrusted:
        tool_name = actual_name or tool_name
    elif tool_name != actual_name:
        untrusted = is_untrusted_tool(tool_name)

    if not untrusted:
        return msg
    if clean:
        msg.content = _clean_content(msg.content)
    if scan:
        findings = scan_for_threats(_untrusted_scan_text(msg.content), scope="all")
        if findings:
            logger.warning(
                "[SecurityGuard] untrusted tool=%s returned %d suspicious pattern(s): %s",
                tool_name,
                len(findings),
                [f.pattern_name for f in findings],
            )
    if wrap:
        msg.content = wrap_untrusted_content(msg.content, source=tool_name)

    return msg


# ============================================================================
# 包装器构造（两个独立职责，各 4 个构造函数）
# ============================================================================


def build_redaction_sync_wrapper(
    settings: SecurityRedactionSettings | None = None, *, messages_key: str = "messages"
) -> ToolCallWrapper:
    """构建同步**结果脱敏**包装器。

    这是**后置**改写：先执行原工具，再对返回结果按 ``MODEL_OUTPUT`` purpose 脱敏。

    Args:
        settings: 脱敏配置（含已知敏感值 / 掩码阈值 / 开关），由调用方从
            ``AgentConfig.security_settings.redaction`` 投影后传入。``None`` ⇒ 走
            ``SecurityRedactionSettings()`` 默认工厂（已知值为空、仍保留模式规则脱敏）。
    """

    redact = partial(redact_tool_content, settings=settings)

    def wrapper(
        request: ToolCallRequest, execute: Callable[[ToolCallRequest], ToolMessage | Command]
    ) -> ToolMessage | Command:
        return _map_tool_content(execute(request), redact, settings=settings, messages_key=messages_key)

    return wrapper


def build_redaction_async_wrapper(
    settings: SecurityRedactionSettings | None = None, *, messages_key: str = "messages"
) -> AsyncToolCallWrapper:
    """构建异步**结果脱敏**包装器。参数语义同同步版本。"""

    redact = partial(redact_tool_content, settings=settings)

    async def wrapper(
        request: ToolCallRequest,
        execute: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        return _map_tool_content(await execute(request), redact, settings=settings, messages_key=messages_key)

    return wrapper


def build_untrusted_sanitize_sync_wrapper(
    *, clean: bool = True, scan: bool = True, wrap: bool = True
) -> ToolCallWrapper:
    """构建同步**不可信工具结果净化**包装器（原型污染清理 + 扫描 + 包裹）。

    这是**后置**改写：先执行原工具，再对不可信工具结果净化。无需脱敏配置。
    """

    def wrapper(
        request: ToolCallRequest, execute: Callable[[ToolCallRequest], ToolMessage | Command]
    ) -> ToolMessage | Command:
        return _sanitize_untrusted_tool_message(request, execute(request), clean=clean, scan=scan, wrap=wrap)

    return wrapper


def build_untrusted_sanitize_async_wrapper(
    *, clean: bool = True, scan: bool = True, wrap: bool = True
) -> AsyncToolCallWrapper:
    """构建异步**不可信工具结果净化**包装器。语义同同步版本。"""

    async def wrapper(
        request: ToolCallRequest,
        execute: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        return _sanitize_untrusted_tool_message(request, await execute(request), clean=clean, scan=scan, wrap=wrap)

    return wrapper


__all__ = [
    "is_untrusted_tool",
    "build_redaction_sync_wrapper",
    "build_redaction_async_wrapper",
    "build_untrusted_sanitize_sync_wrapper",
    "build_untrusted_sanitize_async_wrapper",
]
