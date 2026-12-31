"""平台负责用户鉴权，remote 仅接受已授权应用指定的执行人。"""

import logging

from aidev_bkplugin.views.llm import LLMViewSet
from aidev_bkplugin.views.session import ChatSessionViewSet
from aidev_bkplugin.views.user_operation import UserOperationViewSet
from bkoauth.client import oauth_client
from blueapps.account.decorators import login_exempt
from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpResponseNotAllowed
from django.utils.decorators import method_decorator
from rest_framework.exceptions import ValidationError
from rest_framework.views import APIView

from bk_plugin.apis.abilities import GrantedApigwAppPermission
from bk_plugin.apis.chat import CrawChatCompletionViewSet
from bk_plugin.services.session_validator import SessionCodeValidator

logger = logging.getLogger(__name__)


class PlatformUserMixin:
    authentication_classes = []
    permission_classes = [GrantedApigwAppPermission]
    http_method_names = ["get", "post", "delete"]

    @method_decorator(login_exempt)
    def dispatch(self, request, *args, **kwargs):
        if request.method.lower() not in self.http_method_names or request.method.lower() not in self.action_map:
            return HttpResponseNotAllowed(
                [method.upper() for method in self.action_map if method in self.http_method_names]
            )
        # 跳过 PluginViewSet 的登录态 token 注入及登录用户读取。
        request.user = None
        return APIView.dispatch(self, request, *args, **kwargs)

    def check_permissions(self, request):
        super().check_permissions(request)
        username = request.headers.get("X-BKAIDEV-USER", "").strip()
        if not username:
            raise ValidationError("请提供 X-BKAIDEV-USER")
        request.user = get_user_model()(username=username)


class PlatformChatViewSet(PlatformUserMixin, CrawChatCompletionViewSet):
    def _get_access_token(self, request, username):
        try:
            token = oauth_client.get_access_token_by_user(username)
            return getattr(token, "access_token", "") or ""
        except Exception:
            logger.warning("无法获取平台指定用户的访问凭据")
            return ""


class PlatformLLMViewSet(PlatformUserMixin, LLMViewSet):
    pass


class PlatformOperationViewSet(PlatformUserMixin, UserOperationViewSet):
    pass


class PlatformFileViewSet(PlatformUserMixin, ChatSessionViewSet):
    def check_permissions(self, request):
        super().check_permissions(request)
        if not SessionCodeValidator.is_safe_session_code(self.kwargs["pk"]):
            raise ValidationError("invalid session_code")

    def _make_pv_file_service(self, request, *, session_code=""):
        # 共享文件服务优先使用浏览器票据。平台调用只按执行人换票。
        request.COOKIES.pop(getattr(settings, "BKAUTH_BACKEND_TYPE", "bk_ticket"), None)
        request.META.pop("HTTP_AIDEV_TICKET", None)
        return super()._make_pv_file_service(request, session_code=session_code)
