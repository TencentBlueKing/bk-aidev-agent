"""平台负责用户鉴权，remote 复用 SDK 的 OpenAPI 用户处理。"""

from aidev_bkplugin.openapi.views import OpenapiPluginViewSet
from aidev_bkplugin.views.llm import LLMViewSet
from aidev_bkplugin.views.session import ChatSessionViewSet
from aidev_bkplugin.views.user_operation import UserOperationViewSet
from blueapps.account.decorators import login_exempt
from django.http import HttpResponseNotAllowed
from django.utils.decorators import method_decorator
from rest_framework.exceptions import ValidationError

from bk_plugin.apis.abilities import GrantedApigwAppPermission
from bk_plugin.apis.chat import CrawChatCompletionViewSet
from bk_plugin.services.session_validator import SessionCodeValidator


class PlatformOpenapiViewSet(OpenapiPluginViewSet):
    authentication_classes = []
    permission_classes = [GrantedApigwAppPermission]
    http_method_names = ["get", "post", "delete"]

    @method_decorator(login_exempt)
    def dispatch(self, request, *args, **kwargs):
        if request.method.lower() not in self.http_method_names or request.method.lower() not in self.action_map:
            return HttpResponseNotAllowed(
                [method.upper() for method in self.action_map if method in self.http_method_names]
            )
        return super().dispatch(request, *args, **kwargs)

    def initial(self, request, *args, **kwargs):
        # SDK 在 DRF 权限检查之前调用 make_user，提前拒绝未授权应用。
        self.check_permissions(request)
        return super().initial(request, *args, **kwargs)


class PlatformChatViewSet(PlatformOpenapiViewSet, CrawChatCompletionViewSet):
    allow_header_access_token = True


class PlatformLLMViewSet(PlatformOpenapiViewSet, LLMViewSet):
    pass


class PlatformOperationViewSet(PlatformOpenapiViewSet, UserOperationViewSet):
    pass


class PlatformFileViewSet(PlatformOpenapiViewSet, ChatSessionViewSet):
    def check_permissions(self, request):
        super().check_permissions(request)
        if not SessionCodeValidator.is_safe_session_code(self.kwargs["pk"]):
            raise ValidationError("invalid session_code")
