# -*- coding: utf-8 -*-

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aidev_ai_blueking import views as views_mod
from aidev_ai_blueking.views import IndexView, _resolve_api_url_tmpl, _resolve_tenant_id


class TestResolveTenantId:
    @pytest.mark.parametrize(
        ("user", "env_tenant_id", "expected"),
        [
            (SimpleNamespace(tenant_id="tenant-user"), "tenant-app", "tenant-user"),
            (SimpleNamespace(tenant_id="  tenant-user  "), "tenant-app", "tenant-user"),
            (SimpleNamespace(tenant_id=""), "tenant-app", "tenant-app"),
            (SimpleNamespace(tenant_id="   "), " tenant-app ", "tenant-app"),
            (SimpleNamespace(tenant_id=None), "tenant-app", "tenant-app"),
            (SimpleNamespace(), "tenant-app", "tenant-app"),
            (None, "tenant-app", "tenant-app"),
            (SimpleNamespace(tenant_id=""), None, ""),
            (None, None, ""),
        ],
    )
    def test_resolve_tenant_id(self, monkeypatch, user, env_tenant_id, expected):
        monkeypatch.delenv("BKPAAS_APP_TENANT_ID", raising=False)
        if env_tenant_id is not None:
            monkeypatch.setenv("BKPAAS_APP_TENANT_ID", env_tenant_id)

        request = SimpleNamespace(user=user)
        assert _resolve_tenant_id(request) == expected

    def test_non_str_user_tenant_falls_back_to_env(self, monkeypatch):
        monkeypatch.setenv("BKPAAS_APP_TENANT_ID", "tenant-app")
        request = SimpleNamespace(user=MagicMock())
        assert _resolve_tenant_id(request) == "tenant-app"


class TestResolveApiUrlTmpl:
    @pytest.mark.parametrize(
        ("setting_value", "env_values", "expected"),
        [
            (
                "https://{api_name}.from-settings.example.com",
                {"BK_API_URL_TMPL": "https://{api_name}.from-env.example.com"},
                "https://{api_name}.from-settings.example.com",
            ),
            (
                "",
                {"BK_API_URL_TMPL": " https://{api_name}.from-env.example.com "},
                "https://{api_name}.from-env.example.com",
            ),
            (
                None,
                {"BK_APIGW_MANAGER_URL_TMPL": "https://{api_name}.from-manager.example.com"},
                "https://{api_name}.from-manager.example.com",
            ),
            (
                None,
                {"BK_APIGW_MANAGER_URL_TEMPL": "https://{api_name}.from-templ.example.com"},
                "https://{api_name}.from-templ.example.com",
            ),
            (None, {}, ""),
        ],
    )
    def test_resolve_api_url_tmpl(self, monkeypatch, setting_value, env_values, expected):
        for key in ("BK_API_URL_TMPL", "BK_APIGW_MANAGER_URL_TMPL", "BK_APIGW_MANAGER_URL_TEMPL"):
            monkeypatch.delenv(key, raising=False)
        for key, value in env_values.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(views_mod.settings, "BK_API_URL_TMPL", setting_value, raising=False)

        assert _resolve_api_url_tmpl() == expected


class TestIndexView:
    def test_get_injects_tenant_id_and_api_url_tmpl_into_context(self, monkeypatch):
        fake_client = MagicMock()
        fake_client.api.retrieve_agent_config.return_value = {"data": {"agent_name": "测试小鲸"}}
        monkeypatch.setattr(views_mod.BKAidevApi, "get_client", MagicMock(return_value=fake_client))
        monkeypatch.setattr(views_mod.settings, "APP_CODE", "demo-agent", raising=False)
        monkeypatch.setattr(views_mod.settings, "BKAPP_SAAS_PATH", "/demo-agent", raising=False)
        monkeypatch.setattr(
            views_mod.settings,
            "BK_API_URL_TMPL",
            "https://{api_name}.apigw.example.com",
            raising=False,
        )
        captured = {}

        def _fake_render(request, template_name, context=None, **kwargs):
            captured["template_name"] = template_name
            captured["context"] = context
            return "rendered"

        monkeypatch.setattr(views_mod, "render", _fake_render)

        request = SimpleNamespace(user=SimpleNamespace(username="alice", tenant_id="tenant-a"))
        response = IndexView().get(request)

        assert response == "rendered"
        assert captured["template_name"] == "home.html"
        assert captured["context"] == {
            "SITE_URL": "/demo-agent",
            "BK_STATIC_URL": "/demo-agent",
            "BK_API_PREFIX": "/demo-agent/bk_plugin/plugin_api",
            "BK_USER_NAME": "alice",
            "BK_TENANT_ID": "tenant-a",
            "BK_API_URL_TMPL": "https://{api_name}.apigw.example.com",
            "BK_AGENT_NAME": "测试小鲸",
        }
