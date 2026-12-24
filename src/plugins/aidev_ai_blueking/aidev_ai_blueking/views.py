# -*- coding: utf-8 -*-

import os

from aidev_agent.api.bk_aidev import BKAidevApi
from django.conf import settings
from django.shortcuts import render
from rest_framework.views import APIView


def _resolve_tenant_id(request) -> str:
    """解析当前请求的租户 ID：优先取已登录用户租户，兜底应用租户，非多租户返回空串。"""
    user = getattr(request, "user", None)
    user_tenant_id = getattr(user, "tenant_id", "")
    if isinstance(user_tenant_id, str) and user_tenant_id.strip():
        return user_tenant_id.strip()
    return os.getenv("BKPAAS_APP_TENANT_ID", "").strip()


def _resolve_api_url_tmpl() -> str:
    """解析蓝鲸网关地址模板：优先取 Django settings，依次兜底 PaaS 环境变量。"""
    for value in (
        getattr(settings, "BK_API_URL_TMPL", ""),
        os.getenv("BK_API_URL_TMPL", ""),
        os.getenv("BK_APIGW_MANAGER_URL_TMPL", ""),
        os.getenv("BK_APIGW_MANAGER_URL_TEMPL", ""),
    ):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


class IndexView(APIView):
    def get(self, request, *args, **kwargs):
        client = BKAidevApi.get_client()
        result = client.api.retrieve_agent_config(path_params={"agent_code": settings.APP_CODE})
        agent_name = result["data"]["agent_name"]
        return render(
            request,
            "home.html",
            context=dict(
                SITE_URL=settings.BKAPP_SAAS_PATH,
                BK_STATIC_URL=settings.BKAPP_SAAS_PATH,
                BK_API_PREFIX=settings.BKAPP_SAAS_PATH + "/bk_plugin/plugin_api",
                BK_USER_NAME=getattr(request.user, "username", ""),
                BK_TENANT_ID=_resolve_tenant_id(request),
                BK_API_URL_TMPL=_resolve_api_url_tmpl(),
                BK_AGENT_NAME=agent_name,
            ),
        )
