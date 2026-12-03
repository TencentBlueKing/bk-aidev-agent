# -*- coding: utf-8 -*-

import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aidev_agent.services.sandbox_pv_files import IMAGE_DOWNLOAD_URL_EXPIRES_IN
from django.conf import settings

if not settings.configured:
    settings.configure(
        DEFAULT_CHARSET="utf-8",
        INSTALLED_APPS=[],
        PLATFORM_CODE="00",
        REST_FRAMEWORK={},
        USE_I18N=False,
    )

base_mod = types.ModuleType("aidev_bkplugin.views.base")
base_mod.IgnoreClientContentNegotiation = object
base_mod.PluginResourceManager = MagicMock()
base_mod.PluginViewSet = object
base_mod.client = SimpleNamespace(api=MagicMock())
base_mod.logger = MagicMock()
base_mod.resolve_tenant_id = MagicMock()
sys.modules["aidev_bkplugin.views.base"] = base_mod

agent_config_mod = types.ModuleType("aidev_bkplugin.services.agent_config")
agent_config_mod.AgentConfigFetcher = MagicMock()
sys.modules["aidev_bkplugin.services.agent_config"] = agent_config_mod

from aidev_bkplugin.constants import AGUI_PROTOCOL_VERSION  # noqa: E402
from aidev_bkplugin.services import agent_session as agent_session_mod  # noqa: E402
from aidev_bkplugin.views import chat_steer as steer_mod  # noqa: E402
from aidev_bkplugin.views import session as session_mod  # noqa: E402


def _request(query_params=None, username="alice", data=None):
    return SimpleNamespace(
        query_params=query_params or {},
        user=SimpleNamespace(username=username),
        data=data or {},
    )


def _session(session_code, protocol_version=AGUI_PROTOCOL_VERSION):
    return {"session_code": session_code, "protocol_version": protocol_version}


def _view(view_cls, api):
    """构造 view 并注入 mock client。

    view 层已改为按请求取 ``self.client``，不再有模块级 client 可 patch；
    此处 ``PluginViewSet`` 是假基类（object），``client`` 非 property，可直接实例赋值。
    """
    view = view_cls()
    view.client = SimpleNamespace(api=api)
    view.get_username = lambda: "alice"
    resource_manager = MagicMock()
    resource_manager.get_client.return_value = view.client
    view.get_resource_manager = lambda: resource_manager
    return view


@pytest.mark.parametrize("stream_mode", ["steer", "start"])
def test_steer_checks_session_access_and_does_not_start_agent(monkeypatch, stream_mode):
    api = MagicMock()
    handler = MagicMock()
    handler.publish_current_control.return_value = "published"
    monkeypatch.setattr(steer_mod.message_handler_factory, "get", lambda: handler)
    monkeypatch.setattr(steer_mod.LLMService, "get_llm", lambda **_: {"property": {"support_vision": False}})
    data = {
        "session_code": "session",
        "model": "deepseek-v4.1-flash",
        "reasoning_effort": "low",
        "message_id": "input",
        "input": "new direction",
        "execute_kwargs": {"stream": True, "stream_mode": stream_mode, "persist_input": True},
    }
    response = _view(steer_mod.ChatSteerViewSet, api).create(_request(data=data))
    assert response.status_code == 202 and response.data["status"] == "published"
    api.retrieve_chat_session.assert_called_once_with(
        path_params={"session_code": "session"}, headers={"X-BKAIDEV-USER": "alice"}
    )
    handler.publish_current_control.assert_called_once_with(
        "session",
        "input",
        "new direction",
        configuration={"model": "deepseek-v4.1-flash", "support_vision": False, "reasoning_effort": "low"},
    )


def test_steer_rejects_closed_run(monkeypatch):
    handler = MagicMock()
    handler.publish_current_control.side_effect = steer_mod.ControlInputError("NO_ACTIVE_RUN")
    monkeypatch.setattr(steer_mod.message_handler_factory, "get", lambda: handler)
    monkeypatch.setattr(steer_mod.LLMService, "get_llm", lambda **_: {"property": {"support_vision": False}})
    data = {
        "session_code": "session",
        "model": "deepseek-v4.1-flash",
        "reasoning_effort": "low",
        "message_id": "input",
        "input": "new direction",
        "execute_kwargs": {"stream": True, "stream_mode": "steer", "persist_input": True},
    }
    response = _view(steer_mod.ChatSteerViewSet, MagicMock()).create(_request(data=data))
    assert response.status_code == 409 and response.data["code"] == "STEER_RUN_ENDED"


def test_steer_never_publishes_when_session_access_is_denied(monkeypatch):
    handler = MagicMock()
    monkeypatch.setattr(steer_mod.message_handler_factory, "get", lambda: handler)
    view = _view(steer_mod.ChatSteerViewSet, MagicMock())
    view.client.api.retrieve_chat_session.side_effect = PermissionError("denied")
    with pytest.raises(PermissionError):
        view.create(_request(data={"session_code": "session", "message_id": "id", "input": "private input"}))
    handler.publish_current_control.assert_not_called()


def test_list_without_pagination_returns_legacy_array():
    api = MagicMock()
    api.list_chat_session.return_value = {"data": [_session("v2"), _session("v1", "v1")]}
    view = _view(session_mod.ChatSessionViewSet, api)

    response = view.list(_request())

    assert response.data == [_session("v2")]
    api.list_chat_session.assert_called_once_with(
        headers={"X-BKAIDEV-USER": "alice"},
        params={
            "session_type": view.session_type,
            "protocol_version": AGUI_PROTOCOL_VERSION,
        },
    )


def test_list_with_pagination_returns_paginated_data():
    api = MagicMock()
    # 平台已按 protocol_version 过滤，返回纯 v2 分页结构，Agent 侧原样透传
    paginated = {
        "page": 1,
        "num_pages": 1,
        "count": 1,
        "results": [_session("v2")],
    }
    api.list_chat_session.return_value = {"data": paginated}
    view = _view(session_mod.ChatSessionViewSet, api)

    response = view.list(_request({"page": "1", "page_size": "20"}))

    assert response.data == paginated
    api.list_chat_session.assert_called_once_with(
        headers={"X-BKAIDEV-USER": "alice"},
        params={
            "session_type": view.session_type,
            "protocol_version": AGUI_PROTOCOL_VERSION,
            "page": 1,
            "page_size": 20,
        },
    )


def test_list_with_pagination_handles_legacy_backend_array():
    api = MagicMock()
    api.list_chat_session.return_value = {"data": [_session("v2"), _session("v1", "v1")]}

    response = _view(session_mod.ChatSessionViewSet, api).list(_request({"page": "1", "page_size": "20"}))

    assert response.data == [_session("v2")]


def test_list_pagination_params_invalid_fallback_to_default():
    """非法分页参数（0、负数、非数字）回退默认值，并以整数透传给平台"""
    api = MagicMock()
    api.list_chat_session.return_value = {"data": [_session("v2")]}
    view = _view(session_mod.ChatSessionViewSet, api)

    # page=0、page_size=abc 均非法，应回退默认值
    view.list(_request({"page": "0", "page_size": "abc"}))

    api.list_chat_session.assert_called_once_with(
        headers={"X-BKAIDEV-USER": "alice"},
        params={
            "session_type": view.session_type,
            "protocol_version": AGUI_PROTOCOL_VERSION,
            "page": session_mod.DEFAULT_SESSION_PAGE,
            "page_size": session_mod.DEFAULT_SESSION_PAGE_SIZE,
        },
    )


@pytest.mark.parametrize("pagination", [{}, {"page": "1", "page_size": "20"}])
def test_api_session_list_keeps_api_channel(pagination):
    class ApiSessionView(session_mod.ChatSessionViewSet):
        # 与 OpenapiChatSessionViewSet 相同的渠道覆盖。
        channel_type = "api"

    api = MagicMock()
    api.list_chat_session.return_value = {"data": []}
    _view(ApiSessionView, api).list(_request(pagination))
    assert api.list_chat_session.call_args.kwargs["params"]["channel_type"] == "api"


@pytest.mark.parametrize("channel_type", ["popup", "api"])
def test_session_creation_keeps_entry_channel(channel_type):
    api = MagicMock()
    api.create_chat_session.return_value = {"data": _session("new-session")}
    view_class = type("SessionView", (session_mod.ChatSessionViewSet,), {"channel_type": channel_type})
    _view(view_class, api).create(_request(data={"session_name": "new"}))
    assert api.create_chat_session.call_args.kwargs["json"]["channel_type"] == channel_type


@pytest.mark.parametrize("paginated", [False, True])
def test_web_list_keeps_both_channels_returned_by_platform(paginated):
    sessions = [_session("web"), _session("wecom")]
    data = {"page": 1, "num_pages": 1, "count": 2, "results": sessions} if paginated else sessions
    api = MagicMock()
    api.list_chat_session.return_value = {"data": data}
    response = _view(session_mod.ChatSessionViewSet, api).list(_request({"page": "1"} if paginated else {}))
    assert response.data == data
    assert "channel_type" not in api.list_chat_session.call_args.kwargs["params"]


@pytest.mark.parametrize("run_id", ["run-current", None])
def test_stop_clears_stale_notification_before_sending_cancel(monkeypatch, run_id):
    """每轮 stop 先清旧通知，并兼容不传 run_id 的旧前端。"""
    session_code = "session-stop-order"
    call_order = []
    handler = MagicMock()
    handler.has_active_producer.return_value = False
    handler.clear_cancelled_signal.side_effect = lambda code, run_id=None: call_order.append(("clear", code, run_id))
    handler.wait_for_consumer_cancelled.side_effect = lambda code, timeout, run_id=None: (
        call_order.append(("wait", code, run_id)) or True
    )
    api = MagicMock()
    api.stop_chat_session_content.side_effect = lambda **kwargs: (
        call_order.append(("platform_stop",)) or {"data": {"stopped": True}}
    )

    monkeypatch.setattr(session_mod.message_handler_factory, "get", lambda: handler)
    monkeypatch.setattr(
        agent_session_mod.GeneratorStreamingHelper,
        "cancel",
        lambda code, message_handler=None, run_id=None: (
            call_order.append(("cancel", code, message_handler, run_id)) or True
        ),
    )

    request_data = {"session_code": session_code, **({"run_id": run_id} if run_id else {})}
    response = _view(session_mod.ChatSessionContentViewSet, api).stop(_request(data=request_data))

    assert response.data == {"stopped": True}
    assert call_order == [
        ("clear", session_code, run_id),
        ("platform_stop",),
        ("cancel", session_code, handler, run_id),
        ("wait", session_code, run_id),
    ]
    api.stop_chat_session_content.assert_called_once_with(
        json={"session_code": session_code, "producer_active": False},
        headers={"X-BKAIDEV-USER": "alice"},
    )
    handler.mark_stopped.assert_not_called()


def test_stop_cancels_local_stream_when_platform_stop_fails(monkeypatch):
    """平台 stop 失败时仍必须取消本地流，并继续抛出原异常。"""
    handler = MagicMock()
    handler.has_active_producer.return_value = True
    handler.wait_for_consumer_cancelled.return_value = True
    api = MagicMock()
    api.stop_chat_session_content.side_effect = RuntimeError("platform unavailable")
    cancel = MagicMock()

    monkeypatch.setattr(session_mod.message_handler_factory, "get", lambda: handler)
    monkeypatch.setattr(agent_session_mod.GeneratorStreamingHelper, "cancel", cancel)

    with pytest.raises(RuntimeError, match="platform unavailable"):
        _view(session_mod.ChatSessionContentViewSet, api).stop(_request(data={"session_code": "session-stop"}))

    cancel.assert_called_once_with("session-stop", message_handler=handler, run_id=None)
    handler.wait_for_consumer_cancelled.assert_called_once()


def test_batch_delete_forwards_current_user_and_content_ids():
    api = MagicMock()
    api.batch_delete_chat_session_content.return_value = {"data": "OK"}
    view = _view(session_mod.ChatSessionContentViewSet, api)
    request = _request(username="bob", data={"ids": [12, 34]})

    response = view.batch_delete(request)

    api.batch_delete_chat_session_content.assert_called_once_with(
        json={"ids": [12, 34]}, headers={"X-BKAIDEV-USER": "bob"}
    )
    assert response.data == "OK"


def test_create_attaches_image_url_to_user_binary(monkeypatch):
    api = MagicMock()
    api.create_chat_session_content.return_value = {
        "data": {
            "id": 34739,
            "role": "user",
            "session_code": "s1",
            "content": [
                {
                    "filename": "角色.png",
                    "id": "files/角色.png",
                    "mime_type": "image/png",
                    "type": "binary",
                    "url": "https://cdn/role.png",
                },
                {"type": "text", "text": "这个图片内容是啥？"},
            ],
        }
    }
    file_service = MagicMock()
    file_service.get_download_url.return_value = {"download_url": "https://cdn/role.png"}
    monkeypatch.setattr(
        session_mod.ChatSessionViewSet,
        "_make_pv_file_service",
        lambda self, request, **kwargs: file_service,
    )

    payload = {
        "role": "user",
        "session_code": "s1",
        "content": [
            {"filename": "角色.png", "id": "files/角色.png", "mime_type": "image/png", "type": "binary"},
            {"type": "text", "text": "这个图片内容是啥？"},
        ],
    }
    response = _view(session_mod.ChatSessionContentViewSet, api).create(_request(data=payload))

    sent = api.create_chat_session_content.call_args.kwargs["json"]
    assert sent["content"][0]["url"] == "https://cdn/role.png"
    assert "url" not in sent["content"][1]
    file_service.get_download_url.assert_called_once_with(
        session_code="s1",
        path="files/角色.png",
        expires_in=IMAGE_DOWNLOAD_URL_EXPIRES_IN,
    )
    assert response.data["content"][0]["url"] == "https://cdn/role.png"


def test_create_skips_signing_for_text_only_message(monkeypatch):
    api = MagicMock()
    api.create_chat_session_content.return_value = {"data": {"id": 1, "content": "你好"}}
    make_service = MagicMock()
    monkeypatch.setattr(session_mod.ChatSessionViewSet, "_make_pv_file_service", make_service)

    _view(session_mod.ChatSessionContentViewSet, api).create(
        _request(data={"role": "user", "session_code": "s1", "content": "你好"})
    )

    make_service.assert_not_called()
    api.create_chat_session_content.assert_called_once()


def test_create_still_writes_when_image_url_sign_fails(monkeypatch):
    api = MagicMock()
    api.create_chat_session_content.return_value = {"data": {"id": 1}}
    file_service = MagicMock()
    file_service.get_download_url.side_effect = session_mod.SandboxFileError("boom")
    monkeypatch.setattr(
        session_mod.ChatSessionViewSet,
        "_make_pv_file_service",
        lambda self, request, **kwargs: file_service,
    )

    payload = {
        "role": "user",
        "session_code": "s1",
        "content": [{"type": "binary", "id": "files/角色.png", "mime_type": "image/png"}],
    }
    _view(session_mod.ChatSessionContentViewSet, api).create(_request(data=payload))

    sent = api.create_chat_session_content.call_args.kwargs["json"]
    assert "url" not in sent["content"][0]
    api.create_chat_session_content.assert_called_once()


def test_create_keeps_existing_image_url(monkeypatch):
    api = MagicMock()
    api.create_chat_session_content.return_value = {"data": {"id": 1}}
    file_service = MagicMock()
    monkeypatch.setattr(
        session_mod.ChatSessionViewSet,
        "_make_pv_file_service",
        lambda self, request, **kwargs: file_service,
    )

    payload = {
        "role": "user",
        "session_code": "s1",
        "content": [
            {
                "type": "binary",
                "id": "files/角色.png",
                "mime_type": "image/png",
                "url": "https://already/there",
            }
        ],
    }
    _view(session_mod.ChatSessionContentViewSet, api).create(_request(data=payload))

    sent = api.create_chat_session_content.call_args.kwargs["json"]
    assert sent["content"][0]["url"] == "https://already/there"
    file_service.get_download_url.assert_not_called()


def test_create_ignores_preview_url_when_download_url_missing(monkeypatch):
    api = MagicMock()
    api.create_chat_session_content.return_value = {"data": {"id": 1}}
    file_service = MagicMock()
    file_service.get_download_url.return_value = {"preview_url": "https://preview/html"}
    monkeypatch.setattr(
        session_mod.ChatSessionViewSet,
        "_make_pv_file_service",
        lambda self, request, **kwargs: file_service,
    )

    payload = {
        "role": "user",
        "session_code": "s1",
        "content": [{"type": "binary", "id": "files/角色.png", "mime_type": "image/png"}],
    }
    _view(session_mod.ChatSessionContentViewSet, api).create(_request(data=payload))

    sent = api.create_chat_session_content.call_args.kwargs["json"]
    assert "url" not in sent["content"][0]


def test_stop_omits_producer_state_when_detection_fails(monkeypatch):
    """broker 查询异常时保持旧协议，避免平台误判为无 producer。"""
    handler = MagicMock()
    handler.has_active_producer.side_effect = RuntimeError("broker unavailable")
    handler.wait_for_consumer_cancelled.return_value = True
    api = MagicMock()
    api.stop_chat_session_content.return_value = {"data": {"stopped": True}}

    monkeypatch.setattr(session_mod.message_handler_factory, "get", lambda: handler)
    monkeypatch.setattr(agent_session_mod.GeneratorStreamingHelper, "cancel", lambda *args, **kwargs: True)

    view = _view(session_mod.ChatSessionContentViewSet, api)
    response = view.stop(_request(data={"session_code": "session-stop"}))

    assert response.data == {"stopped": True}
    api.stop_chat_session_content.assert_called_once_with(
        json={"session_code": "session-stop"},
        headers={"X-BKAIDEV-USER": "alice"},
    )


def test_fork_forwards_content_id_and_user_ticket(settings):
    settings.BKAUTH_BACKEND_TYPE = "bk_ticket"
    api = MagicMock()
    api.fork_chat_session.return_value = {"data": {"session_code": "s2", "session_name": "排查(1)"}}
    request = SimpleNamespace(
        user=SimpleNamespace(username="alice"),
        COOKIES={"bk_ticket": "t"},
        META={},
        data={"content_id": 1052, "session_code": "ignored"},
    )

    response = _view(session_mod.ChatSessionViewSet, api).fork(request, pk="s1")

    api.fork_chat_session.assert_called_once_with(
        path_params={"session_code": "s1"},
        json={"content_id": 1052},
        headers={"X-BKAIDEV-USER": "alice", "AIDEV-TICKET": "t"},
    )
    assert response.data == {"session_code": "s2", "session_name": "排查(1)"}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"stream_mode": "attach"},
        {"stream": False},
        {"persist_input": False},
    ],
)
def test_chat_steer_rejects_invalid_execution_flags(kwargs):
    from rest_framework.exceptions import ValidationError

    api = MagicMock()
    view = _view(steer_mod.ChatSteerViewSet, api)
    data = {"session_code": "session", "message_id": "id", "input": "direction", "execute_kwargs": kwargs}
    with pytest.raises(ValidationError):
        view.create(_request(data=data))
    api.retrieve_chat_session.assert_not_called()


def test_chat_steer_rejects_unauthorized_model_before_publishing(monkeypatch):
    from rest_framework.exceptions import ValidationError

    handler = MagicMock()
    monkeypatch.setattr(steer_mod.message_handler_factory, "get", lambda: handler)
    monkeypatch.setattr(steer_mod.LLMService, "get_llm", lambda **_: None)
    data = {"session_code": "session", "message_id": "id", "input": "direction", "model": "private"}
    with pytest.raises(ValidationError):
        _view(steer_mod.ChatSteerViewSet, MagicMock()).create(_request(data=data))
    handler.publish_current_control.assert_not_called()
