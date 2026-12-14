# -*- coding: utf-8 -*-
"""受 APIGW 平台白名单鉴权保护的版本探测与缓存刷新视图。"""

from __future__ import annotations

import logging
import os

from aidev_bkplugin.packages.drf.authentication import custom_authentication_classes
from aidev_bkplugin.packages.drf.decorators import login_exempt
from django.conf import settings
from django.core.cache import cache
from django.utils.decorators import method_decorator
from rest_framework.decorators import action
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import ViewSetMixin

from bk_plugin.services.auth import CrawRequestAuthorizer

logger = logging.getLogger(__name__)


def _read_template_version() -> str:
    version_path = getattr(settings, "VERSION_PATH", "")
    if version_path and os.path.isfile(version_path):
        with open(version_path, encoding="utf-8") as fp:
            return fp.read().strip()
    return ""


class GrantedApigwAppPermission(BasePermission):
    """仅允许经 APIGW 验签通过且属于 BK_APIGW_GRANTED_APPS 白名单的应用调用。"""

    def has_permission(self, request, view) -> bool:
        if getattr(settings, "ENVIRONMENT", "") == "dev" and getattr(settings, "DEBUG", False):
            return True
        if not CrawRequestAuthorizer.is_verified_apigw_app(request):
            logger.warning("Rejected abilities request: caller app is not verified by APIGW")
            return False
        if not CrawRequestAuthorizer.is_granted_apigw_app(request):
            app_code = (getattr(request.app, "bk_app_code", "") or "").strip()
            logger.warning("Rejected abilities request from non-granted app: %s", app_code)
            return False
        return True


@method_decorator(login_exempt, name="dispatch")
class OpenapiCrawAbilitiesViewSet(ViewSetMixin, APIView):
    """应用态版本探测与缓存刷新入口，仅对平台授权应用开放，供发布短路与配置刷新使用。"""

    authentication_classes = custom_authentication_classes
    permission_classes = [GrantedApigwAppPermission]

    def list(self, request, *args, **kwargs):
        version = _read_template_version()
        return Response(data={"version": version} if version else {})

    @action(detail=False, methods=["POST", "GET"], url_path="flush", url_name="flush")
    def flush(self, request, *args, **kwargs):
        cache.clear()
        return Response(data={"message": "缓存已清除"})
