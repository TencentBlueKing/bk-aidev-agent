# -*- coding: utf-8 -*-
"""工作区 hook 装配测试：HookSettings 随 AgentConfig 下发，handler 由 Chat 层构造并注入。"""

from __future__ import annotations

import json

from aidev_agent.packages.resource_manager.base import BaseResourceManager, _hook_settings_from_env
from aidev_agent.pydantic_models import HookSettings

PV = {"volume_id": "vol-1", "mount_path": "agent"}
HOOK = {
    "name": "guard",
    "event_point": "tool_pre",
    "matcher": "execute",
    "handler_type": "paas_sandbox",
    "handler_params": {"runtime_name": "ptc", "runtime_pv": PV, "runtime_command": "python3 $STORAGE_PATH/agent/a.py"},
}


def test_env_supplies_hook_settings(monkeypatch) -> None:
    monkeypatch.setenv("BKAI_AGENT_HOOKS", json.dumps({"hooks": [HOOK]}))

    settings = _hook_settings_from_env()

    [hook] = settings.enabled_hooks()
    assert hook.name == "guard" and hook.matcher == "execute"
    assert hook.handler_params["runtime_pv"] == PV


def test_missing_or_invalid_env_degrades(monkeypatch) -> None:
    monkeypatch.delenv("BKAI_AGENT_HOOKS", raising=False)
    assert _hook_settings_from_env() == HookSettings()

    monkeypatch.setenv("BKAI_AGENT_HOOKS", "{bad")
    assert _hook_settings_from_env() == HookSettings()

    broken = {**HOOK, "handler_params": {"runtime_name": "ptc"}}
    monkeypatch.setenv("BKAI_AGENT_HOOKS", json.dumps({"hooks": [broken]}))
    assert _hook_settings_from_env() == HookSettings()


def test_base_get_agent_config_carries_hook_settings(monkeypatch) -> None:
    monkeypatch.setenv("BKAI_AGENT_HOOKS", json.dumps({"hooks": [HOOK]}))
    monkeypatch.setattr(
        BaseResourceManager,
        "retrieve_agent_config",
        lambda self, agent_code, version=None, **kwargs: {
            "agent_name": "a",
            "prompt_setting": {},
            "knowledgebase_settings": {"knowledgebases": []},
        },
    )
    monkeypatch.setattr(BaseResourceManager, "get_client", lambda self, **kwargs: None)
    manager = object.__new__(BaseResourceManager)

    config = BaseResourceManager.get_agent_config(manager, "agent")

    assert [hook.name for hook in config.hook_settings.enabled_hooks()] == ["guard"]
