# -*- coding: utf-8 -*-

from types import SimpleNamespace

from aidev_bkplugin.views import agent as agent_mod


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
