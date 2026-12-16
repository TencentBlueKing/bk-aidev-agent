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

工作区 hook 协议编解码：原生对象 → REQ-5 线格式，stdout 单行 JSON → action。

本模块只做纯函数转换；执行、预算与日志在 ``sandbox``，点位编排在 ``handlers``。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from aidev_agent.core.hook.protocol import HookIdentity, HookPoint

__all__ = [
    "MAX_INPUT_BYTES",
    "MAX_OUTPUT_BYTES",
    "VALID_TOOL_STATUS",
    "HookAction",
    "encode_request",
    "apply_rewrite",
    "parse_output",
]

logger = logging.getLogger(__name__)

MAX_INPUT_BYTES = 256 * 1024
MAX_OUTPUT_BYTES = 64 * 1024

_ACTIONS = frozenset({"allow", "deny", "rewrite", "result", "retry"})
VALID_TOOL_STATUS = frozenset({"success", "error"})
_ROLE_BUILDERS = {
    "system": SystemMessage,
    "user": HumanMessage,
    "human": HumanMessage,
    "assistant": AIMessage,
    "ai": AIMessage,
}


class InvalidOutput(ValueError):
    """stdout 不符合 REQ-6 的单行 JSON 契约。"""


@dataclass(frozen=True)
class HookAction:
    """解析后的脚本返回；``payload`` 与 ``reason`` 只在对应 action 下有意义。"""

    action: str
    payload: dict
    reason: str = ""


def encode_request(point: HookPoint, hook_name: str, identity: HookIdentity, payload: Any) -> str:
    """把点位原生 payload 编码为 stdin 字符串（紧凑 JSON，非 ASCII 原样保留）。"""

    body = {
        "point": point.value,
        "hook": hook_name,
        "identity": {
            "agent_code": identity.agent_code,
            "session_code": identity.session_code,
            "turn_id": identity.turn_id,
        },
        "payload": _encode_payload(point, payload),
    }
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def parse_output(point: HookPoint, stdout: str) -> HookAction:
    """解析脚本 stdout；不满足契约时抛 ``InvalidOutput``。"""

    if stdout is None:
        raise InvalidOutput("empty output")
    if len(stdout.encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise InvalidOutput("output too large")
    text = stdout.strip()
    if not text:
        raise InvalidOutput("empty output")
    if "\n" in text or "\r" in text:
        raise InvalidOutput("multi-line output")
    try:
        data = json.loads(text)
    except ValueError as error:
        raise InvalidOutput("invalid json") from error
    if not isinstance(data, dict):
        raise InvalidOutput("output must be a json object")

    action = data.get("action")
    if action not in _ACTIONS:
        raise InvalidOutput(f"unknown action: {action!r}")
    if action == "result" and point is not HookPoint.TOOL_PRE:
        raise InvalidOutput("result is only allowed at tool_pre")
    if action == "retry" and point is not HookPoint.MODEL_POST:
        raise InvalidOutput("retry is only allowed at model_post")

    payload = data.get("payload")
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise InvalidOutput("payload must be a json object")

    reason = data.get("reason")
    if reason is None:
        reason = ""
    elif not isinstance(reason, str):
        reason = str(reason)
    return HookAction(action=action, payload=payload, reason=reason)


def apply_rewrite(point: HookPoint, current: Any, payload: dict) -> Any | None:
    """把 ``rewrite`` 的 payload 落到原生对象；不合法时返回 ``None``（保持原值）。"""

    if point in (HookPoint.TURN_START, HookPoint.MODEL_PRE):
        return _rewrite_messages(current, payload)
    if point is HookPoint.MODEL_POST:
        return _rewrite_model_post(current, payload)
    if point is HookPoint.TOOL_PRE:
        return _rewrite_tool_pre(current, payload)
    if point is HookPoint.TOOL_POST:
        return _rewrite_tool_post(current, payload)
    # turn_end 的返回值一律忽略
    return None


# ---------------------------------------------------------------------------
# 编码
# ---------------------------------------------------------------------------


def _encode_payload(point: HookPoint, payload: Any) -> dict:
    if point in (HookPoint.TURN_START, HookPoint.MODEL_PRE):
        return {"messages": [_encode_message(message) for message in payload or []]}
    if point is HookPoint.MODEL_POST:
        return {"message": _encode_message(payload)}
    if point is HookPoint.TOOL_PRE:
        tool_call = getattr(payload, "tool_call", {}) or {}
        return {
            "tool_call_id": str(tool_call.get("id") or ""),
            "name": str(tool_call.get("name") or ""),
            "args": _json_safe(tool_call.get("args")),
        }
    if point is HookPoint.TOOL_POST:
        return {
            "tool_call_id": str(getattr(payload, "tool_call_id", "") or ""),
            "name": str(getattr(payload, "name", "") or ""),
            "content": _encode_content(getattr(payload, "content", "")),
            "status": str(getattr(payload, "status", "") or ""),
        }
    return {"finished": True}


def _encode_message(message: BaseMessage | None) -> dict:
    if not isinstance(message, BaseMessage):
        return {"role": "user", "content": _encode_content(message)}
    data: dict[str, Any] = {"role": _role_of(message), "content": _encode_content(message.content)}
    tool_calls = getattr(message, "tool_calls", None)
    if tool_calls:
        data["tool_calls"] = [
            {"name": str(call.get("name") or ""), "args": _json_safe(call.get("args")), "id": str(call.get("id") or "")}
            for call in tool_calls
            if isinstance(call, dict)
        ]
    tool_call_id = getattr(message, "tool_call_id", None)
    if tool_call_id:
        data["tool_call_id"] = str(tool_call_id)
    name = getattr(message, "name", None)
    if name:
        data["name"] = str(name)
    return data


def _role_of(message: BaseMessage) -> str:
    message_type = getattr(message, "type", "") or ""
    return {"human": "user", "ai": "assistant"}.get(message_type, message_type or "user")


def _encode_content(content: Any) -> Any:
    if isinstance(content, (str, list)):
        return content
    return "" if content is None else str(content)


def _json_safe(value: Any) -> Any:
    """工具入参可能含不可 JSON 序列化的对象，降级为字符串而不是让编码失败。"""

    try:
        json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)
    return value


# ---------------------------------------------------------------------------
# 改写
# ---------------------------------------------------------------------------


def _rewrite_messages(current: Any, payload: dict) -> list[BaseMessage] | None:
    raw_messages = payload.get("messages")
    if not isinstance(raw_messages, list):
        _warn("messages must be a list")
        return None
    fallback = current if isinstance(current, list) else []
    rebuilt: list[BaseMessage] = []
    for index, item in enumerate(raw_messages):
        previous = fallback[index] if index < len(fallback) else None
        try:
            message = _build_message(item, previous)
        except Exception:  # noqa: BLE001 - 构造失败按 fail-open 跳过该 hook
            _warn("message payload cannot be constructed")
            return None
        if message is None:
            _warn("message payload is invalid")
            return None
        rebuilt.append(message)
    return rebuilt


def _rewrite_model_post(current: Any, payload: dict) -> AIMessage | None:
    raw_message = payload.get("message")
    if not isinstance(raw_message, dict):
        _warn("message must be an object")
        return None
    try:
        built = _build_message(raw_message, current)
    except Exception:  # noqa: BLE001 - 构造失败按 fail-open 跳过该 hook
        _warn("model_post message cannot be constructed")
        return None
    if not isinstance(built, AIMessage):
        _warn("model_post message must be an assistant message")
        return None
    return built


def _rewrite_tool_pre(current: Any, payload: dict) -> ToolCallRequest | None:
    if not isinstance(current, ToolCallRequest):
        return None
    args = payload.get("args")
    if not isinstance(args, dict):
        _warn("args must be an object")
        return None
    tool_call = dict(current.tool_call)
    name = payload.get("name")
    if isinstance(name, str) and name and name != tool_call.get("name"):
        # 改工具名会绕过工具绑定，不在 REQ-6 的改写范围内
        _warn("tool name change ignored")
    tool_call["args"] = args
    try:
        return current.override(tool_call=tool_call)
    except Exception:  # noqa: BLE001 - 构造失败按 fail-open 跳过
        _warn("tool_pre override failed")
        return None


def _rewrite_tool_post(current: Any, payload: dict) -> ToolMessage | None:
    if not isinstance(current, ToolMessage) or "content" not in payload:
        _warn("content is required")
        return None
    content = payload.get("content")
    if not isinstance(content, (str, list)):
        _warn("content must be a string or content block list")
        return None
    status = payload.get("status", current.status)
    if status not in VALID_TOOL_STATUS:
        _warn("invalid tool status")
        status = current.status
    try:
        return ToolMessage(
            content=content,
            tool_call_id=current.tool_call_id,
            name=current.name,
            id=current.id,
            status=status,
            additional_kwargs=dict(current.additional_kwargs or {}),
        )
    except Exception:  # noqa: BLE001 - 构造失败按 fail-open 跳过该 hook
        _warn("tool_post message cannot be constructed")
        return None


def _build_message(item: Any, previous: BaseMessage | None) -> BaseMessage | None:
    if not isinstance(item, dict):
        return None
    role = item.get("role")
    content = item.get("content", "")
    if not isinstance(content, (str, list)):
        content = str(content)
    message_id = getattr(previous, "id", None)
    extra: dict[str, Any] = {}
    if message_id:
        extra["id"] = message_id

    if role == "tool" or role == "tool_message":
        tool_call_id = item.get("tool_call_id")
        if not isinstance(tool_call_id, str) or not tool_call_id:
            return None
        return ToolMessage(
            content=content,
            tool_call_id=tool_call_id,
            name=item.get("name") or getattr(previous, "name", None),
            status=item.get("status", "success"),
            **extra,
        )

    builder = _ROLE_BUILDERS.get(role)
    if builder is None:
        return None
    if builder is AIMessage:
        tool_calls = item.get("tool_calls")
        if tool_calls is not None and not isinstance(tool_calls, list):
            return None
        return AIMessage(content=content, tool_calls=tool_calls or [], **extra)
    return builder(content=content, **extra)


def _warn(detail: str) -> None:
    logger.warning("[Hook][Workspace] rewrite ignored detail=%s", detail)
