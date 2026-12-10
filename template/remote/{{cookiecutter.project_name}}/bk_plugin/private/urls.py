# -*- coding: utf-8 -*-
"""被调方 private 路由：仅显式暴露受 AgentCallPermission 鉴权的薄壳对话接口。"""

from django.urls import include, re_path
from rest_framework.routers import DefaultRouter

from bk_plugin.apis.chat import PrivateCrawChatCompletionViewSet, PrivateCrawPingViewSet

_router = DefaultRouter()
_router.register("chat_completion", PrivateCrawChatCompletionViewSet, "private_chat_completion")
_router.register("ping", PrivateCrawPingViewSet, "private_ping")

urlpatterns = (re_path("agent/", include(_router.urls)),)
