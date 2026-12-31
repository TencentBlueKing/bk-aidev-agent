"""验证 remote 的插件发现、调用及实际同步资源。"""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from aidev_bkplugin.private.views import PrivatePluginViewSet
from aidev_bkplugin.services.llm import LLMService
from aidev_bkplugin.utils import is_local_dev
from aidev_bkplugin.views.llm import LLMViewSet
from apigw_manager.apigw.helper import Definition
from bk_plugin.openapi.urls import urlpatterns
from bk_plugin_framework.hub import VersionHub
from bk_plugin_framework.services.bpf_service.management.commands.sync_apigateway_if_changed import (
    Command as FrameworkCommand,
)
from django.conf import settings
from django.core.management import get_commands, load_command_class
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


@pytest.mark.parametrize("subpath", [False, True])
def test_remote_gateway_resources(tmp_path, subpath, monkeypatch):
    with override_settings(BASE_DIR=tmp_path, BK_PLUGIN_APIGW_BACKEND_SUB_PATH=subpath):
        target = tmp_path / "resources.yaml"
        name = "sync_apigateway_if_changed"
        assert get_commands()[name] == "bk_plugin.patch"
        command = load_command_class(get_commands()[name], name)
        invoke = Mock()
        save = Mock()
        monkeypatch.setattr(f"{FrameworkCommand.__module__}.call_command", invoke)
        monkeypatch.setattr(FrameworkCommand, "_get_last_sync_hash", lambda self: "")
        monkeypatch.setattr(FrameworkCommand, "_save_sync_hash", save)
        monkeypatch.setattr(FrameworkCommand, "_fetch_public_key", Mock())
        (tmp_path / "definition.yaml").write_text("version: 1")

        # 模拟从框架默认资源升级，沿用上次成功同步的组合哈希。
        framework = FrameworkCommand()
        framework.handle()
        old_hash = framework._calculate_yaml_hash(target)
        expected = Definition.load_from(target, {"settings": settings}).loaded
        previous_hash = save.call_args.args[0]
        monkeypatch.setattr(command, "_get_last_sync_hash", lambda: previous_hash)
        invoke.reset_mock()
        save.reset_mock()
        command.handle()
        assert invoke.call_args_list == [call("generate_definition_yaml", "--render"), call("sync_drf_apigateway")]
        assert command._calculate_yaml_hash(target) != old_hash
        saved_hash = save.call_args.args[0]
        assert saved_hash != previous_hash
        save.assert_called_once_with(saved_hash, success=True)
        monkeypatch.setattr(command, "_get_last_sync_hash", lambda: saved_hash)
        invoke.reset_mock()
        command.handle()
        invoke.assert_called_once_with("generate_definition_yaml", "--render")
        actual = Definition.load_from(target, {"settings": settings}).loaded
        expected["paths"].pop("/bk_plugin/openapi/")
        for endpoint, methods in {
            "chat_completion": {"post": "openapi_chat_completion"},
            "llms": {"get": "openapi_llms"},
            "session/{code}/pv_files/upload": {"post": "openapi_pv_upload"},
            "session/{code}/pv_files": {"get": "openapi_pv_list", "delete": "openapi_pv_delete"},
            "user_operation": {"post": "openapi_user_operation"},
            "abilities": {"get": "openapi_abilities"},
            "abilities/flush": {"get": "openapi_abilities_flush_get", "post": "openapi_abilities_flush_post"},
        }.items():
            path = f"/bk_plugin/openapi/agent/{endpoint}/"
            match = resolve(path.removeprefix("/bk_plugin").format(code="abc"), urlconf=URLCONF)
            operations = actual["paths"].pop(path)
            assert set(operations) == set(methods) == set(match.func.actions) - {"head"}
            for method, operation_id in methods.items():
                assert operations[method]["operationId"] == operation_id
                if "{code}" in endpoint:
                    assert operations[method]["parameters"] == [
                        {"in": "path", "name": "code", "required": True, "schema": {"type": "string"}}
                    ]
                if endpoint.endswith("/upload"):
                    assert "multipart/form-data" in operations[method]["requestBody"]["content"]
                config = operations[method]["x-bk-apigateway-resource"]
                assert config["authConfig"]["userVerifiedRequired"] is False
                assert config["authConfig"]["appVerifiedRequired"] is True
                assert config["matchSubpath"] is False
                assert config["backend"]["matchSubpath"] is False
                assert config["backend"]["method"] == method
                assert config["backend"]["path"] == ("/{env.api_sub_path}" if subpath else "") + path
        private = actual["paths"]["/bk_plugin/private/"]["x-bk-apigateway-method-any"]["x-bk-apigateway-resource"]
        assert private["matchSubpath"] is True
        assert private["authConfig"]["appVerifiedRequired"] is True
        assert private["authConfig"]["userVerifiedRequired"] is True
        assert actual == expected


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


def test_runtime_command_discovery():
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
