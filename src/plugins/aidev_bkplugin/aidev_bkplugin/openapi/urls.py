# -*- coding: utf-8 -*-

"""
应用态接口
1. 上层入口：bk_plugin/openapi/urls.py
2. 用户信息由接入系统通过 Header 头传入，Key 是 X-BKAIDEV-USER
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
    OpenapiUserOperationViewSet,
)
from aidev_bkplugin.views.answer_stream import answer_history, answer_stream

_router = DefaultRouter()
_router.register("chat_completion", OpenapiChatCompletionViewSet, "chat_completion")
_router.register("abilities", OpenapiAgentAbilitiesViewSet, "abilities")
_router.register("session", OpenapiChatSessionViewSet, "session")
_router.register("session_content", OpenapiChatSessionContentViewSet, "session_content")
_router.register("agent", OpenapiAgentInfoViewSet, "agent_info")
_router.register("user_operation", OpenapiUserOperationViewSet, "user_operation")
_router.register("llms", OpenapiLLMViewSet, "openapi_llms")


urlpatterns = [
    re_path(r"^answer_stream/(?P<trace_id>[a-zA-Z0-9_-]{1,64})/$", answer_stream, name="answer_stream"),
    re_path(r"^answer_history/(?P<trace_id>[a-zA-Z0-9_-]{1,64})/$", answer_history, name="answer_history"),
    re_path("agent/", include(_router.urls)),
]
