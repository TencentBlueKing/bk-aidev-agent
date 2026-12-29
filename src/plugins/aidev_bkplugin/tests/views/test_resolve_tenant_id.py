# -*- coding: utf-8 -*-
"""``resolve_tenant_id``：单租户锁定应用租户；全租户只采信已验签身份或弹窗登录用户。"""

from types import SimpleNamespace

import pytest
from aidev_bkplugin.services.tenant import resolve_tenant_id


@pytest.fixture(autouse=True)
def _clear_app_tenant(monkeypatch):
    monkeypatch.delenv("BKPAAS_APP_TENANT_ID", raising=False)


def _apigw_request(*, user_tenant="", user_verified=True, app=None, header="", db_user_tenant="stale"):
    payload = {
        "user": {"verified": user_verified, "tenant_id": user_tenant},
        "app": app or {},
    }
    return SimpleNamespace(
        user=SimpleNamespace(tenant_id=db_user_tenant),
        app=SimpleNamespace(tenant_id="from-caller-app", tenant_mode="global", verified=True),
        jwt=SimpleNamespace(payload=payload),
        META={"HTTP_X_BK_TENANT_ID": header} if header else {},
    )


def test_single_tenant_app_locks_to_paas_tenant(monkeypatch):
    monkeypatch.setenv("BKPAAS_APP_TENANT_ID", "system")
    request = _apigw_request(user_tenant="test", header="test")
    assert resolve_tenant_id(request) == "system"


def test_apigw_ignores_stale_db_user_tenant():
    request = _apigw_request(user_tenant="system", db_user_tenant="test")
    assert resolve_tenant_id(request) == "system"


def test_apigw_unverified_user_does_not_win():
    request = _apigw_request(user_tenant="test", user_verified=False, header="system")
    assert resolve_tenant_id(request) == "system"


def test_apigw_header_used_when_user_tenant_missing():
    request = _apigw_request(user_tenant="", header="system")
    assert resolve_tenant_id(request) == "system"


def test_apigw_single_tenant_caller_used_when_no_user_or_header():
    request = _apigw_request(
        user_tenant="",
        app={"verified": True, "tenant_mode": "single", "tenant_id": "system"},
    )
    assert resolve_tenant_id(request) == "system"


def test_apigw_global_caller_tenant_is_not_used():
    request = _apigw_request(
        user_tenant="",
        app={"verified": True, "tenant_mode": "global", "tenant_id": "system"},
    )
    assert resolve_tenant_id(request) == ""


def test_popup_login_user_tenant_wins_over_raw_header():
    request = SimpleNamespace(
        user=SimpleNamespace(tenant_id="test"),
        META={"HTTP_X_BK_TENANT_ID": "system"},
    )
    assert resolve_tenant_id(request) == "test"


def test_missing_attrs_returns_empty():
    assert resolve_tenant_id(SimpleNamespace()) == ""
