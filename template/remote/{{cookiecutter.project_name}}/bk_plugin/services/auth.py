# -*- coding: utf-8 -*-
"""薄壳视图用户访问凭据解析辅助（区分 Web 登录态、APIGW 应用态与 APIGW 用户态 JWT）。"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)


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


def is_verified_apigw_app(request: Any) -> bool:
    app = getattr(request, "app", None)
    return bool(getattr(app, "verified", False) and getattr(app, "bk_app_code", ""))


def resolve_user_access_token(
    request: Any,
    username: str,
    *,
    oauth_client: Any,
    allow_header_token: bool = False,
) -> str:
    verified_jwt_user = is_verified_jwt_user(request, username)
    if allow_header_token and verified_jwt_user:
        raw_auth = (request.headers.get("X-Bkapi-Authorization") or "").strip() if hasattr(request, "headers") else ""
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
    # Web 登录态（allow_header_token=False）或经 APIGW 验签通过的应用态/用户态允许按用户名换票
    if username and (not allow_header_token or verified_jwt_user or is_verified_apigw_app(request)):
        try:
            token_obj = oauth_client.get_access_token_by_user(username)
            if token_obj and getattr(token_obj, "access_token", ""):
                return token_obj.access_token
        except Exception:
            logger.warning("oauth_client.get_access_token_by_user failed for user=%s", username, exc_info=True)
    return ""
