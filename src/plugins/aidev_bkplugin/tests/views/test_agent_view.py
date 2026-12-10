# -*- coding: utf-8 -*-

import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

base_mod = types.ModuleType("aidev_bkplugin.views.base")
base_mod.IgnoreClientContentNegotiation = object
base_mod.PluginViewSet = object
base_mod.logger = MagicMock()
sys.modules.setdefault("aidev_bkplugin.views.base", base_mod)

agent_config_mod = types.ModuleType("aidev_bkplugin.services.agent_config")
agent_config_mod.AgentConfigFetcher = MagicMock()
sys.modules.setdefault("aidev_bkplugin.services.agent_config", agent_config_mod)

agent_helpers_mod = types.ModuleType("aidev_bkplugin.services.agent_helpers")
agent_helpers_mod.AgentHelper = MagicMock()
sys.modules.setdefault("aidev_bkplugin.services.agent_helpers", agent_helpers_mod)

from aidev_bkplugin.views import agent as agent_mod  # noqa: E402


def test_agent_info_keeps_role_template_and_variables(mocker):
    role_template = [{"role": "hidden-system", "content": "你是测试助手"}]
    role_variables = [{"field_name": "language", "field_value": "中文"}]
    agent_info = {
        "prompt_setting": {
            "collection_id": 1,
            "collection_content": role_template,
            "collection_variables": role_variables,
            "content": [
                {"role": "hidden-system", "content": "渲染后的系统提示词"},
                {"role": "pause", "content": "请问我可以帮你做什么？"},
            ],
        },
        "otel_info": "sensitive-otel-config",
    }
    get_info = mocker.patch.object(
        agent_mod.AgentConfigFetcher,
        "get_info",
        return_value=agent_info,
    )
    request = SimpleNamespace(query_params={}, user=SimpleNamespace(username="alice"))

    response = agent_mod.AgentInfoViewSet().info(request)

    assert response.data["prompt_setting"]["collection_id"] == 1
    assert response.data["prompt_setting"]["collection_content"] == role_template
    assert response.data["prompt_setting"]["collection_variables"] == role_variables
    assert response.data["prompt_setting"]["content"] == [{"role": "pause", "content": "请问我可以帮你做什么？"}]
    assert "otel_info" not in response.data
    get_info.assert_called_once_with(username="alice", app_code=None)


def test_agent_info_declares_session_fork_capability(mocker):
    agent_info = {"prompt_setting": {"content": []}, "capabilities": ["other"]}
    mocker.patch.object(agent_mod.AgentConfigFetcher, "get_info", return_value=agent_info)
    request = SimpleNamespace(query_params={}, user=SimpleNamespace(username="alice"))

    response = agent_mod.AgentInfoViewSet().info(request)

    assert response.data["capabilities"] == ["other", "session_fork"]


def test_agent_observability_forwards_environment_and_username(mocker):
    payload = {"enabled": True, "trace_url_template": "https://bkm.example.com/?trace_id={trace_id}"}
    mocker.patch.object(agent_mod, "get_paas_environment", return_value="stag")
    view = agent_mod.AgentInfoViewSet()
    view.client = SimpleNamespace(
        api=SimpleNamespace(get_agent_observability=MagicMock(return_value={"data": payload}))
    )

    response = view.observability(SimpleNamespace(user=SimpleNamespace(username="alice"), META={}))

    assert response.data == payload
    view.client.api.get_agent_observability.assert_called_once_with(
        params={"environment": "stag"},
        headers={"X-BKAIDEV-USER": "alice"},
    )


def test_agent_observability_fails_closed_on_platform_error(mocker):
    mocker.patch.object(agent_mod, "get_paas_environment", return_value="prod")
    view = agent_mod.AgentInfoViewSet()
    view.client = SimpleNamespace(
        api=SimpleNamespace(get_agent_observability=MagicMock(side_effect=RuntimeError("404")))
    )

    response = view.observability(SimpleNamespace(user=SimpleNamespace(username="alice"), META={}))

    assert response.data == {"enabled": False}
