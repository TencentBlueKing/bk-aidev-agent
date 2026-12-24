# -*- coding: utf-8 -*-

from logging import getLogger
from threading import Lock

from aidev_agent.enums import ChannelType
from blueapps.account.decorators import login_exempt
from cachetools import TTLCache
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.utils.decorators import method_decorator
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response

from aidev_bkplugin.packages.apigw.permissions import ApigwPermission
from aidev_bkplugin.packages.drf.renderers import APIRenderer
from aidev_bkplugin.permissions import AgentPluginPermission
from aidev_bkplugin.services.agent_helpers import AgentHelper
from aidev_bkplugin.services.execution_preview import (
    PREVIEW_ERROR_MESSAGES,
    get_preview_execution_error,
    get_turn_reasoning_messages,
    output_stream_capability,
)
from aidev_bkplugin.views.agent import AgentInfoViewSet
from aidev_bkplugin.views.base import PluginResourceManager, PluginViewSet
from aidev_bkplugin.views.chat import ChatCompletionViewSet
from aidev_bkplugin.views.llm import LLMViewSet
from aidev_bkplugin.views.session import ChatSessionContentViewSet, ChatSessionViewSet
from aidev_bkplugin.views.user_operation import UserOperationViewSet

USER_MODEL = get_user_model()

logger = getLogger(__name__)

# Cache only the filtered turn in this process, never the full conversation.
_reasoning_cache = TTLCache(maxsize=64, ttl=30)
_reasoning_lock = Lock()


class OpenapiPluginViewSet(PluginViewSet):
    # 请求必须来自 apigw
    permission_classes = [ApigwPermission, AgentPluginPermission]

    def initial(self, request, *args, **kwargs):
        """在此方法中，将用户信息添加到请求中"""
        username = getattr(request.user, "username", None) or self.get_openapi_username()
        if not username:
            raise ValueError("请提供会话用户名")
        request.user = self.make_user(username)
        return super().initial(request, *args, **kwargs)

    def get_openapi_username(self):
        """获取应用态接口用户名"""
        return self.request.META.get("HTTP_X_BKAIDEV_USER")

    def make_user(self, username: str):
        if not username:
            return None
        user, _ = USER_MODEL.objects.get_or_create(username=username)
        return user


class OpenapiChatCompletionViewSet(OpenapiPluginViewSet, ChatCompletionViewSet):
    @property
    def channel_type(self):
        return ChannelType.API.value


class OpenapiAgentAbilitiesViewSet(OpenapiPluginViewSet):
    """
    获取智能体依赖包
    此接口不鉴权，同时也不需要用户信息
    """

    permission_classes = []

    def list(self, request, *args, **kwargs):
        """获取所有以 aidev 开头的已安装包及其版本"""
        return Response(data=AgentHelper.get_agent_version())

    @action(detail=False, methods=["GET"], url_path="flush", url_name="flush")
    def flush(self, request, *args, **kwargs):
        """刷新缓存"""
        cache.clear()
        return Response(data={"message": "缓存已清除"})


class OpenapiChatSessionViewSet(OpenapiPluginViewSet, ChatSessionViewSet):
    @property
    def channel_type(self):
        return ChannelType.API.value


class OpenapiChatSessionContentViewSet(OpenapiPluginViewSet, ChatSessionContentViewSet):
    pass


@method_decorator(login_exempt, name="dispatch")
class OpenapiPluginExecutionViewSet(PluginViewSet):
    """标准插件执行的查询接口。"""

    authentication_classes = []
    # 此接口校验原调用应用和节点执行标识，用户取自执行记录。
    permission_classes = []
    renderer_classes = [APIRenderer]
    http_method_names = ["get"]
    lookup_field = "trace_id"
    lookup_value_regex = r"[a-zA-Z0-9_-]{1,64}"

    @staticmethod
    def _error(reason: str, status_code: int) -> Response:
        return Response(
            data={"message": PREVIEW_ERROR_MESSAGES[reason], "reason": reason},
            status=status_code,
        )

    def finalize_response(self, request, response, *args, **kwargs):
        data = response.data if isinstance(response, Response) else None
        reason = data.get("reason") if isinstance(data, dict) else None
        response = super().finalize_response(request, response, *args, **kwargs)
        if reason:
            response.data["data"] = {"reason": reason}
        response["Cache-Control"] = "no-store"
        return response

    @action(["GET"], url_path="reasoning", detail=True)
    def reasoning(self, request, trace_id: str, **kwargs):
        """读取本次插件执行所属会话轮次的思考消息。"""
        if not output_stream_capability():
            return self._error("unsupported", status.HTTP_404_NOT_FOUND)

        # 旧版框架仍可启动，其执行查询接口只在启用预览后加载。
        from bk_plugin_framework.constants import State
        from bk_plugin_framework.kit.execution import (
            InvalidExecutionRecord,
            get_execution,
            require_execution_caller,
            verified_caller_app_code,
        )

        if not verified_caller_app_code(request):
            return self._error("not_found", status.HTTP_404_NOT_FOUND)
        try:
            execution = get_execution(trace_id)
            if execution is None:
                return self._error("not_found", status.HTTP_404_NOT_FOUND)
            require_execution_caller(request, execution)
        except PermissionDenied:
            return self._error("not_found", status.HTTP_404_NOT_FOUND)
        except InvalidExecutionRecord:
            return self._error("unsupported", status.HTTP_409_CONFLICT)

        reason = get_preview_execution_error(execution, request)
        if reason is not None:
            return self._error(reason, status.HTTP_404_NOT_FOUND if reason == "not_found" else status.HTTP_409_CONFLICT)
        if execution.state not in {State.SUCCESS, State.FAIL}:
            return self._error("not_ready", status.HTTP_409_CONFLICT)

        from aidev_bkplugin.services.agent_session import SessionManager

        storage = execution.storage
        session_code, turn_id = storage.get("session_code"), storage.get("turn_id")
        if not session_code or not turn_id:
            return self._error("unsupported", status.HTTP_409_CONFLICT)
        tenant_id = storage.get("preview_tenant", {}).get("id", "")
        username = storage.get("plugin_username") or ""
        key = (tenant_id, trace_id, session_code, turn_id, username)
        with _reasoning_lock:
            messages = _reasoning_cache.get(key)
        if messages is None:
            resource_manager = PluginResourceManager(username="", tenant_id=tenant_id) if tenant_id else None
            contents = SessionManager(username, resource_manager=resource_manager).list_session_contents(session_code)
            messages = get_turn_reasoning_messages(contents, turn_id)
            # A terminal execution can precede the final history write.
            if messages and sum(len(text) for m in messages for text in m["content"]) <= 65536:
                with _reasoning_lock:
                    _reasoning_cache[key] = messages
        return Response(data={"messages": messages})


class OpenapiAgentInfoViewSet(OpenapiPluginViewSet, AgentInfoViewSet):
    pass


class OpenapiUserOperationViewSet(OpenapiPluginViewSet, UserOperationViewSet):
    pass


class OpenapiLLMViewSet(OpenapiPluginViewSet, LLMViewSet):
    """应用态 LLM 列表接口：供小鲸等已发布智能体入口拉取空间可用模型。"""
