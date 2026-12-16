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

Handoff 共享账本规则。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from aidev_agent.core.ag_ui.types import ActivityMessage, InfoMessage, ReasoningLangChainMessage

HANDOFF_SEARCH_TOOL_NAME = "handoff_search_history"
HANDOFF_READ_TOOL_NAME = "handoff_read_history"
HANDOFF_TOOL_NAMES = (HANDOFF_SEARCH_TOOL_NAME, HANDOFF_READ_TOOL_NAME)


def _is_internal_message(message: Any) -> bool:
    """Info/Activity/Reasoning 消息不进入模型视图，也不参与 handoff 账本。"""
    return isinstance(message, (ActivityMessage, InfoMessage, ReasoningLangChainMessage))


def ledger_messages(state: Dict[str, Any]) -> List[BaseMessage]:
    """从会话 state 中取出参与 handoff 的消息账本（过滤内部通知消息）。"""
    messages = state.get("messages") or []
    return [msg for msg in messages if not _is_internal_message(msg)]


def message_role(message: BaseMessage) -> str:
    if isinstance(message, HumanMessage):
        return "user"
    if isinstance(message, AIMessage):
        return "assistant"
    if isinstance(message, ToolMessage):
        return "tool"
    if isinstance(message, SystemMessage):
        return "system"
    return str(getattr(message, "type", "unknown"))


def message_text(message: BaseMessage) -> str:
    content = message.content
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    if isinstance(message, AIMessage) and message.tool_calls:
        calls = json.dumps(
            [{"name": call.get("name"), "args": call.get("args")} for call in message.tool_calls],
            ensure_ascii=False,
        )
        text = f"{text}\n(tool_calls: {calls})".strip()
    return text


def message_created_at(message: BaseMessage) -> str:
    kwargs = getattr(message, "additional_kwargs", None) or {}
    return str(kwargs.get("created_at") or "")


class StaleHandoffError(ValueError):
    """当前账本无法定位交接边界。"""


def _call_key(message: BaseMessage) -> str:
    """工具调用与结果共用 call ID，加角色前缀区分两侧。"""
    if isinstance(message, ToolMessage) and message.tool_call_id:
        return f"tool:{message.tool_call_id}"
    if isinstance(message, AIMessage) and message.tool_calls:
        call_id = message.tool_calls[0].get("id")
        if call_id:
            return f"assistant:{call_id}"
    return ""


def with_message_refs(ledger: List[BaseMessage], round_data: Dict[str, Any]) -> Dict[str, Any]:
    """只为摘要引用的消息保存跨轮定位信息，原 ID 仍供旧 checkpoint 和摘要里的读取链接使用。"""
    ids = {round_data.get("searchable_until"), round_data.get("context_end_id")}
    ids.update(round_data.get("key_message_ids") or [])
    for item in round_data.get("items") or []:
        ids.update(item.get("source_ids") or [])
    refs = {m.id: key for m in ledger if m.id and m.id in ids and (key := _call_key(m))}
    return {**round_data, "message_refs": refs}


def upgrade_handoff(handoff: Dict[str, Any], messages: List[BaseMessage]) -> Dict[str, Any]:
    """平台替换 checkpoint 消息前，趁旧 UUID 仍可查，为存量交接补齐映射。"""
    current = active_round(handoff)
    if not current or "message_refs" in current[1]:
        return handoff
    index, data = current
    rounds = list(handoff["rounds"])
    rounds[index] = with_message_refs(messages, data)
    return {**handoff, "rounds": rounds}


def message_indexes(messages: List[BaseMessage], round_data: Dict[str, Any]) -> Dict[str, int]:
    """优先匹配原 ID。只接受唯一的跨轮映射，避免同名调用造成错位。"""
    indexes = {m.id: i for i, m in enumerate(messages) if m.id}
    refs = round_data.get("message_refs") or {}
    calls: Dict[str, int] = {}
    aliases: Dict[str, int] = {}
    for i, message in enumerate(messages):
        original = (
            message.response_metadata.get("platform_message_id")
            if isinstance(message, (HumanMessage, AIMessage))
            else None
        )
        if isinstance(original, str) and original:
            aliases[original] = -1 if original in aliases else i
        if refs and (key := _call_key(message)):
            calls[key] = -1 if key in calls else i
    for original, index in aliases.items():
        if index >= 0:
            indexes.setdefault(original, index)
    for original, key in refs.items():
        if calls.get(key, -1) >= 0:
            indexes.setdefault(original, calls[key])
    return indexes


def tool_call_label(ledger: List[BaseMessage], index: int) -> str:
    """回查 tool 消息对应的调用，渲染为 工具名(参数)；查不到时返回空串。"""
    call_id = getattr(ledger[index], "tool_call_id", "")
    if not call_id:
        return ""
    for message in reversed(ledger[:index]):
        if not isinstance(message, AIMessage):
            continue
        for call in message.tool_calls:
            if call.get("id") == call_id:
                return f"{call.get('name')}({json.dumps(call.get('args') or {}, ensure_ascii=False)})"
    return ""


def message_header(ledger: List[BaseMessage], index: int) -> str:
    """消息前缀 [#序号|消息id|角色|创建时间]；tool 消息附带对应调用。"""
    message = ledger[index]
    created_at = message_created_at(message) or "-"
    header = f"[#{index}|{getattr(message, 'id', None) or '-'}|{message_role(message)}|{created_at}] "
    if isinstance(message, ToolMessage):
        label = tool_call_label(ledger, index)
        if label:
            header += f"(返回自: {label})\n"
    return header


def format_message(ledger: List[BaseMessage], index: int) -> str:
    """把账本第 index 条消息渲染为消息前缀 + 内容。"""
    return message_header(ledger, index) + message_text(ledger[index])


def active_round(handoff: Dict[str, Any]) -> Optional[Tuple[int, Dict[str, Any]]]:
    if not isinstance(handoff, dict):
        raise StaleHandoffError("交接记录格式无效")
    rounds = handoff.get("rounds") or []
    if not rounds:
        return None
    if not isinstance(rounds, list):
        raise StaleHandoffError("交接轮次格式无效")
    index = handoff.get("active_round")
    if not isinstance(index, int) or not 0 <= index < len(rounds):
        index = len(rounds) - 1
    if not isinstance(rounds[index], dict):
        raise StaleHandoffError("交接轮次格式无效")
    return index, rounds[index]


def covered_end(messages: List[BaseMessage], round_data: Dict[str, Any]) -> int:
    """返回替换区间的排他上界，同时作为原文加载起点。失效 ID 不回退。"""
    until_id = round_data.get("searchable_until")
    if until_id is None or until_id == "":
        return 0
    if not isinstance(until_id, str):
        raise StaleHandoffError("压缩偏移格式无效")
    index = message_indexes(messages, round_data).get(until_id, -1)
    if index < 0:
        raise StaleHandoffError("压缩偏移已失效，无法恢复上下文")
    return index + 1
