# -*- coding: utf-8 -*-
"""应用态 OpenAPI 路由：仅显式暴露薄壳所需受鉴权端点，abilities/flush 仅对平台授权应用开放。"""

from aidev_bkplugin.openapi.views import (
    OpenapiAgentInfoViewSet,
    OpenapiChatSessionContentViewSet,
    OpenapiChatSessionViewSet,
    OpenapiLLMViewSet,
    OpenapiUserOperationViewSet,
)
from django.urls import include, re_path
from rest_framework.routers import DefaultRouter

from bk_plugin.apis.abilities import OpenapiCrawAbilitiesViewSet
from bk_plugin.apis.chat import OpenapiCrawChatCompletionViewSet

_router = DefaultRouter()
_router.register("chat_completion", OpenapiCrawChatCompletionViewSet, "openapi_chat_completion")
_router.register("abilities", OpenapiCrawAbilitiesViewSet, "abilities")
_router.register("session", OpenapiChatSessionViewSet, "session")
_router.register("session_content", OpenapiChatSessionContentViewSet, "session_content")
_router.register("agent", OpenapiAgentInfoViewSet, "agent_info")
_router.register("user_operation", OpenapiUserOperationViewSet, "user_operation")
_router.register("llms", OpenapiLLMViewSet, "openapi_llms")

urlpatterns = (re_path("agent/", include(_router.urls)),)
