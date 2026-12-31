# -*- coding: utf-8 -*-
"""被调方 private 路由：提供对话、模型列表和探活接口。"""

from aidev_bkplugin.packages.drf.decorators import login_exempt
from aidev_bkplugin.private.views import PrivatePluginViewSet
from aidev_bkplugin.views.llm import LLMViewSet
from django.http import HttpResponseNotAllowed
from django.urls import include, re_path
from django.utils.decorators import method_decorator
from rest_framework.routers import DefaultRouter

from bk_plugin.apis.chat import PrivateCrawChatCompletionViewSet, PrivateCrawPingViewSet


@method_decorator(login_exempt, name="dispatch")
class PrivateLLMViewSet(PrivatePluginViewSet, LLMViewSet):
    http_method_names = ["get", "options"]

    def dispatch(self, request, *args, **kwargs):
        # DRF 默认将 HEAD 映射到 list，必须在 initial 创建用户之前拒绝。
        if request.method.lower() not in self.http_method_names:
            return HttpResponseNotAllowed(["GET", "OPTIONS"])
        return super().dispatch(request, *args, **kwargs)


_router = DefaultRouter()
_router.register("chat_completion", PrivateCrawChatCompletionViewSet, "private_chat_completion")
_router.register("llms", PrivateLLMViewSet, "private_llms")
_router.register("ping", PrivateCrawPingViewSet, "private_ping")

urlpatterns = (re_path("agent/", include(_router.urls)),)
