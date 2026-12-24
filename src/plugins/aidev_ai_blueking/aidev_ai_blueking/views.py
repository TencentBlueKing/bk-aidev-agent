# -*- coding: utf-8 -*-

import os
from collections.abc import Mapping

from aidev_agent.api.bk_aidev import BKAidevApi
from django.conf import settings
from django.shortcuts import render
from rest_framework.views import APIView

_API_URL_TMPL_KEYS = (
    "BK_API_URL_TMPL",
    "BK_APIGW_MANAGER_URL_TMPL",
    "BK_APIGW_MANAGER_URL_TEMPL",
)


def _first_non_empty_str(*candidates: object) -> str:
    for value in candidates:
        if isinstance(value, str) and (cleaned := value.strip()):
            return cleaned
    return ""


def build_index_context(
    request,
    agent_name: str,
    *,
    app_settings=settings,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """构建首页 home.html 模板上下文。"""
    env = os.environ if environ is None else environ
    user = getattr(request, "user", None)
    saas_path = app_settings.BKAPP_SAAS_PATH
    return {
        "SITE_URL": saas_path,
        "BK_STATIC_URL": saas_path,
        "BK_API_PREFIX": f"{saas_path}/bk_plugin/plugin_api",
        "BK_USER_NAME": getattr(user, "username", ""),
        "BK_TENANT_ID": _first_non_empty_str(
            getattr(user, "tenant_id", ""),
            env.get("BKPAAS_APP_TENANT_ID", ""),
        ),
        "BK_API_URL_TMPL": _first_non_empty_str(
            *(getattr(app_settings, key, "") for key in _API_URL_TMPL_KEYS),
            *(env.get(key, "") for key in _API_URL_TMPL_KEYS),
        ),
        "BK_AGENT_NAME": agent_name,
    }


class IndexView(APIView):
    def get(self, request, *args, **kwargs):
        client = BKAidevApi.get_client()
        result = client.api.retrieve_agent_config(path_params={"agent_code": settings.APP_CODE})
        context = build_index_context(request, agent_name=result["data"]["agent_name"])
        return render(request, "home.html", context=context)
