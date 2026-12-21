# -*- coding: utf-8 -*-

import sys
import types
from types import SimpleNamespace

import pytest

base_mod = types.ModuleType("aidev_bkplugin.views.base")
base_mod.PluginViewSet = object
sys.modules.setdefault(base_mod.__name__, base_mod)

from aidev_bkplugin.views import agent as agent_mod  # noqa: E402

if sys.modules.get(base_mod.__name__) is base_mod:
    del sys.modules[base_mod.__name__]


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
    assert "capabilities" not in response.data


@pytest.mark.parametrize("raw", [None, [], ["session_fork"], {}, {"future_key": True}, {"session_steer": False}])
def test_agent_info_passes_through_platform_capabilities(mocker, raw):
    mocker.patch.object(
        agent_mod.AgentConfigFetcher, "get_info", return_value={"prompt_setting": {"content": []}, "capabilities": raw}
    )
    get_handler = mocker.patch.object(agent_mod.message_handler_factory, "get")
    request = SimpleNamespace(query_params={}, user=SimpleNamespace(username="alice"))

    response = agent_mod.AgentInfoViewSet().info(request)

    assert response.data["capabilities"] == raw
    get_handler.assert_not_called()


@pytest.mark.parametrize(
    ("handler", "error", "expected"),
    [
        (SimpleNamespace(publish_current_control=lambda: None), None, True),
        (object(), None, False),
        (None, RuntimeError("unavailable"), False),
    ],
)
def test_agent_info_only_disables_unsupported_steer(mocker, handler, error, expected):
    raw = {"session_steer": True, "ask_user_question": True, "future_key": True, "msg_edit": False}
    info = {"prompt_setting": {"content": []}, "capabilities": raw}
    mocker.patch.object(agent_mod.AgentConfigFetcher, "get_info", return_value=info)
    mocker.patch.object(agent_mod.message_handler_factory, "get", return_value=handler, side_effect=error)
    request = SimpleNamespace(query_params={}, user=SimpleNamespace(username="alice"))

    response = agent_mod.AgentInfoViewSet().info(request)

    assert response.data["capabilities"] == {**raw, "session_steer": expected}
    assert info["capabilities"]["session_steer"] is True
