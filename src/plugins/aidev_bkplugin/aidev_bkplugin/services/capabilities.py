# -*- coding: utf-8 -*-
"""独立插件侧智能体能力开关聚合服务。"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from aidev_agent.enums import AGENT_CAPABILITY_KEYS, AgentCapability
from aidev_agent.services.messages_handler.factory import message_handler_factory


class PluginCapabilityService:
    """将平台下发的能力字典与独立插件本地约束收敛为完整 11 键只读布尔字典。

    规则：
    - 平台返回 ``dict`` 时，仅接受已知键的布尔值 True，缺失或类型异常的能力保持关闭。
    - 平台缺失 ``capabilities`` 或返回旧版 ``list`` 时，回退本地基线：
      第三方框架全 ``False``；Flow 仅 ``msg_edit / msg_delete`` 为 ``True``；
      原生单智能体除 ``memory_personal=False`` 外其余为 ``True``。
    - 叠加插件本地约束：
      1) 当前消息处理器未提供 ``publish_current_control`` 时关闭 ``session_steer``；
      2) 按渠道显式禁用能力，小鲸弹窗默认透传提问能力；
      3) 按 ``REQUIRES`` 依赖链收敛。
    """

    FLOW_CAPABILITIES: frozenset[str] = frozenset(
        {
            AgentCapability.MSG_EDIT.value,
            AgentCapability.MSG_DELETE.value,
        }
    )
    REQUIRES: dict[str, tuple[str, ...]] = {
        AgentCapability.TOOL_APPROVAL_RUN_AS_APPROVER.value: (AgentCapability.TOOL_APPROVAL.value,),
    }
    _NATIVE_ENGINE_CODES: frozenset[str] = frozenset({"", "aidev"})

    @classmethod
    def _supports_session_steer(cls) -> bool:
        try:
            handler = message_handler_factory.get()
        except Exception:
            return False
        return callable(getattr(handler, "publish_current_control", None))

    @classmethod
    def _fallback_capabilities(cls, agent_info: dict[str, Any]) -> dict[str, bool]:
        engine_code = agent_info.get("engine_code")
        is_third_party = bool(agent_info.get("is_third_party_agent")) or (
            isinstance(engine_code, str) and engine_code not in cls._NATIVE_ENGINE_CODES
        )
        if is_third_party:
            return {key: False for key in AGENT_CAPABILITY_KEYS}

        if str(agent_info.get("agent_type") or "").lower() == "flow":
            return {key: (key in cls.FLOW_CAPABILITIES) for key in AGENT_CAPABILITY_KEYS}

        return {key: (key != AgentCapability.MEMORY_PERSONAL.value) for key in AGENT_CAPABILITY_KEYS}

    @classmethod
    def build(cls, agent_info: dict[str, Any] | None, disabled_capabilities: Iterable[str] = ()) -> dict[str, bool]:
        info = agent_info if isinstance(agent_info, dict) else {}
        raw = info.get("capabilities")
        if isinstance(raw, dict):
            result = {key: raw.get(key) is True for key in AGENT_CAPABILITY_KEYS}
        else:
            result = cls._fallback_capabilities(info)

        if result.get(AgentCapability.SESSION_STEER.value) and not cls._supports_session_steer():
            result[AgentCapability.SESSION_STEER.value] = False

        if isinstance(disabled_capabilities, str):
            disabled_capabilities = (disabled_capabilities,)
        for capability in disabled_capabilities:
            if capability in result:
                result[capability] = False

        while True:
            changed = False
            for cap, deps in cls.REQUIRES.items():
                if result.get(cap) and not all(result.get(dep, False) for dep in deps):
                    result[cap] = False
                    changed = True
            if not changed:
                break

        return result
