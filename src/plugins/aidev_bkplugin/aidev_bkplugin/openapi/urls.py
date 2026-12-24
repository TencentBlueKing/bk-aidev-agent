# -*- coding: utf-8 -*-

"""
应用态接口
1. 上层入口：bk_plugin/openapi/urls.py
2. 用户信息由接入系统通过 Header 头传入，Key 是 X-BKAIDEV-USER
3. 标准插件的执行思考接口使用原调用应用身份，用户取自执行记录
"""

from django.urls import include, re_path
from rest_framework.routers import DefaultRouter

from aidev_bkplugin.openapi.views import (
    OpenapiAgentAbilitiesViewSet,
    OpenapiAgentInfoViewSet,
    OpenapiChatCompletionViewSet,
    OpenapiChatSessionContentViewSet,
    OpenapiChatSessionViewSet,
    OpenapiLLMViewSet,
    OpenapiPluginExecutionViewSet,
    OpenapiUserOperationViewSet,
)

_router = DefaultRouter()
_router.register("chat_completion", OpenapiChatCompletionViewSet, "chat_completion")
_router.register("abilities", OpenapiAgentAbilitiesViewSet, "abilities")
_router.register("session", OpenapiChatSessionViewSet, "session")
_router.register("session_content", OpenapiChatSessionContentViewSet, "session_content")
_router.register("execution", OpenapiPluginExecutionViewSet, "plugin_execution")
_router.register("agent", OpenapiAgentInfoViewSet, "agent_info")
_router.register("user_operation", OpenapiUserOperationViewSet, "user_operation")
_router.register("llms", OpenapiLLMViewSet, "openapi_llms")


urlpatterns = [
    re_path("agent/", include(_router.urls)),
]
