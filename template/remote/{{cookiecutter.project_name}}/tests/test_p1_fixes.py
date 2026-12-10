# -*- coding: utf-8 -*-
"""薄壳插件 P1-12 ~ P1-14 回归测试（CrawRequestAuthorizer / HeartbeatStreamBridge / SessionCodeValidator）。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.conf import settings

if not settings.configured:
    settings.configure(
        APP_CODE="demo-craw-agent",
        SECRET_KEY="demo-secret",
        AIDEV_GATEWAY_NAME="bkaidev",
        BK_APIGW_STAGE="stag",
        BK_APIGW_MANAGER_URL_TMPL="https://{api_name}.apigw.example.com",
        CHANNEL_GATEWAY_SERVING_TIMEOUT=180,
        USE_I18N=False,
        REST_FRAMEWORK={"UNAUTHENTICATED_USER": None},
    )

from bk_plugin.apis.abilities import GrantedApigwAppPermission, OpenapiCrawAbilitiesViewSet
from bk_plugin.services.auth import CrawRequestAuthorizer
from bk_plugin.services.channel_gateway import HeartbeatStreamBridge, _ServingEventStream
from bk_plugin.services.session_validator import SessionCodeValidator


def test_craw_request_authorizer_blocks_non_granted_app_impersonation(monkeypatch):
    """P1-12: 非白名单 APIGW 应用无用户态 JWT 时禁止越权换取他人 OAuth 凭据。"""
    monkeypatch.setattr(settings, "BK_APIGW_GRANTED_APPS", ["bkaidev"], raising=False)
    fake_oauth = SimpleNamespace(
        get_access_token=lambda _req: None,
        get_access_token_by_user=Mock(return_value=SimpleNamespace(access_token="victim-token")),
    )
    rogue_req = SimpleNamespace(
        headers={},
        app=SimpleNamespace(verified=True, bk_app_code="rogue-app"),
        jwt=SimpleNamespace(payload={"user": {"verified": False, "username": ""}}),
    )
    assert (
        CrawRequestAuthorizer.resolve_user_access_token(
            rogue_req, "victim", oauth_client=fake_oauth, allow_header_token=True
        )
        == ""
    )
    fake_oauth.get_access_token_by_user.assert_not_called()

    # Private 入口在经过 AgentCallPermission 后可显式启用 allow_verified_app_impersonation
    assert (
        CrawRequestAuthorizer.resolve_user_access_token(
            rogue_req,
            "victim",
            oauth_client=fake_oauth,
            allow_header_token=True,
            allow_verified_app_impersonation=True,
        )
        == "victim-token"
    )


def test_abilities_permission_does_not_bypass_dev_when_debug_false(monkeypatch):
    """P1-12: ENVIRONMENT=dev 但 DEBUG=False（如 Helm dev）仍须校验白名单应用。"""
    monkeypatch.setattr(settings, "ENVIRONMENT", "dev", raising=False)
    monkeypatch.setattr(settings, "DEBUG", False, raising=False)
    monkeypatch.setattr(settings, "BK_APIGW_GRANTED_APPS", ["bkaidev"], raising=False)
    perm = GrantedApigwAppPermission()
    assert perm.has_permission(SimpleNamespace(), None) is False
    assert perm.has_permission(SimpleNamespace(app=SimpleNamespace(verified=True, bk_app_code="bkaidev")), None) is True
    assert "post" in OpenapiCrawAbilitiesViewSet.flush.mapping


def test_chat_view_source_guarantees_non_streaming_finally_and_strict_openapi_auth():
    """P1-12/P1-13: 确认薄壳视图非流式路径由 finally 收口 writer，且 OpenAPI 入口禁用非白名单应用冒充。"""
    root = Path(__file__).resolve().parent.parent
    chat_src = (root / "bk_plugin" / "apis" / "chat.py").read_text(encoding="utf-8")
    assistant_src = (root / "bk_plugin" / "versions" / "assistant.py").read_text(encoding="utf-8")

    assert "allow_verified_app_impersonation = False" in chat_src
    assert "finally:\n            _finish_writer(writer)" in chat_src
    assert "SessionCodeValidator.is_safe_session_code" in chat_src
    assert "SessionCodeValidator.validate_session_code" in assistant_src


def test_serving_event_stream_abort_prefers_socket_shutdown():
    """P1-13: abort() 优先仅 shutdown 底层 socket，避免跨线程并发调用 requests.Response.close()。"""
    sock = Mock()
    resp = Mock()
    resp.raw = SimpleNamespace(_connection=SimpleNamespace(sock=sock))
    stream = _ServingEventStream(resp, iter([]))
    stream.abort()
    sock.shutdown.assert_called_once()
    resp.close.assert_not_called()

    bridge = HeartbeatStreamBridge(max_workers=2, heartbeat_interval=0.05)
    out = list(bridge.stream(iter([{"type": "RUN_STARTED"}])))
    assert out[0]["type"] == "RAW"
    assert out[1] == {"type": "RUN_STARTED"}


def test_session_code_validator_matches_adapter_canonical_rules():
    """P1-14: 薄壳与 adapter 统一 session_code 校验规则（1~64 字符、禁路径穿越与非法前导字符）。"""
    assert SessionCodeValidator.is_safe_session_code("session_01.a:b-c") is True
    assert SessionCodeValidator.is_safe_session_code("a" * 64) is True
    assert SessionCodeValidator.is_safe_session_code("a" * 65) is False
    assert SessionCodeValidator.is_safe_session_code("../escape") is False
    assert SessionCodeValidator.is_safe_session_code("a..b") is False
    assert SessionCodeValidator.is_safe_session_code("_leading") is False
    with pytest.raises(ValueError, match="session_code"):
        SessionCodeValidator.validate_session_code("bad/path")
