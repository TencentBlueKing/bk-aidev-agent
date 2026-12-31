# -*- coding: utf-8 -*-
"""薄壳模板测试公共 Django 初始化配置。"""

from __future__ import annotations

import os

import django
from django.apps import AppConfig, apps
from django.conf import settings


class AidevBkpluginTestConfig(AppConfig):
    """仅注册 aidev_bkplugin 模型发现，跳过 AgentConfig.ready() 的外部网络与 OTel 副作用。"""

    default_auto_field = "django.db.models.BigAutoField"
    name = "aidev_bkplugin"
    label = "aidev_bkplugin"


os.environ.setdefault("BK_APP_CONFIG_PATH", "bk_plugin_runtime.config")
os.environ.setdefault("BKPAAS_APP_ID", "demo-craw-agent")
os.environ.setdefault("BKPAAS_APP_SECRET", "demo-secret")

if not settings.configured:
    settings.configure(
        RUN_VER="open",
        BK_LOGIN_URL="https://login.example.com",
        BK_LOGIN_INNER_URL="https://login.example.com",
        APP_CODE="demo-craw-agent",
        SECRET_KEY="demo-secret",
        BK_APP_CODE="demo-craw-agent",
        BK_APP_SECRET="demo-secret",
        USER_TOKEN_KEY_NAME="access_token",
        AIDEV_GATEWAY_NAME="bkaidev",
        BK_APIGW_STAGE="stag",
        BK_API_URL_TMPL="https://{api_name}.apigw.example.com",
        BK_APIGW_NAME="demo-craw-agent",
        BK_APIGW_MANAGER_URL_TMPL="https://{api_name}.apigw.example.com",
        CHANNEL_GATEWAY_SERVING_TIMEOUT=180,
        USE_I18N=False,
        TEMPLATES=[{"BACKEND": "django.template.backends.django.DjangoTemplates"}],
        INSTALLED_APPS=[
            "apigw_manager.apigw",
            "django.contrib.contenttypes",
            "django.contrib.auth",
            "bk_plugin_framework.runtime.loghub",
            "bk_plugin_framework.runtime.schedule",
            "bk_plugin.patch",
            "bk_plugin_framework.services.bpf_service",
            "tests.conftest.AidevBkpluginTestConfig",
        ],
        REST_FRAMEWORK={"UNAUTHENTICATED_USER": None},
    )

if not apps.ready:
    django.setup()
