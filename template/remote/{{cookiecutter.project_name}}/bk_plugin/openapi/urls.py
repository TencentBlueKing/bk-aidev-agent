"""只注册平台可调用的操作，不自动暴露共享视图的其他 action。"""

from django.urls import path
from rest_framework.parsers import MultiPartParser

from bk_plugin.apis.abilities import OpenapiCrawAbilitiesViewSet
from bk_plugin.openapi.views import (
    PlatformChatViewSet,
    PlatformFileViewSet,
    PlatformLLMViewSet,
    PlatformOperationViewSet,
)

urlpatterns = [
    path("agent/chat_completion/", PlatformChatViewSet.as_view({"post": "create"})),
    path("agent/llms/", PlatformLLMViewSet.as_view({"get": "list"})),
    path(
        "agent/session/<str:pk>/pv_files/upload/",
        PlatformFileViewSet.as_view({"post": "pv_files_upload"}, parser_classes=[MultiPartParser]),
    ),
    path(
        "agent/session/<str:pk>/pv_files/", PlatformFileViewSet.as_view({"get": "pv_files", "delete": "delete_pv_file"})
    ),
    path("agent/user_operation/", PlatformOperationViewSet.as_view({"post": "create"})),
    path("agent/abilities/", OpenapiCrawAbilitiesViewSet.as_view({"get": "list"}), name="abilities-list"),
    path(
        "agent/abilities/flush/",
        OpenapiCrawAbilitiesViewSet.as_view({"get": "flush", "post": "flush"}),
        name="abilities-flush",
    ),
]
