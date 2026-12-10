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


hook 运行时 handler：把配置里的 hook 变成"在指定运行时执行命令"的处理器。

配置来自 ``AgentConfig.hook_settings``，非法值在 pydantic 构造期即报错；本模块负责：

- 筛选：启用状态、同名覆盖、匹配条件的适用范围；
- 执行：把点位 payload 编码成 stdin，在 ``handler_params.runtime_name`` 里执行 ``runtime_command``；
- 落地：把脚本返回的 ``deny`` / ``retry`` / ``result`` / ``rewrite`` 应用到原生对象。

命令形态::

    printf %s '<base64>' | base64 -d | <runtime_command>

运行时类型与卷挂载由运行时 / 平台负责，本模块只依赖 ``RuntimeBackend.execute``。
执行失败一律抛 ``HookRuntimeError``，由 ``HookRunner`` 按 fail-open 处理。
"""

from __future__ import annotations

import base64
import fnmatch
import logging
import shlex
from typing import Any

from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from aidev_agent.core.hook.codec import (
    MAX_INPUT_BYTES,
    MAX_OUTPUT_BYTES,
    VALID_TOOL_STATUS,
    HookAction,
    InvalidOutput,
    apply_rewrite,
    encode_request,
    parse_output,
)
from aidev_agent.core.hook.protocol import HookAbort, HookContext, HookPoint, HookRetry
from aidev_agent.core.hook.registry import HookSet
from aidev_agent.pydantic_models import HookSetting, HookSettings, PaasSandboxHookParams
from aidev_agent.utils.tool_result import build_tool_rejection_message

__all__ = ["HookRuntimeError", "build_hook_handlers"]

logger = logging.getLogger(__name__)

_TOOLS_POINTS = frozenset({HookPoint.TOOL_PRE, HookPoint.TOOL_POST})
_DEFAULT_DENY_REASON = "rejected by hook"


class HookRuntimeError(RuntimeError):
    """hook 无法执行或执行失败。"""


class _RuntimeHookHandler:
    """单条 hook 的 handler；``hook_timeout_seconds`` 供 runner 取超时。"""

    def __init__(self, hook: HookSetting, resolver: Any) -> None:
        self.hook = hook
        self._resolver = resolver
        self._params: PaasSandboxHookParams = hook.params()
        # 给运行时自身超时留 2 秒缓冲，让沙箱先返回
        self.hook_timeout_seconds = self._params.timeout_seconds + 2

    def __call__(self, context: HookContext) -> Any:
        if not self._matches(context):
            return None
        target = _target_of(context)
        request = encode_request(context.point, self.hook.name, context.identity, target)
        stdout = self._execute(request, context.state)
        try:
            action = parse_output(context.point, stdout)
        except InvalidOutput as error:
            raise HookRuntimeError(f"hook {self.hook.name}: invalid output: {error}") from error
        return self._apply(context, action, target)

    def _matches(self, context: HookContext) -> bool:
        if context.point not in _TOOLS_POINTS:
            return True
        payload = context.payload
        if context.point is HookPoint.TOOL_PRE and isinstance(payload, ToolCallRequest):
            tool_name = str((payload.tool_call or {}).get("name") or "")
        elif context.point is HookPoint.TOOL_POST and isinstance(payload, ToolMessage):
            tool_name = str(payload.name or "")
        else:
            tool_name = ""
        return _matches_tool(self.hook.matcher, tool_name)

    def _execute(self, request: str, state: Any) -> str:
        """payload 经 base64 单参数引用；命令由配置下发，在运行时 shell 中展开。"""
        if len(request.encode("utf-8")) > MAX_INPUT_BYTES:
            raise HookRuntimeError(f"hook {self.hook.name}: input too large")
        runtime = self._params.runtime_name
        if self._resolver is None or not self._resolver.has_runtime(runtime):
            raise HookRuntimeError(f"hook {self.hook.name}: runtime {runtime!r} is not registered")
        encoded = shlex.quote(base64.b64encode(request.encode("utf-8")).decode("ascii"))
        backend = self._resolver.resolve_backend(runtime)
        result = backend.execute(
            f"printf %s {encoded} | base64 -d | {self._params.runtime_command}",
            timeout=self._params.timeout_seconds,
            max_output_size=MAX_OUTPUT_BYTES + 1,
            state=state,
        )
        exit_code = getattr(result, "exit_code", None)
        if exit_code != 0:
            raise HookRuntimeError(f"hook {self.hook.name}: command exited with code {exit_code}")
        return getattr(result, "stdout", None) or ""

    def _apply(self, context: HookContext, action: HookAction, target: Any) -> Any:
        if action.action == "deny":
            reason = action.reason or _DEFAULT_DENY_REASON
            if context.point is HookPoint.TOOL_PRE and isinstance(context.payload, ToolCallRequest):
                return build_tool_rejection_message(context.payload, reason)
            raise HookAbort(context.point, reason)
        if action.action == "retry":
            raise HookRetry(action.reason)
        if action.action == "result":
            return self._tool_result(context, action.payload)
        if action.action == "rewrite":
            return apply_rewrite(context.point, target, action.payload)
        return None

    def _tool_result(self, context: HookContext, payload: dict) -> ToolMessage | None:
        request = context.payload
        if not isinstance(request, ToolCallRequest):
            return None
        content = payload.get("content")
        if not isinstance(content, (str, list)):
            logger.warning("[Hook] result ignored hook=%s reason=invalid_content", self.hook.name)
            return None
        status = payload.get("status", "success")
        if status not in VALID_TOOL_STATUS:
            status = "success"
        tool_call = request.tool_call or {}
        try:
            return ToolMessage(
                content=content,
                tool_call_id=tool_call.get("id") or "",
                name=tool_call.get("name") or "",
                status=status,
            )
        except Exception:  # noqa: BLE001 - 构造失败按 fail-open 跳过
            logger.warning("[Hook] result ignored hook=%s reason=invalid_message", self.hook.name)
            return None


def build_hook_handlers(settings: HookSettings | None, resolver: Any) -> HookSet | None:
    """把 hook 配置构造成 ``HookSet``；无可用条目时返回 ``None``。

    顺序即执行顺序，同名条目后者覆盖前者。
    """

    grouped: dict[HookPoint, list[_RuntimeHookHandler]] = {}
    for index, hook in enumerate(settings.enabled_hooks() if settings else []):
        if hook.matcher and hook.event_point not in _TOOLS_POINTS:
            logger.warning("[Hook] ignored index=%s name=%s reason=matcher_requires_tool_point", index, hook.name)
            continue
        grouped.setdefault(hook.event_point, []).append(_RuntimeHookHandler(hook, resolver))
    return HookSet(grouped) if grouped else None


def _matches_tool(matcher: str, tool_name: str) -> bool:
    """``matcher`` 为空 / ``*`` 匹配全部；支持逗号分隔的 shell 通配符。"""

    pattern = (matcher or "").strip()
    if not pattern or pattern == "*":
        return True
    return any(fnmatch.fnmatchcase(tool_name, part.strip()) for part in pattern.split(",") if part.strip())


def _target_of(context: HookContext) -> Any:
    """从点位原生 payload 取实际要编码/改写的对象。

    ``model_pre`` / ``model_post`` 的处理器入参是 ``ProcessorContext``，
    线格式只承载消息列表与模型输出消息，因此在这里取出对应字段。
    """
    if context.point is HookPoint.MODEL_PRE:
        return getattr(context.payload, "messages", None)
    if context.point is HookPoint.MODEL_POST:
        return getattr(context.payload, "response", None)
    return context.payload
