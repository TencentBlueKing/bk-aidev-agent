# -*- coding: utf-8 -*-

import sys
import types
from types import SimpleNamespace

from aidev_agent.enums import AGENT_CAPABILITY_KEYS, AgentCapability

base_mod = types.ModuleType("aidev_bkplugin.views.base")
base_mod.PluginViewSet = object
sys.modules.setdefault(base_mod.__name__, base_mod)

from aidev_bkplugin.services import capabilities as capabilities_mod  # noqa: E402
from aidev_bkplugin.views import agent as agent_mod  # noqa: E402

if sys.modules.get(base_mod.__name__) is base_mod:
    del sys.modules[base_mod.__name__]


def test_capabilities_only_accept_explicit_true():
    raw = {"ask_user_question": "false", "tool_approval": 1, "tool_approval_run_as_approver": True, "msg_edit": True}
    caps = capabilities_mod.PluginCapabilityService.build({"capabilities": raw})

    assert {key for key, enabled in caps.items() if enabled} == {"msg_edit"}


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


def test_agent_info_consumes_platform_capabilities_dict_and_preserves_ask_user_question(mocker):
    platform_caps = {key: True for key in AGENT_CAPABILITY_KEYS}
    platform_caps["tool_approval"] = False
    platform_caps["unknown_extra_cap"] = True
    agent_info = {"prompt_setting": {"content": []}, "capabilities": platform_caps}
    mocker.patch.object(agent_mod.AgentConfigFetcher, "get_info", return_value=agent_info)
    request = SimpleNamespace(query_params={}, user=SimpleNamespace(username="alice"))

    response = agent_mod.AgentInfoViewSet().info(request)

    caps = response.data["capabilities"]
    assert tuple(caps.keys()) == AGENT_CAPABILITY_KEYS
    assert "unknown_extra_cap" not in caps
    assert caps[AgentCapability.ASK_USER_QUESTION.value] is True
    assert caps[AgentCapability.TOOL_APPROVAL.value] is False
    assert caps[AgentCapability.TOOL_APPROVAL_RUN_AS_APPROVER.value] is False
    assert caps[AgentCapability.SESSION_FORK.value] is True
    assert caps[AgentCapability.MEMORY_PERSONAL.value] is True


def test_agent_info_falls_back_when_platform_returns_legacy_list(mocker):
    agent_info = {"prompt_setting": {"content": []}, "capabilities": ["other"]}
    mocker.patch.object(agent_mod.AgentConfigFetcher, "get_info", return_value=agent_info)
    request = SimpleNamespace(query_params={}, user=SimpleNamespace(username="alice"))

    response = agent_mod.AgentInfoViewSet().info(request)

    caps = response.data["capabilities"]
    assert tuple(caps.keys()) == AGENT_CAPABILITY_KEYS
    assert caps[AgentCapability.SESSION_FORK.value] is True
    assert caps[AgentCapability.MEMORY_PERSONAL.value] is False
    assert caps[AgentCapability.ASK_USER_QUESTION.value] is True


def test_agent_info_fallback_for_flow_and_third_party(mocker):
    flow_info = {"prompt_setting": {"content": []}, "agent_type": "flow"}
    mocker.patch.object(agent_mod.AgentConfigFetcher, "get_info", return_value=flow_info)
    request = SimpleNamespace(query_params={}, user=SimpleNamespace(username="alice"))
    flow_caps = agent_mod.AgentInfoViewSet().info(request).data["capabilities"]
    assert flow_caps[AgentCapability.ASK_USER_QUESTION.value] is False
    assert flow_caps[AgentCapability.MSG_EDIT.value] is True
    assert flow_caps[AgentCapability.MSG_DELETE.value] is True
    assert flow_caps[AgentCapability.SESSION_FORK.value] is False

    third_party_info = {"prompt_setting": {"content": []}, "engine_code": "openclaw"}
    mocker.patch.object(agent_mod.AgentConfigFetcher, "get_info", return_value=third_party_info)
    tp_caps = agent_mod.AgentInfoViewSet().info(request).data["capabilities"]
    assert not any(tp_caps.values())


def test_plugin_capability_disables_session_steer_without_publish_current_control(mocker):
    fake_factory = SimpleNamespace(get=lambda: object())
    mocker.patch.object(capabilities_mod, "message_handler_factory", fake_factory)
    caps = capabilities_mod.PluginCapabilityService.build(
        {"capabilities": {key: True for key in AGENT_CAPABILITY_KEYS}}
    )
    assert caps[AgentCapability.SESSION_STEER.value] is False
    assert caps[AgentCapability.ASK_USER_QUESTION.value] is True


def test_plugin_disabled_capabilities_only_remove_and_cascade():
    raw = {"tool_approval": True, "tool_approval_run_as_approver": True, "ask_user_question": False}
    caps = capabilities_mod.PluginCapabilityService.build(
        {"capabilities": raw}, disabled_capabilities=(AgentCapability.TOOL_APPROVAL, "unknown")
    )
    assert caps == dict.fromkeys(AGENT_CAPABILITY_KEYS, False)
    assert raw["tool_approval"] is True
    assert capabilities_mod.PluginCapabilityService.build({"capabilities": raw})["ask_user_question"] is False


def test_plugin_can_explicitly_disable_question_by_name():
    caps = capabilities_mod.PluginCapabilityService.build({}, disabled_capabilities="ask_user_question")
    assert caps["ask_user_question"] is False
    assert caps["session_fork"] is True


def test_handler_failure_disables_only_steer(mocker):
    mocker.patch.object(capabilities_mod.message_handler_factory, "get", side_effect=RuntimeError)
    caps = capabilities_mod.PluginCapabilityService.build({"capabilities": dict.fromkeys(AGENT_CAPABILITY_KEYS, True)})
    assert caps == {key: key != "session_steer" for key in AGENT_CAPABILITY_KEYS}


def test_third_party_flag_without_engine_code_disables_legacy_defaults():
    caps = capabilities_mod.PluginCapabilityService.build({"is_third_party_agent": True})
    assert caps == dict.fromkeys(AGENT_CAPABILITY_KEYS, False)


def test_missing_agent_info_uses_native_defaults(mocker):
    handler = SimpleNamespace(publish_current_control=lambda: None)
    mocker.patch.object(capabilities_mod.message_handler_factory, "get", return_value=handler)
    caps = capabilities_mod.PluginCapabilityService.build(None)
    assert caps == {key: key != "memory_personal" for key in AGENT_CAPABILITY_KEYS}


def test_empty_capabilities_dict_falls_back_to_local_baseline(mocker):
    handler = SimpleNamespace(publish_current_control=lambda: None)
    mocker.patch.object(capabilities_mod.message_handler_factory, "get", return_value=handler)
    caps = capabilities_mod.PluginCapabilityService.build({"capabilities": {}})
    assert caps == {key: key != "memory_personal" for key in AGENT_CAPABILITY_KEYS}


def test_plugin_disabled_capabilities_accepts_none(mocker):
    handler = SimpleNamespace(publish_current_control=lambda: None)
    mocker.patch.object(capabilities_mod.message_handler_factory, "get", return_value=handler)
    caps = capabilities_mod.PluginCapabilityService.build(
        {"capabilities": dict.fromkeys(AGENT_CAPABILITY_KEYS, True)}, disabled_capabilities=None
    )
    assert caps == dict.fromkeys(AGENT_CAPABILITY_KEYS, True)
