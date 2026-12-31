"""平台应用分派、身份隔离和业务副作用回归。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aidev_bkplugin.openapi.views import OpenapiPluginViewSet
from aidev_bkplugin.packages.apigw.permissions import ApigwPermission
from aidev_bkplugin.permissions import AgentPluginPermission
from aidev_bkplugin.private.permissions import AgentCallPermission
from aidev_bkplugin.services.llm import LLMService
from aidev_bkplugin.views.session import ChatSessionViewSet
from bk_plugin.apis.abilities import GrantedApigwAppPermission
from bk_plugin.openapi.views import PlatformChatViewSet, PlatformFileViewSet
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import resolve
from rest_framework.test import APIRequestFactory

URLCONF = "bk_plugin_framework.services.bpf_service.urls"
FILES = "session/s1/pv_files/"
BUSINESS = [
    ("chat_completion/", "post"),
    ("llms/", "get"),
    (FILES, "get"),
    (FILES, "delete"),
    (FILES + "upload/", "post"),
    ("user_operation/", "post"),
]
OPERATIONS = BUSINESS + [("abilities/", "get"), ("abilities/flush/", "get"), ("abilities/flush/", "post")]


@pytest.fixture(autouse=True)
def platform(monkeypatch):
    monkeypatch.setattr(settings, "BK_APIGW_GRANTED_APPS", ["platform", settings.APP_CODE], raising=False)
    monkeypatch.setattr(settings, "DEBUG", True, raising=False)
    monkeypatch.setattr(settings, "ENVIRONMENT", "dev", raising=False)
    monkeypatch.setattr(settings, "BKPAAS_ENVIRONMENT", "prod", raising=False)
    monkeypatch.setattr(
        "aidev_bkplugin.openapi.views.USER_MODEL.objects.get_or_create",
        lambda username: (SimpleNamespace(username=username, is_authenticated=True), False),
    )


def invoke(
    endpoint, method, *, app="platform", verified=True, username="alice", login=None, data=None, fmt="json", ticket=None
):
    path = "/openapi/agent/" + endpoint
    match = resolve(path, urlconf=URLCONF)
    headers = {} if username is None else {"HTTP_X_BKAIDEV_USER": username}
    if method == "delete":
        path += "?path=a.txt"
    request = getattr(APIRequestFactory(), method)(path, data=data, format=fmt, **headers)
    if ticket:
        request.COOKIES["bk_ticket"] = ticket
    request.user = SimpleNamespace(username=login, is_authenticated=True) if login else None
    request.app = SimpleNamespace(bk_app_code=app, verified=verified)
    return match.func(request, **match.kwargs)


@pytest.mark.parametrize(("endpoint", "method"), OPERATIONS)
def test_app_first(endpoint, method, monkeypatch):
    view = resolve("/openapi/agent/" + endpoint, urlconf=URLCONF).func
    assert view.login_exempt is True
    cls = view.cls
    assert cls.permission_classes == [GrantedApigwAppPermission]
    assert not cls.authentication_classes
    user = Mock()
    monkeypatch.setattr(OpenapiPluginViewSet, "make_user", user)
    oauth = Mock()
    monkeypatch.setattr("bk_plugin.apis.chat.oauth_client", oauth)
    for app, verified in [
        ("platform", False),
        ("platform", "false"),
        (None, True),
        ("other", True),
        (settings.APP_CODE, True),
    ]:
        assert invoke(endpoint, method, app=app, verified=verified, username=None).status_code == 403
    monkeypatch.setattr(settings, "BK_APIGW_GRANTED_APPS", [])
    assert invoke(endpoint, method).status_code == 403
    user.assert_not_called()
    assert not oauth.mock_calls


@pytest.mark.parametrize(("endpoint", "method"), BUSINESS)
def test_missing_user(endpoint, method, monkeypatch):
    # DRF 的调试页依赖尚未协商的 renderer，按生产配置核对 SDK 原始异常。
    monkeypatch.setattr(settings, "DEBUG", False)
    with pytest.raises(ValueError, match="请提供会话用户名"):
        invoke(endpoint, method, username=None)


@pytest.mark.parametrize(
    "login,header,expected", [("login", None, "login"), (None, "alice", "alice"), ("login", "alice", "login")]
)
def test_sdk_identity(monkeypatch, login, header, expected):
    models = Mock(return_value=[])
    monkeypatch.setattr(LLMService, "list_llms", models)
    assert invoke("llms/", "get", login=login, username=header).status_code == 200
    assert models.call_args.kwargs["username"] == expected


@pytest.mark.parametrize("endpoint", sorted({path for path, _ in OPERATIONS}))
def test_methods(endpoint):
    for method in ("head", "options", "get", "post", "put", "delete", "patch"):
        if (endpoint, method) not in OPERATIONS:
            assert invoke(endpoint, method).status_code == 405


def test_platform_llms_and_probe(monkeypatch):
    models = Mock(return_value=[])
    monkeypatch.setattr(LLMService, "list_llms", models)
    assert invoke("llms/", "get").status_code == 200
    assert models.call_args.kwargs["username"] == models.call_args.kwargs["resource_manager"].username == "alice"
    assert invoke("abilities/", "get", username=None).status_code == 200


def test_platform_operation(monkeypatch):
    dispatch = Mock(return_value={})
    monkeypatch.setattr("aidev_bkplugin.views.user_operation.dispatch", dispatch)
    data = {"session_code": "s1", "operation": "approval_cancel", "payload": {"interrupt_id": "i1"}}
    assert invoke("user_operation/", "post", data=data).status_code == 200
    assert dispatch.call_args.args[:2] == ("approval_cancel", "alice")


def test_chat_uses_sdk_credentials(monkeypatch):
    oauth = Mock()
    oauth.get_access_token.return_value = None
    oauth.get_access_token_by_user.return_value.access_token = "alice-token"
    monkeypatch.setattr("bk_plugin.apis.chat.oauth_client", oauth)
    client = Mock()
    client.invoke_serving.return_value = {"output": ""}
    monkeypatch.setattr(PlatformChatViewSet, "client_cls", Mock(return_value=client))
    monkeypatch.setattr(
        PlatformChatViewSet, "get_resource_manager", Mock(return_value=Mock(get_agent_code=Mock(return_value="agent")))
    )
    monkeypatch.setattr("bk_plugin.apis.chat.SessionManager", Mock())
    data = {"input": "hello", "stream": False}
    assert invoke("chat_completion/", "post", data=data).status_code == 200
    oauth.get_access_token_by_user.assert_called_once_with("alice")
    assert client.invoke_serving.call_args.kwargs["username"] == "alice"
    assert client.invoke_serving.call_args.kwargs["access_token"] == "alice-token"
    oauth.get_access_token_by_user.return_value = None
    assert invoke("chat_completion/", "post", data=data).status_code == 403
    client.invoke_serving.assert_called_once()
    oauth.get_access_token.return_value = SimpleNamespace(access_token="session-token")
    assert invoke("chat_completion/", "post", login="login", data=data).status_code == 200
    assert client.invoke_serving.call_args.kwargs["username"] == "login"
    assert client.invoke_serving.call_args.kwargs["access_token"] == "session-token"
    assert oauth.get_access_token_by_user.call_count == 2


@pytest.mark.parametrize("ticket", [None, "session-ticket"])
def test_files(monkeypatch, ticket):
    rm = Mock(app_code="agent")
    rm.resolve_access_token.return_value = "alice-token"
    monkeypatch.setattr(PlatformFileViewSet, "get_resource_manager", Mock(return_value=rm))
    monkeypatch.setattr(PlatformFileViewSet, "get_client", rm.get_client)
    monkeypatch.setattr(ChatSessionViewSet, "_resolve_third_party_pv_options", Mock(return_value={}))
    monkeypatch.setattr(PlatformFileViewSet, "_resolve_upload_snapshot", Mock(return_value=""))
    service = Mock()
    monkeypatch.setattr("aidev_bkplugin.views.session.SandboxPvFileService", service)
    assert invoke("session/a..b/pv_files/", "delete").status_code == 400
    service.assert_not_called()
    owner = rm.get_client.return_value.api.retrieve_chat_session
    owner.assert_not_called()
    assert invoke(FILES, "get", data={"path": "docs"}, ticket=ticket).status_code == 200
    service.return_value.list_files.assert_called_once_with(session_code="s1", path="docs", since=None, until=None)
    executor = service.call_args.kwargs["executor_info"]
    assert executor["executor"] == "alice"
    if ticket:
        assert executor["bk_ticket_value"] == ticket
        rm.resolve_access_token.assert_not_called()
    else:
        assert executor["access_token"] == rm.resolve_access_token.return_value
        rm.resolve_access_token.assert_called_once_with("alice")
    upload = SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")
    assert invoke(FILES + "upload/", "post", data={"files": [upload]}, fmt="multipart").status_code == 200
    service.return_value.upload_files.assert_called_once_with(
        session_code="s1", files=[{"name": "a.txt", "content": b"hello", "mime_type": "text/plain"}]
    )
    owner.assert_called_once_with(path_params={"session_code": "s1"}, headers={"X-BKAIDEV-USER": "alice"})
    assert invoke(FILES, "delete").status_code == 200
    assert owner.call_count == 2
    service.return_value.delete_file.assert_called_once_with(session_code="s1", path="a.txt")


@pytest.mark.parametrize(
    ("path", "permissions"),
    [
        ("private/agent/chat_completion", [ApigwPermission, AgentCallPermission]),
        ("private/agent/ping", [ApigwPermission]),
        ("plugin_api/chat_completion", [AgentPluginPermission]),
        ("plugin_api/llms", [AgentPluginPermission]),
    ],
)
def test_existing_permissions(path, permissions):
    assert resolve("/" + path + "/", urlconf=URLCONF).func.cls.permission_classes == permissions


@pytest.mark.parametrize("endpoint,method", [(FILES, "delete"), (FILES + "upload/", "post")])
def test_owner_denial_stops_file_operations(monkeypatch, endpoint, method):
    client = Mock()
    client.api.retrieve_chat_session.side_effect = PermissionError
    monkeypatch.setattr(PlatformFileViewSet, "get_client", Mock(return_value=client))
    service = Mock()
    monkeypatch.setattr(PlatformFileViewSet, "_make_pv_file_service", service)
    with pytest.raises(PermissionError):
        invoke(endpoint, method)
    service.assert_not_called()
