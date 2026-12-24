# -*- coding: utf-8 -*-

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aidev_ai_blueking import views as views_mod
from aidev_ai_blueking.views import IndexView, build_index_context


@pytest.mark.parametrize(
    ("request_obj", "setting_attrs", "environ", "expected_tenant", "expected_api_tmpl"),
    [
        (
            SimpleNamespace(user=SimpleNamespace(username="alice", tenant_id="  tenant-user  ")),
            {"BK_API_URL_TMPL": "https://{api_name}.from-settings.example.com"},
            {"BKPAAS_APP_TENANT_ID": "tenant-app", "BK_API_URL_TMPL": "https://{api_name}.from-env.example.com"},
            "tenant-user",
            "https://{api_name}.from-settings.example.com",
        ),
        (
            SimpleNamespace(user=SimpleNamespace(username="alice", tenant_id="  ")),
            {"BK_APIGW_MANAGER_URL_TMPL": "https://{api_name}.from-manager-setting.example.com"},
            {"BKPAAS_APP_TENANT_ID": " tenant-app ", "BK_API_URL_TMPL": "https://{api_name}.from-env.example.com"},
            "tenant-app",
            "https://{api_name}.from-manager-setting.example.com",
        ),
        (
            SimpleNamespace(user=None),
            {},
            {"BKPAAS_APP_TENANT_ID": "tenant-app", "BK_API_URL_TMPL": " https://{api_name}.from-env.example.com "},
            "tenant-app",
            "https://{api_name}.from-env.example.com",
        ),
        (
            SimpleNamespace(user=MagicMock()),
            {"BK_API_URL_TMPL": None},
            {
                "BKPAAS_APP_TENANT_ID": "tenant-app",
                "BK_APIGW_MANAGER_URL_TEMPL": "https://{api_name}.templ.example.com",
            },
            "tenant-app",
            "https://{api_name}.templ.example.com",
        ),
        (
            SimpleNamespace(),
            {},
            {},
            "",
            "",
        ),
    ],
)
def test_build_index_context(request_obj, setting_attrs, environ, expected_tenant, expected_api_tmpl):
    app_settings = SimpleNamespace(BKAPP_SAAS_PATH="/demo-agent", **setting_attrs)
    context = build_index_context(request_obj, "测试小鲸", app_settings=app_settings, environ=environ)

    assert context["BK_TENANT_ID"] == expected_tenant
    assert context["BK_API_URL_TMPL"] == expected_api_tmpl


def test_index_view_renders_home_context(monkeypatch):
    fake_client = MagicMock()
    fake_client.api.retrieve_agent_config.return_value = {"data": {"agent_name": "测试小鲸"}}
    monkeypatch.setattr(views_mod.BKAidevApi, "get_client", MagicMock(return_value=fake_client))
    monkeypatch.setattr(views_mod.settings, "APP_CODE", "demo-agent", raising=False)
    monkeypatch.setattr(views_mod.settings, "BKAPP_SAAS_PATH", "/demo-agent", raising=False)
    monkeypatch.setattr(views_mod.settings, "BK_API_URL_TMPL", "https://{api_name}.apigw.example.com", raising=False)
    captured = {}

    def _fake_render(request, template_name, context=None, **kwargs):
        captured["template_name"] = template_name
        captured["context"] = context
        return "rendered"

    monkeypatch.setattr(views_mod, "render", _fake_render)

    request = SimpleNamespace(user=SimpleNamespace(username="alice", tenant_id="tenant-a"))
    assert IndexView().get(request) == "rendered"
    fake_client.api.retrieve_agent_config.assert_called_once_with(path_params={"agent_code": "demo-agent"})
    assert captured == {
        "template_name": "home.html",
        "context": {
            "SITE_URL": "/demo-agent",
            "BK_STATIC_URL": "/demo-agent",
            "BK_API_PREFIX": "/demo-agent/bk_plugin/plugin_api",
            "BK_USER_NAME": "alice",
            "BK_TENANT_ID": "tenant-a",
            "BK_API_URL_TMPL": "https://{api_name}.apigw.example.com",
            "BK_AGENT_NAME": "测试小鲸",
        },
    }
