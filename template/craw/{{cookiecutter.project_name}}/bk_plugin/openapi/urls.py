# -*- coding: utf-8 -*-
"""应用态 OpenAPI 路由：chat_completion 直连 Channel Gateway，其余接口复用 aidev_bkplugin.openapi。"""

from django.urls import include, path, re_path
from rest_framework.routers import DefaultRouter

from bk_plugin.apis.chat import CrawChatCompletionViewSet

_router = DefaultRouter()
_router.register("chat_completion", CrawChatCompletionViewSet, "openapi_chat_completion")

urlpatterns = (
    re_path("", include(_router.urls)),
    path("", include("aidev_bkplugin.openapi.urls")),
)
