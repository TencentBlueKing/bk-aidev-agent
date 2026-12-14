# -*- coding: utf-8 -*-
"""薄壳视图请求鉴权与用户访问凭据解析服务（区分 Web 登录态、APIGW 平台白名单应用态与用户态 JWT）。"""

from __future__ import annotations

import json
import logging
from typing import Any

from django.conf import settings

logger = logging.getLogger(__name__)


class CrawRequestAuthorizer:
    """集中校验薄壳请求来源（JWT 用户态 / 平台授权 APIGW 应用态）并安全解析用户 access_token。"""

    @staticmethod
    def normalize_granted_apps(raw: Any) -> set[str]:
        if not raw:
            return set()
        items = raw.split(",") if isinstance(raw, str) else raw
        return {str(item).strip() for item in items if item is not None and str(item).strip()}

    @staticmethod
    def is_verified_jwt_user(request: Any, username: str) -> bool:
        if not username:
            return False
        jwt_obj = getattr(request, "jwt", None)
        payload = getattr(jwt_obj, "payload", None) if jwt_obj is not None else None
        user_info = payload.get("user") if isinstance(payload, dict) else None
        return (
            isinstance(user_info, dict)
            and user_info.get("verified") is True
            and str(user_info.get("username") or "").strip() == username
        )

    @staticmethod
    def is_verified_apigw_app(request: Any) -> bool:
        app = getattr(request, "app", None)
        return bool(getattr(app, "verified", False) and getattr(app, "bk_app_code", ""))

    @classmethod
    def is_granted_apigw_app(cls, request: Any, granted_apps: Any = None) -> bool:
        if not cls.is_verified_apigw_app(request):
            return False
        app_code = (getattr(request.app, "bk_app_code", "") or "").strip()
        raw = getattr(settings, "BK_APIGW_GRANTED_APPS", None) if granted_apps is None else granted_apps
        return app_code in cls.normalize_granted_apps(raw)

    @classmethod
    def resolve_user_access_token(
        cls,
        request: Any,
        username: str,
        *,
        oauth_client: Any,
        allow_header_token: bool = False,
        allow_verified_app_impersonation: bool = False,
    ) -> str:
        verified_jwt_user = cls.is_verified_jwt_user(request, username)
        if allow_header_token and verified_jwt_user:
            raw_auth = (
                (request.headers.get("X-Bkapi-Authorization") or "").strip() if hasattr(request, "headers") else ""
            )
            if raw_auth:
                try:
                    parsed = json.loads(raw_auth)
                    if (
                        isinstance(parsed, dict)
                        and isinstance(parsed.get("access_token"), str)
                        and parsed["access_token"].strip()
                    ):
                        return parsed["access_token"].strip()
                except ValueError:
                    pass
        try:
            token_obj = oauth_client.get_access_token(request)
            if token_obj and getattr(token_obj, "access_token", ""):
                return token_obj.access_token
        except Exception:
            logger.debug("oauth_client.get_access_token failed, falling back to username lookup", exc_info=True)
        # 仅允许以下来源按用户名换票，防止未授权 APIGW 应用伪造 X-BKAIDEV-USER 越权换取任意用户凭据：
        # 1. Web 登录态（allow_header_token=False，username 来自已登录会话）
        # 2. APIGW 用户态 JWT 验签通过且用户一致
        # 3. 属于 BK_APIGW_GRANTED_APPS 白名单的平台应用
        # 4. 已经过 AgentCallPermission 等显式调用链鉴权的 private 入口（allow_verified_app_impersonation=True）
        can_exchange_by_username = (
            not allow_header_token
            or verified_jwt_user
            or cls.is_granted_apigw_app(request)
            or (allow_verified_app_impersonation and cls.is_verified_apigw_app(request))
        )
        if username and can_exchange_by_username:
            try:
                token_obj = oauth_client.get_access_token_by_user(username)
                if token_obj and getattr(token_obj, "access_token", ""):
                    return token_obj.access_token
            except Exception:
                logger.warning("oauth_client.get_access_token_by_user failed for user=%s", username, exc_info=True)
        return ""


def is_verified_jwt_user(request: Any, username: str) -> bool:
    return CrawRequestAuthorizer.is_verified_jwt_user(request, username)


def is_verified_apigw_app(request: Any) -> bool:
    return CrawRequestAuthorizer.is_verified_apigw_app(request)


def is_granted_apigw_app(request: Any, granted_apps: Any = None) -> bool:
    return CrawRequestAuthorizer.is_granted_apigw_app(request, granted_apps=granted_apps)


def resolve_user_access_token(
    request: Any,
    username: str,
    *,
    oauth_client: Any,
    allow_header_token: bool = False,
    allow_verified_app_impersonation: bool = False,
) -> str:
    return CrawRequestAuthorizer.resolve_user_access_token(
        request,
        username,
        oauth_client=oauth_client,
        allow_header_token=allow_header_token,
        allow_verified_app_impersonation=allow_verified_app_impersonation,
    )
