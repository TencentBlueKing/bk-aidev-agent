"""验证 remote 的插件发现、调用及路由权限。"""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aidev_bkplugin.private.views import PrivatePluginViewSet
from aidev_bkplugin.services.llm import LLMService
from aidev_bkplugin.utils import is_local_dev
from aidev_bkplugin.views.llm import LLMViewSet
from bk_plugin.openapi.urls import urlpatterns
from bk_plugin_framework.hub import VersionHub
from django.conf import settings
from django.test import override_settings
from django.urls import Resolver404, resolve
from rest_framework.test import APIRequestFactory, force_authenticate

URLCONF = "bk_plugin_framework.services.bpf_service.urls"


def test_removed_assistant_cannot_be_invoked():
    version = "1.0.0assistant"
    assert version not in VersionHub.versions()
    plugin_dir = Path(__file__).resolve().parents[1] / "bk_plugin"
    assert not (plugin_dir / "forms" / "1.0.0" / "form.js").exists()
    path = f"/invoke/{version}"
    match = resolve(path, urlconf=URLCONF)
    request = APIRequestFactory().post(path, {"inputs": {}, "context": {}}, format="json")
    assert match.func.cls().post(request, **match.kwargs).status_code == 404


@pytest.mark.parametrize("endpoint", ["chat_completion", "llms", "abilities", "abilities/flush"])
@pytest.mark.parametrize("alias", ["x/agent/{}/", "agent/{}.json", "agent/{}.json/"])
def test_openapi_aliases_are_unreachable(endpoint, alias):
    with pytest.raises(Resolver404):
        resolve("/openapi/" + alias.format(endpoint), urlconf=URLCONF)


@pytest.mark.parametrize(
    "suffix",
    [
        "",
        "agent/",
        "agent/.json",
        "agent/session.json",
        "agent/session/",
        "agent/session/123/",
        "agent/session_content/",
        "agent/session_content/123/",
        "agent/agent/",
        "agent/agent/info/",
        "agent/agent/ping/",
        "agent/agent/version/",
        "agent/session/123/pv_files/stat/",
        "agent/session/123/pv_files/preview/",
        "agent/session/123/pv_files/download_url/",
    ],
)
def test_removed_openapi_routes(suffix):
    with pytest.raises(Resolver404):
        resolve("/openapi/" + suffix, urlconf=URLCONF)


@pytest.mark.parametrize(
    "suffix", ["llms/", "session/", "session_content/", "agent/info/", "user_operation/", "session/123/pv_files/"]
)
def test_plugin_api_routes_remain(suffix):
    assert resolve("/plugin_api/" + suffix, urlconf=URLCONF).func.cls.__module__.startswith("aidev_bkplugin.")


def test_openapi_route_count():
    assert len(urlpatterns) == 7
    expected = {
        "chat_completion": {"post"},
        "llms": {"get"},
        "session/abc/pv_files/upload": {"post"},
        "session/abc/pv_files": {"get", "delete"},
        "user_operation": {"post"},
        "abilities": {"get"},
        "abilities/flush": {"get", "post"},
    }
    for endpoint, methods in expected.items():
        match = resolve(f"/openapi/agent/{endpoint}/", urlconf=URLCONF)
        assert set(match.func.actions) - {"head"} == methods


@pytest.mark.parametrize("method", ["get", "post"])
@override_settings(ENVIRONMENT="prod", BK_APIGW_GRANTED_APPS=["platform-test"])
def test_flush_requires_granted_app(method, monkeypatch):
    path = "/openapi/agent/abilities/flush/"
    clear = Mock()
    monkeypatch.setattr("bk_plugin.apis.abilities.cache.clear", clear)
    view = resolve(path, urlconf=URLCONF).func
    factory = APIRequestFactory()
    for verified, code in [(False, "platform-test"), (True, "other")]:
        request = getattr(factory, method)(path)
        request.app = SimpleNamespace(verified=verified, bk_app_code=code)
        assert view(request).status_code == 403
    clear.assert_not_called()
    request = getattr(factory, method)(path)
    request.app = SimpleNamespace(verified=True, bk_app_code="platform-test")
    assert view(request).status_code == 200
    clear.assert_called_once_with()


@override_settings(ENVIRONMENT="dev", DEBUG=True, BK_APIGW_GRANTED_APPS=["platform-test"])
def test_flush_head_does_not_clear_cache(monkeypatch):
    path = "/openapi/agent/abilities/flush/"
    clear = Mock()
    monkeypatch.setattr("bk_plugin.apis.abilities.cache.clear", clear)
    request = APIRequestFactory().head(path)
    request.app = SimpleNamespace(verified=True, bk_app_code="platform-test")
    response = resolve(path, urlconf=URLCONF).func(request)
    assert response.status_code == 405
    clear.assert_not_called()


def test_private_models_route_removed():
    with pytest.raises(Resolver404):
        resolve("/private/agent/models/", urlconf=URLCONF)


def test_private_llms_preserves_login_exemption():
    match = resolve("/private/agent/llms/", urlconf=URLCONF)
    assert match.url_name == "private_llms-list"
    view = match.func
    chat = resolve("/private/agent/chat_completion/", urlconf=URLCONF).func
    assert view.cls.permission_classes == chat.cls.permission_classes == PrivatePluginViewSet.permission_classes
    assert view.cls.list is LLMViewSet.list
    assert view.actions["get"] == "list"
    assert view.login_exempt is chat.login_exempt is is_local_dev()


@pytest.mark.parametrize(
    ("verified", "allowed", "expected_status"),
    [(False, True, 403), (True, False, 403), (True, True, 200)],
)
@override_settings(ENVIRONMENT="prod", BKPAAS_ENVIRONMENT="prod")
def test_private_llms_get_dispatch(monkeypatch, verified, allowed, expected_status):
    path = "/private/agent/llms/"
    view = resolve(path, urlconf=URLCONF).func
    filters = {"llm_type": "chat.completion", "fuzzy": "demo", "supports": "vision"}
    request = APIRequestFactory().get(path, filters, HTTP_X_BKAIDEV_USER="other")
    request.app = SimpleNamespace(verified=verified, bk_app_code="caller")
    # 模拟网关注入的用户，保留视图的 initial、权限检查和响应封装。
    request.user = SimpleNamespace(username="alice", is_authenticated=True)
    force_authenticate(request, user=request.user)
    lookup = Mock(return_value=(request.user, False))
    monkeypatch.setattr("aidev_bkplugin.openapi.views.USER_MODEL.objects.get_or_create", lookup)
    access = Mock(return_value={"allowed": allowed})
    monkeypatch.setattr(
        "aidev_bkplugin.private.permissions.resource_manager",
        Mock(return_value=SimpleNamespace(check_agent_call_permission=access)),
    )
    models = [{"llm_name": "demo"}]
    list_llms = Mock(return_value=models)
    monkeypatch.setattr(LLMService, "list_llms", list_llms)

    response = view(request)

    lookup.assert_called_once_with(username="alice")
    if verified:
        access.assert_called_once_with(caller_app_code="caller", username="alice")
    else:
        access.assert_not_called()
    assert response.status_code == expected_status
    if expected_status == 403:
        assert response.data["result"] is False
        list_llms.assert_not_called()
        return

    assert response.data["result"] is True
    assert response.data["data"] == models
    list_llms.assert_called_once()
    manager = list_llms.call_args.kwargs["resource_manager"]
    assert manager.username == "alice"
    list_llms.assert_called_once_with(username="alice", resource_manager=manager, **filters)


def test_private_llms_head_rejected_before_user_lookup(monkeypatch):
    path = "/private/agent/llms/"
    match = resolve(path, urlconf=URLCONF)
    initial = Mock()
    monkeypatch.setattr(match.func.cls, "initial", initial)
    response = match.func(APIRequestFactory().head(path))
    assert response.status_code == 405
    initial.assert_not_called()


@pytest.mark.parametrize("path", ["/plugin_api/chat_completion.json", "/private/agent/ping.json"])
def test_other_routes_keep_format_suffixes(path):
    assert resolve(path, urlconf=URLCONF).kwargs["format"] == "json"


def test_remote_startup():
    # 独立进程绕开 conftest 中的最小 Django 配置。
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
        "DJANGO_SETTINGS_MODULE": "bk_plugin.patch.plugin",
        "BKAI_AGENT_OTEL_ENABLED": "false",
        "BK_APP_CONFIG_PATH": "bk_plugin_runtime.config",
        "BK_PAAS_HOST": "https://example.com",
        "BKPAAS_URL": "https://example.com",
        "BKPAAS_LOGIN_URL": "https://login.example.com",
        "BK_APIGW_GRANTED_APPS": "platform-test",
        "APP_ID": "demo-craw-agent",
        "BKPAAS_APP_ID": "demo-craw-agent",
        "APP_TOKEN": settings.SECRET_KEY,
        "BKPAAS_APP_SECRET": settings.SECRET_KEY,
    }
    subprocess.run(
        [sys.executable, "-m", "tests.check_remote_startup"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        check=True,
        timeout=60,
    )
