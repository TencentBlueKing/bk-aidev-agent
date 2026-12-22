# -*- coding: utf-8 -*-

from logging import getLogger

from aidev_agent.enums import AgentCapability, PromptRole
from aidev_agent.packages.resource_manager import DISABLED_OBSERVABILITY_PAYLOAD
from aidev_agent.services.messages_handler.factory import message_handler_factory
from django.conf import settings
from rest_framework.decorators import action
from rest_framework.views import Response

from aidev_bkplugin.serializers.agent import AgentInfoSerializer
from aidev_bkplugin.services.agent_config import AgentConfigFetcher
from aidev_bkplugin.services.agent_helpers import AgentHelper
from aidev_bkplugin.utils import is_local_dev, set_user_access_token
from aidev_bkplugin.views.base import PluginViewSet

logger = getLogger(__name__)


def _supports_session_steer() -> bool:
    try:
        handler = message_handler_factory.get()
    except Exception:
        return False
    return callable(getattr(handler, "publish_current_control", None))


class AgentInfoViewSet(PluginViewSet):
    @action(detail=False, methods=["GET"], url_path="info", url_name="info")
    def info(self, request):
        slz = AgentInfoSerializer(data=request.query_params)
        slz.is_valid(raise_exception=True)

        # 根据agent code获取agent配置信息
        agent_code = slz.validated_data.get("agent_code")
        agent_info = AgentConfigFetcher.get_info(username=request.user.username, app_code=agent_code).copy()

        conversation_settings = agent_info.get("conversation_settings", {})
        commands = conversation_settings.get("commands", [])
        if isinstance(commands, list):
            for command in commands:
                if not isinstance(command, dict):
                    continue
                command_id = command.get("id")
                command_agent_code = command.get("agent_code")
                if command_id and command_agent_code and command_id == command_agent_code:
                    command["components"] = []
                if command.get("icon") and is_local_dev():
                    command["icon"] = command["icon"].replace("https://", "http://")

        # 新增群聊信息
        agent_info["chat_group"] = {
            "enabled": settings.CHAT_GROUP_ENABLED,
            "staff": settings.CHAT_GROUP_STAFF,
            "username": request.user.username,
        }
        prompt_setting = agent_info.get("prompt_setting", {})
        prompt_setting["content"] = [
            content for content in prompt_setting["content"] if content.get("role") == PromptRole.PAUSE.value
        ]
        agent_info["prompt_setting"] = prompt_setting
        agent_info.pop("otel_info", None)
        # 保留平台原始协议，仅关闭当前消息通道无法执行的引导能力。
        capabilities = agent_info.get("capabilities")
        steer = AgentCapability.SESSION_STEER.value
        if isinstance(capabilities, dict) and capabilities.get(steer) is True and not _supports_session_steer():
            agent_info["capabilities"] = {**capabilities, steer: False}
        return Response(data=agent_info)

    @action(detail=False, methods=["GET"], url_path="ping", url_name="ping")
    def ping(self, request):
        set_user_access_token(request)
        response = Response(data="pong")
        response["Access-Control-Allow-Origin"] = request.headers.get("Origin")
        response["Access-Control-Allow-Credentials"] = "true"
        response["Access-Control-Allow-Methods"] = "GET, OPTIONS"
        response["Access-Control-Max-Age"] = "1000"
        response["Access-Control-Allow-Headers"] = "X-Requested-With, Content-Type"
        return response

    @action(detail=False, methods=["GET"], url_path="observability", url_name="observability")
    def observability(self, request, *args, **kwargs):
        """查询当前访问者在消息栏上的链路观测跳转配置（任意异常均 fail-closed）。"""
        try:
            username = self.get_username()
            rm = self.get_resource_manager()
            if rm is None:
                return Response(data=dict(DISABLED_OBSERVABILITY_PAYLOAD))
            data = rm.get_agent_observability(username=username)
            if not isinstance(data, dict):
                return Response(data=dict(DISABLED_OBSERVABILITY_PAYLOAD))
            return Response(data=data)
        except Exception:
            logger.warning("[AgentInfoViewSet] 获取消息栏观测配置失败，降级关闭入口", exc_info=True)
            return Response(data=dict(DISABLED_OBSERVABILITY_PAYLOAD))

    @action(detail=False, methods=["GET"], url_path="version", url_name="version")
    def version(self, request, *args, **kwargs):
        """获取所有以 aidev 开头的已安装包及其版本"""
        return Response(data=AgentHelper.get_agent_version())


class AgentAccessViewSet(PluginViewSet):
    """访问者对当前智能体的授权状态与权限申请"""

    # 未授权用户也需要查询状态和提交申请，不能走智能体使用权限校验；用户身份由网关 plugin_api 的用户认证保证
    permission_classes = []

    def list(self, request, *args, **kwargs):
        """查询授权状态：authorized / unauthorized / authorization_pending / authorization_rejected"""
        result = self.client.api.get_agent_access_status(headers={"X-BKAIDEV-USER": request.user.username})
        return Response(data=result["data"])

    @action(detail=False, methods=["POST"], url_path="apply", url_name="apply")
    def apply(self, request, *args, **kwargs):
        """提交使用权限申请（加入智能体使用者用户组的 ITSM 单），返回单据链接"""
        result = self.client.api.apply_agent_access(json={}, headers={"X-BKAIDEV-USER": request.user.username})
        return Response(data=result["data"])
