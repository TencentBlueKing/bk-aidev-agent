# -*- coding: utf-8 -*-
"""插件 API 路由：chat_completion 直连 Channel Gateway，其余会话/分享/配置接口复用 aidev_bkplugin。"""

from django.urls import include, path, re_path
from rest_framework.routers import DefaultRouter

from bk_plugin.apis.chat import CrawChatCompletionViewSet

_router = DefaultRouter()
_router.register("chat_completion", CrawChatCompletionViewSet, "chat_completion")

urlpatterns = (
    re_path("", include(_router.urls)),
    path("", include("aidev_bkplugin.urls")),
)
