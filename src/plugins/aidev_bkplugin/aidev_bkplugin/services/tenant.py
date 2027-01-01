# -*- coding: utf-8 -*-
"""解析当前请求应透传的租户 ID。

单租户应用锁定 ``BKPAAS_APP_TENANT_ID``。全租户应用只采信已验签网关身份，
或弹窗登录用户上的租户；不采信本地用户表里可能过期的租户，也不采信弹窗请求上的裸租户头。
"""

from __future__ import annotations

import os


def resolve_tenant_id(request) -> str:
    """返回出站 ``X-Bk-Tenant-Id`` 应使用的租户；解析不到返回空串。"""
    try:
        app_tenant = (os.getenv("BKPAAS_APP_TENANT_ID") or "").strip()
        if app_tenant:
            return app_tenant

        payload = _jwt_payload(request)
        if payload is not None:
            return _resolve_apigw_tenant(request, payload)

        user = getattr(request, "user", None)
        return getattr(user, "tenant_id", "") or ""
    except Exception:  # pragma: no cover - 防御：解析失败按不带头处理
        return ""


def _jwt_payload(request) -> dict | None:
    jwt_obj = getattr(request, "jwt", None)
    payload = getattr(jwt_obj, "payload", None) if jwt_obj is not None else None
    return payload if isinstance(payload, dict) else None


def _resolve_apigw_tenant(request, payload: dict) -> str:
    user = payload.get("user") or {}
    if isinstance(user, dict) and user.get("verified") is True:
        tenant_id = user.get("tenant_id") or ""
        if tenant_id:
            return tenant_id

    header = ""
    meta = getattr(request, "META", None)
    if isinstance(meta, dict):
        header = (meta.get("HTTP_X_BK_TENANT_ID") or "").strip()
    if header:
        return header

    app = payload.get("app") or {}
    if isinstance(app, dict) and app.get("verified") is True and app.get("tenant_mode") != "global":
        return app.get("tenant_id") or ""
    return ""
