# -*- coding: utf-8 -*-

from logging import getLogger

from aidev_agent.enums import PromptRole
from django.conf import settings
from rest_framework.decorators import action
from rest_framework.views import Response

from aidev_bkplugin.constants import SESSION_FORK_CAPABILITY
from aidev_bkplugin.serializers.agent import AgentInfoSerializer
from aidev_bkplugin.services.agent_config import AgentConfigFetcher
from aidev_bkplugin.services.agent_helpers import AgentHelper
from aidev_bkplugin.utils import get_paas_environment, is_local_dev, set_user_access_token
from aidev_bkplugin.views.base import PluginViewSet

logger = getLogger(__name__)


class AgentInfoViewSet(PluginViewSet):
    @action(detail=False, methods=["GET"], url_path="info", url_name="info")
    def info(self, request):
        slz = AgentInfoSerializer(data=request.query_params)
        slz.is_valid(raise_exception=True)

        # 根据agent code获取agent配置信息
        agent_code = slz.validated_data.get("agent_code")
        agent_info = AgentConfigFetcher.get_info(username=request.user.username, app_code=agent_code)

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
        # 前端按能力探测决定是否显示对应入口；旧版 SDK 没有该字段即视为不支持
        capabilities = agent_info.get("capabilities")
        capabilities = list(capabilities) if isinstance(capabilities, list) else []
        if SESSION_FORK_CAPABILITY not in capabilities:
            capabilities.append(SESSION_FORK_CAPABILITY)
        agent_info["capabilities"] = capabilities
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

    @action(detail=False, methods=["GET"], url_path="version", url_name="version")
    def version(self, request, *args, **kwargs):
        """获取所有以 aidev 开头的已安装包及其版本"""
        return Response(data=AgentHelper.get_agent_version())

    @action(detail=False, methods=["GET"], url_path="observability", url_name="observability")
    def observability(self, request, *args, **kwargs):
        """查询当前访问者对该智能体的监控观测权限与跳转模板，异常统一降级关闭。"""
        username = getattr(getattr(request, "user", None), "username", "") or getattr(request, "META", {}).get(
            "HTTP_X_BKAIDEV_USER", ""
        )
        if not username:
            return Response(data={"enabled": False})

        environment = get_paas_environment()
        try:
            result = self.client.api.get_agent_observability(
                params={"environment": environment},
                headers={"X-BKAIDEV-USER": username},
            )
            data = result.get("data") if isinstance(result, dict) else None
            if isinstance(data, dict):
                return Response(data=data)
            logger.warning("平台观测配置接口响应格式异常: type=%s", type(result).__name__)
        except Exception:
            logger.warning("查询智能体观测配置失败，降级关闭: environment=%s", environment, exc_info=True)
        return Response(data={"enabled": False})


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
