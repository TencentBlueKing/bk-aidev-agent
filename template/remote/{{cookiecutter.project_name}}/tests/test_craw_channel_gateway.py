# -*- coding: utf-8 -*-
import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from aidev_agent.services.event_handlers.agui_writer import AGUISessionWriter
from django.conf import settings
from django.urls import URLResolver
from urllib3.response import HTTPResponse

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
from bk_plugin.services import auth as auth_service
from bk_plugin.services.agui_persistence import encode_agui_sse as _encode_agui_sse
from bk_plugin.services.channel_gateway import (
    ChannelGatewayError,
    ChannelGatewayServingClient,
    collect_caller_otel_targets,
)
from rest_framework.routers import DefaultRouter
from rest_framework.test import APIRequestFactory


class _FakeResponse:
    def __init__(self, status_code: int, lines: list[str], json_body=None):
        self.status_code = status_code
        self._lines = lines
        self._json = json_body
        self.text = "\n".join(lines)
        self.closed = False

        self.raw = HTTPResponse(body=BytesIO(self.text.encode()), preload_content=False)

    def json(self):
        if self._json is None:
            raise ValueError("not json")
        return self._json

    def close(self):
        self.closed = True


@pytest.mark.parametrize("wrapped", [True, False])
def test_serving_client_streams_ndjson_and_skips_keepalive_lines(monkeypatch, wrapped):
    captured = {}

    def frame(event):
        return json.dumps({"threadId": "s1", "runId": "r1", "event": event} if wrapped else event)

    def fake_post(url, json=None, headers=None, stream=False, allow_redirects=True, timeout=None):
        captured["url"] = url
        captured["json"] = json
        captured["headers"] = headers
        captured["stream"] = stream
        captured["allow_redirects"] = allow_redirects
        return _FakeResponse(
            200,
            [
                "",
                "   ",
                frame({"type": "RUN_STARTED", "runId": "r1"}),
                frame({"type": "TEXT_MESSAGE_CONTENT", "delta": "hello "}),
                frame({"type": "TEXT_MESSAGE_CONTENT", "delta": "world"}),
                frame({"type": "RUN_FINISHED", "runId": "r1"}),
            ],
        )

    monkeypatch.setattr("bk_plugin.services.channel_gateway.requests.post", fake_post)
    client = ChannelGatewayServingClient()
    result = client.invoke_serving(
        session_code="s1",
        run_id="r1",
        text="ping",
        access_token="user-tok",
        agent_code="demo-craw-agent",
        version="0.0.1",
        tenant_id="system",
        username="alice",
        language="en-GB",
    )

    assert captured["headers"]["Accept-Language"] == "en-GB"
    assert captured["url"] == "https://bkapi.example.com/api/bkaidev/stag/api/aidev/channel-gateway/runtime/serving/"
    assert captured["headers"]["Accept-Encoding"] == "identity"
    assert captured["stream"] is True
    assert captured["allow_redirects"] is False
    assert captured["json"] == {
        "session_code": "s1",
        "run_id": "r1",
        "text": "ping",
        "agent_code": "demo-craw-agent",
        "version": "0.0.1",
    }
    auth = json.loads(captured["headers"]["X-Bkapi-Authorization"])
    assert auth == {
        "bk_app_code": "demo-craw-agent",
        "bk_app_secret": "demo-secret",
        "access_token": "user-tok",
    }
    assert captured["headers"]["X-Bk-Tenant-Id"] == "system"
    assert captured["headers"]["X-BKAIDEV-USER"] == "alice"
    assert result["output"] == "hello world"
    assert [e["type"] for e in result["events"]] == [
        "RUN_STARTED",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_CONTENT",
        "RUN_FINISHED",
    ]


def test_serving_client_raises_on_http_error_or_run_error(monkeypatch):
    monkeypatch.setattr(
        "bk_plugin.services.channel_gateway.requests.post",
        Mock(return_value=_FakeResponse(403, [], {"error": "forbidden"})),
    )
    client = ChannelGatewayServingClient()
    with pytest.raises(ChannelGatewayError, match="forbidden") as exc_info:
        client.invoke_serving(session_code="s1", run_id="r1", text="hi", access_token="tok")
    assert exc_info.value.status_code == 403

    monkeypatch.setattr(
        "bk_plugin.services.channel_gateway.requests.post",
        Mock(
            return_value=_FakeResponse(
                200, ['{"threadId":"s1", "runId": "r1","event":{"type": "RUN_ERROR","message":"sandbox failed"}}']
            )
        ),
    )
    with pytest.raises(ChannelGatewayError, match="sandbox failed"):
        client.invoke_serving(session_code="s1", run_id="r1", text="hi", access_token="tok")


def test_template_excludes_wxbot_celery_and_local_runtime():
    root = Path(__file__).resolve().parent.parent
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    app_desc = (root / "app_desc.yml").read_text(encoding="utf-8")
    settings_src = (root / "bk_plugin" / "settings.py").read_text(encoding="utf-8")
    urls_src = (root / "bk_plugin" / "patch" / "urls.py").read_text(encoding="utf-8")

    for forbidden in ("aidev-wxbot", "wxbot", "wxaibot", "celery", "langchain", "tiktoken"):
        assert forbidden not in pyproject.lower()
        assert forbidden not in app_desc.lower()
        assert forbidden not in settings_src.lower()
        assert forbidden not in urls_src.lower()


def _make_fake_platform_client():
    created: list[dict] = []
    updated: list[tuple[int, dict]] = []
    session_updates: list[dict] = []
    next_id = [100]

    def create_chat_session_content(*, json, headers=None):
        next_id[0] += 1
        created.append({"payload": json, "headers": headers or {}})
        return {"data": {"id": next_id[0], "property": json.get("property", {})}}

    def update_chat_session_content(*, path_params, json, headers=None, **kwargs):
        updated.append((path_params["id"], json))
        return {"data": {"id": path_params["id"]}}

    def retrieve_chat_session(*, path_params, headers=None):
        return {"data": {"session_property": {}}}

    def update_chat_session(*, path_params, json, headers=None):
        session_updates.append({"path_params": path_params, "json": json, "headers": headers or {}})
        return {"data": json}

    api = SimpleNamespace(
        create_chat_session_content=create_chat_session_content,
        update_chat_session_content=update_chat_session_content,
        retrieve_chat_session=retrieve_chat_session,
        update_chat_session=update_chat_session,
    )
    return SimpleNamespace(api=api), created, updated, session_updates


def test_encode_agui_sse_persists_tool_calls_results_and_final_text():
    client, created, updated, session_updates = _make_fake_platform_client()
    writer = AGUISessionWriter(session_code="sess-tool-1", client=client, username="alice", turn_id="turn-1")

    events = [
        {"type": "RAW", "event": {"type": "heartbeat"}},
        {"type": "RUN_STARTED", "threadId": "sess-tool-1", "runId": "turn-1"},
        {"type": "TEXT_MESSAGE_START", "messageId": "msg-pre", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "messageId": "msg-pre", "delta": "先检查目录"},
        {"type": "TEXT_MESSAGE_END", "messageId": "msg-pre"},
        {"type": "TOOL_CALL_START", "toolCallId": "tc-1", "toolCallName": "exec", "parentMessageId": "msg-tool"},
        {"type": "TOOL_CALL_ARGS", "toolCallId": "tc-1", "delta": '{"cmd":'},
        {"type": "TOOL_CALL_ARGS", "toolCallId": "tc-1", "delta": '"pwd"}'},
        {"type": "TOOL_CALL_END", "toolCallId": "tc-1"},
        {"type": "TOOL_CALL_RESULT", "toolCallId": "tc-1", "content": "/app/workspace", "role": "tool"},
        {"type": "TEXT_MESSAGE_START", "messageId": "msg-final", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "messageId": "msg-final", "delta": "当前路径是 /app/workspace"},
        {"type": "TEXT_MESSAGE_END", "messageId": "msg-final"},
        {"type": "RUN_FINISHED", "threadId": "sess-tool-1", "runId": "turn-1"},
    ]

    sse_frames = list(_encode_agui_sse(iter(events), run_id="turn-1", session_code="sess-tool-1", writer=writer))
    assert len(sse_frames) == len(events)
    assert updated == []

    roles_and_contents = [(item["payload"]["role"], item["payload"]["content"]) for item in created]
    assert roles_and_contents == [
        ("assistant", "先检查目录"),
        ("assistant", "正在调用工具..."),
        ("tool", "/app/workspace"),
        ("assistant", "当前路径是 /app/workspace"),
    ]
    tool_calls = created[1]["payload"]["property"]["builtin_property"]["tool_calls"]
    assert tool_calls == [
        {"id": "tc-1", "type": "function", "function": {"name": "exec", "arguments": '{"cmd":"pwd"}'}}
    ]
    assert created[2]["payload"]["property"]["builtin_property"]["tool_call_id"] == "tc-1"
    assert created[2]["payload"]["status"] == "complete"
    assert session_updates[-1]["json"] == {"status": "finished"}


def test_encode_agui_sse_persists_run_error_and_marks_session_failed():
    client, created, _, session_updates = _make_fake_platform_client()
    writer = AGUISessionWriter(session_code="sess-err-1", client=client, username="alice", turn_id="turn-err")

    events = [
        {"type": "RAW", "event": {"type": "heartbeat"}},
        {"type": "RUN_ERROR", "message": "沙箱未能就绪，请查看沙箱管理中的实例状态"},
    ]
    sse_frames = list(_encode_agui_sse(iter(events), run_id="turn-err", session_code="sess-err-1", writer=writer))
    assert any("沙箱未能就绪" in frame.decode("utf-8") for frame in sse_frames)

    assert len(created) == 1
    assert created[0]["payload"]["role"] == "assistant"
    assert created[0]["payload"]["status"] == "error"
    assert created[0]["payload"]["content"] == "沙箱未能就绪，请查看沙箱管理中的实例状态"
    assert session_updates[-1]["json"] == {"status": "failed"}


def test_encode_agui_sse_persists_error_on_premature_eof_and_gateway_exception():
    client_eof, created_eof, _, updates_eof = _make_fake_platform_client()
    writer_eof = AGUISessionWriter(session_code="sess-eof", client=client_eof, username="alice", turn_id="turn-eof")
    eof_frames = list(
        _encode_agui_sse(
            iter([{"type": "RUN_STARTED", "threadId": "sess-eof", "runId": "turn-eof"}]),
            run_id="turn-eof",
            session_code="sess-eof",
            writer=writer_eof,
        )
    )
    assert '"RUN_ERROR"' in eof_frames[-1].decode("utf-8")
    assert created_eof[-1]["payload"]["status"] == "error"
    assert updates_eof[-1]["json"] == {"status": "failed"}

    client_exc, created_exc, _, updates_exc = _make_fake_platform_client()
    writer_exc = AGUISessionWriter(session_code="sess-exc", client=client_exc, username="alice", turn_id="turn-exc")

    def _failing_stream():
        yield {"type": "RUN_STARTED", "threadId": "sess-exc", "runId": "turn-exc"}
        raise ChannelGatewayError("gateway timeout", status_code=504)

    exc_frames = list(
        _encode_agui_sse(_failing_stream(), run_id="turn-exc", session_code="sess-exc", writer=writer_exc)
    )
    assert "gateway timeout" in exc_frames[-1].decode("utf-8")
    assert created_exc[-1]["payload"]["status"] == "error"
    assert created_exc[-1]["payload"]["content"] == "gateway timeout"
    assert updates_exc[-1]["json"] == {"status": "failed"}


def test_serving_client_validates_url_and_sanitizes_5xx(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "prod", raising=False)
    http_client = ChannelGatewayServingClient(url_tmpl="http://{api_name}.apigw.example.com")
    assert (
        http_client.serving_url()
        == "http://bkapi.example.com/api/bkaidev/stag/api/aidev/channel-gateway/runtime/serving/"
    )
    direct_client = ChannelGatewayServingClient(url_tmpl="https://bkapi.example.com/api/{api_name}")
    assert (
        direct_client.serving_url()
        == "https://bkapi.example.com/api/bkaidev/stag/api/aidev/channel-gateway/runtime/serving/"
    )

    ftp_client = ChannelGatewayServingClient(url_tmpl="ftp://{api_name}.apigw.example.com")
    with pytest.raises(ChannelGatewayError, match="不安全或无效"):
        ftp_client.serving_url()

    userinfo_client = ChannelGatewayServingClient(url_tmpl="https://user:pass@{api_name}.apigw.example.com")
    with pytest.raises(ChannelGatewayError, match="不安全或无效"):
        userinfo_client.serving_url()

    monkeypatch.setattr(
        "bk_plugin.services.channel_gateway.requests.post",
        Mock(return_value=_FakeResponse(502, [], {"error": "internal secret stacktrace"})),
    )
    client = ChannelGatewayServingClient()
    with pytest.raises(ChannelGatewayError) as exc_info:
        client.invoke_serving(session_code="s1", run_id="r1", text="hi", access_token="tok")
    assert exc_info.value.status_code == 502
    assert "internal secret stacktrace" not in str(exc_info.value)


def test_template_security_surface_routes_and_config():
    root = Path(__file__).resolve().parent.parent
    openapi_urls = (root / "bk_plugin" / "openapi" / "urls.py").read_text(encoding="utf-8")
    private_urls = (root / "bk_plugin" / "private" / "urls.py").read_text(encoding="utf-8")
    patch_urls = (root / "bk_plugin" / "patch" / "urls.py").read_text(encoding="utf-8")
    app_desc = (root / "app_desc.yml").read_text(encoding="utf-8")

    assert 'include("aidev_bkplugin.openapi.urls")' not in openapi_urls
    assert "OpenapiAgentAbilitiesViewSet" not in openapi_urls
    assert "OpenapiCrawAbilitiesViewSet" in openapi_urls
    assert '_router.register("abilities", OpenapiCrawAbilitiesViewSet, "abilities")' in openapi_urls
    assert 'include("aidev_bkplugin.private.urls")' not in private_urls
    assert "PrivatePingViewSet" not in private_urls
    assert "PrivateCrawPingViewSet" in private_urls
    assert 'BK_APIGW_CORS_ALLOW_ORIGINS\n            value: "**"' not in app_desc
    meta_src = (root / "bk_plugin" / "meta.py").read_text(encoding="utf-8")
    assert '"""' not in meta_src.split("description =", 1)[1]
    dev_block = patch_urls.split('if settings.ENVIRONMENT == "dev":', 1)[1]
    assert "schema-json" in dev_block and "schema-redoc" in dev_block


def test_app_mode_token_resolution_distinguishes_verified_app_and_unverified_caller(monkeypatch):
    monkeypatch.setattr(settings, "BK_APIGW_GRANTED_APPS", ["bkaidev"], raising=False)
    fake_oauth = SimpleNamespace(
        get_access_token=lambda _req: None,
        get_access_token_by_user=lambda user: SimpleNamespace(access_token=f"tok-for-{user}"),
    )

    # 1. 未验签调用方不能借用头凭据也不能换取用户 token
    unverified_req = SimpleNamespace(
        headers={"X-Bkapi-Authorization": json.dumps({"access_token": "spoofed-tok"})},
        app=SimpleNamespace(verified=False, bk_app_code=""),
        jwt=None,
    )
    assert (
        auth_service.resolve_user_access_token(
            unverified_req, "alice", oauth_client=fake_oauth, allow_header_token=True
        )
        == ""
    )

    # 2a. APIGW 验签通过但不在平台白名单内的应用（无用户态 JWT）：禁止冒充任意用户换票
    non_granted_app_req = SimpleNamespace(
        headers={"X-Bkapi-Authorization": json.dumps({"access_token": "spoofed-tok"})},
        app=SimpleNamespace(verified=True, bk_app_code="caller-app"),
        jwt=SimpleNamespace(payload={"user": {"verified": False, "username": ""}}),
    )
    assert (
        auth_service.resolve_user_access_token(
            non_granted_app_req, "alice", oauth_client=fake_oauth, allow_header_token=True
        )
        == ""
    )

    # 2b. 白名单平台应用验签通过（无用户态 JWT）：不信任伪造 header token，但允许按用户名换票
    granted_app_req = SimpleNamespace(
        headers={"X-Bkapi-Authorization": json.dumps({"access_token": "spoofed-tok"})},
        app=SimpleNamespace(verified=True, bk_app_code="bkaidev"),
        jwt=SimpleNamespace(payload={"user": {"verified": False, "username": ""}}),
    )
    assert (
        auth_service.resolve_user_access_token(
            granted_app_req, "alice", oauth_client=fake_oauth, allow_header_token=True
        )
        == "tok-for-alice"
    )

    # 3. APIGW 用户态 JWT 验签通过且用户匹配：允许透传请求头中的用户 access_token
    user_jwt_req = SimpleNamespace(
        headers={"X-Bkapi-Authorization": json.dumps({"access_token": "jwt-user-tok"})},
        app=SimpleNamespace(verified=True, bk_app_code="caller-app"),
        jwt=SimpleNamespace(payload={"user": {"verified": True, "username": "alice"}}),
    )
    assert (
        auth_service.resolve_user_access_token(user_jwt_req, "alice", oauth_client=fake_oauth, allow_header_token=True)
        == "jwt-user-tok"
    )


def test_granted_apigw_app_permission_enforces_verified_whitelist(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "prod", raising=False)
    monkeypatch.setattr(settings, "BK_APIGW_GRANTED_APPS", ["bkaidev", "demo-craw-agent"], raising=False)
    perm = GrantedApigwAppPermission()

    # 1. 无 app 或未验签均拒绝
    assert perm.has_permission(SimpleNamespace(), None) is False
    unverified_app = SimpleNamespace(app=SimpleNamespace(verified=False, bk_app_code="bkaidev"))
    assert perm.has_permission(unverified_app, None) is False

    # 2. 验签通过但不在平台白名单内的应用拒绝
    assert (
        perm.has_permission(SimpleNamespace(app=SimpleNamespace(verified=True, bk_app_code="other-app")), None) is False
    )

    # 3. 验签通过且位于白名单内的平台应用放行
    assert perm.has_permission(SimpleNamespace(app=SimpleNamespace(verified=True, bk_app_code="bkaidev")), None) is True

    # 4. 逗号分隔字符串配置也正常识别，空白名单默认拒绝
    monkeypatch.setattr(settings, "BK_APIGW_GRANTED_APPS", "bkaidev-dev, demo-craw-agent", raising=False)
    assert (
        perm.has_permission(SimpleNamespace(app=SimpleNamespace(verified=True, bk_app_code="bkaidev-dev")), None)
        is True
    )
    monkeypatch.setattr(settings, "BK_APIGW_GRANTED_APPS", [], raising=False)
    granted_app = SimpleNamespace(app=SimpleNamespace(verified=True, bk_app_code="bkaidev"))
    assert perm.has_permission(granted_app, None) is False


def test_openapi_craw_abilities_viewset_returns_version_and_flushes_cache(monkeypatch, tmp_path):
    assert OpenapiCrawAbilitiesViewSet.permission_classes == [GrantedApigwAppPermission]

    version_file = tmp_path / "VERSION"
    version_file.write_text("3.2.0rc250\n", encoding="utf-8")
    monkeypatch.setattr(settings, "VERSION_PATH", str(version_file), raising=False)

    view = OpenapiCrawAbilitiesViewSet()
    resp = view.list(SimpleNamespace())
    assert resp.data == {"version": "3.2.0rc250"}

    monkeypatch.setattr(settings, "VERSION_PATH", str(tmp_path / "MISSING"), raising=False)
    empty_resp = view.list(SimpleNamespace())
    assert empty_resp.data == {}

    clear_mock = Mock()
    monkeypatch.setattr("bk_plugin.apis.abilities.cache.clear", clear_mock)
    flush_resp = view.flush(SimpleNamespace())
    clear_mock.assert_called_once_with()
    assert flush_resp.data == {"message": "缓存已清除"}


def test_openapi_craw_abilities_viewset_drf_dispatch_and_router(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "ENVIRONMENT", "prod", raising=False)
    monkeypatch.setattr(settings, "BK_APIGW_GRANTED_APPS", ["bkaidev"], raising=False)
    version_file = tmp_path / "VERSION"
    version_file.write_text("3.2.0rc250\n", encoding="utf-8")
    monkeypatch.setattr(settings, "VERSION_PATH", str(version_file), raising=False)

    router = DefaultRouter()
    router.register("abilities", OpenapiCrawAbilitiesViewSet, "abilities")
    route_names = {pattern.name for pattern in router.urls if not isinstance(pattern, URLResolver)}
    assert "abilities-list" in route_names
    assert "abilities-flush" in route_names

    factory = APIRequestFactory()
    list_view = OpenapiCrawAbilitiesViewSet.as_view({"get": "list"})
    flush_view = OpenapiCrawAbilitiesViewSet.as_view({"get": "flush"})

    # 未验签请求被 DRF 权限拦截返回 403
    unverified_req = factory.get("/agent/abilities/")
    assert list_view(unverified_req).status_code == 403
    unverified_flush_req = factory.get("/agent/abilities/flush/")
    assert flush_view(unverified_flush_req).status_code == 403

    # 非白名单应用被拦截返回 403
    other_app_req = factory.get("/agent/abilities/")
    other_app_req.app = SimpleNamespace(verified=True, bk_app_code="other-app")
    assert list_view(other_app_req).status_code == 403

    # 白名单平台应用验签通过返回 200 及版本号 / 清缓存结果
    granted_req = factory.get("/agent/abilities/")
    granted_req.app = SimpleNamespace(verified=True, bk_app_code="bkaidev")
    ok_resp = list_view(granted_req)
    assert ok_resp.status_code == 200
    assert ok_resp.data == {"version": "3.2.0rc250"}

    clear_mock = Mock()
    monkeypatch.setattr("bk_plugin.apis.abilities.cache.clear", clear_mock)
    granted_flush_req = factory.get("/agent/abilities/flush/")
    granted_flush_req.app = SimpleNamespace(verified=True, bk_app_code="bkaidev")
    ok_flush_resp = flush_view(granted_flush_req)
    assert ok_flush_resp.status_code == 200
    assert ok_flush_resp.data == {"message": "缓存已清除"}
    clear_mock.assert_called_once_with()


def test_serving_client_handles_real_requests_response_without_charset(monkeypatch):
    payload = "\n".join(
        [
            "",
            json.dumps({"threadId": "s1", "runId": "r1", "event": {"type": "RUN_STARTED", "runId": "r1"}}),
            json.dumps(
                {"threadId": "s1", "runId": "r1", "event": {"type": "TEXT_MESSAGE_CONTENT", "delta": "中文回复"}},
                ensure_ascii=False,
            ),
            json.dumps({"threadId": "s1", "runId": "r1", "event": {"type": "RUN_FINISHED", "runId": "r1"}}),
        ]
    ).encode("utf-8")

    real_response = requests.Response()
    real_response.status_code = 200
    real_response.headers["Content-Type"] = "application/x-ndjson"
    real_response.encoding = requests.utils.get_encoding_from_headers(real_response.headers)
    real_response._content = payload
    real_response._content_consumed = True
    assert real_response.encoding is None

    monkeypatch.setattr("bk_plugin.services.channel_gateway.requests.post", Mock(return_value=real_response))
    client = ChannelGatewayServingClient()
    result = client.invoke_serving(
        session_code="s1",
        run_id="r1",
        text="ping",
        access_token="user-tok",
        agent_code="demo-craw-agent",
        tenant_id="system",
        username="alice",
    )

    assert result["output"] == "中文回复"
    assert [e["type"] for e in result["events"]] == ["RUN_STARTED", "TEXT_MESSAGE_CONTENT", "RUN_FINISHED"]


def test_encode_agui_sse_persists_run_error_on_unexpected_exception():
    client, created, _, updates = _make_fake_platform_client()
    writer = AGUISessionWriter(session_code="sess-boom", client=client, username="alice", turn_id="turn-boom")

    def _crashing_stream():
        yield {"type": "RUN_STARTED", "threadId": "sess-boom", "runId": "turn-boom"}
        raise RuntimeError("boom")

    frames = list(_encode_agui_sse(_crashing_stream(), run_id="turn-boom", session_code="sess-boom", writer=writer))
    assert '"RUN_ERROR"' in frames[-1].decode("utf-8")
    assert "智能体响应异常，请重试" in frames[-1].decode("utf-8")
    assert created[-1]["payload"]["status"] == "error"
    assert updates[-1]["json"] == {"status": "failed"}


def test_collect_caller_otel_targets_from_apm_and_endpoints_env(monkeypatch):
    for key in (
        "BKAI_AGENT_OTEL_ENABLED",
        "BKAI_AGENT_APM_OTEL_ENABLED",
        "OTEL_GRPC_URL",
        "OTEL_BK_DATA_TOKEN",
        "BKAPP_OTEL_GRPC_HOST",
        "BKAPP_OTEL_BK_DATA_TOKEN",
        "BKAI_AGENT_OTEL_ENDPOINTS",
        "BKAI_AGENT_OTEL_TOKEN",
        "BKAI_AGENT_OTEL_EXPORTER_TYPE",
    ):
        monkeypatch.delenv(key, raising=False)

    assert collect_caller_otel_targets() == []

    monkeypatch.setenv("BKAI_AGENT_APM_OTEL_ENABLED", "True")
    monkeypatch.setenv("OTEL_GRPC_URL", "http://apm-collector.example:4317")
    monkeypatch.setenv("OTEL_BK_DATA_TOKEN", "apm-tok-1")
    monkeypatch.setenv(
        "BKAI_AGENT_OTEL_ENDPOINTS",
        json.dumps(
            [
                {"url": "http://[invalid", "token": "tok"},
                {"url": "https://extra-otel.example:4318", "token": "extra-tok", "exporter_type": "http"},
                {"url": "http://apm-collector.example:4317/", "token": "apm-tok-1", "exporter_type": "grpc"},
                {"url": "https://bad:secret@invalid.example", "token": "tok"},
            ]
        ),
    )

    targets = collect_caller_otel_targets()
    assert targets == [
        {
            "endpoint": "https://extra-otel.example:4318",
            "token": "extra-tok",
            "protocol": "http",
            "capture_content": True,
        },
        {
            "endpoint": "http://apm-collector.example:4317/",
            "token": "apm-tok-1",
            "protocol": "grpc",
            "capture_content": True,
        },
    ]

    monkeypatch.setenv("BKAI_AGENT_OTEL_ENABLED", "false")
    assert collect_caller_otel_targets() == []


def test_collect_caller_otel_targets_capture_content_global_and_per_endpoint_overrides(monkeypatch):
    for key in (
        "BKAI_AGENT_OTEL_ENABLED",
        "BKAI_AGENT_OTEL_CAPTURE_CONTENT",
        "BKAI_AGENT_APM_OTEL_ENABLED",
        "OTEL_GRPC_URL",
        "OTEL_BK_DATA_TOKEN",
        "BKAI_AGENT_OTEL_ENDPOINTS",
    ):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setenv("BKAI_AGENT_OTEL_ENABLED", "true")
    monkeypatch.setenv("BKAI_AGENT_APM_OTEL_ENABLED", "true")
    monkeypatch.setenv("OTEL_GRPC_URL", "http://apm.example:4317")
    monkeypatch.setenv("OTEL_BK_DATA_TOKEN", "apm-tok")

    # 1. 全局关闭内容采集时，APM 与未显式声明的端点均关闭，单端点显式 True 可覆盖
    monkeypatch.setenv("BKAI_AGENT_OTEL_CAPTURE_CONTENT", "false")
    monkeypatch.setenv(
        "BKAI_AGENT_OTEL_ENDPOINTS",
        json.dumps(
            [
                {"url": "https://plain.example:4318", "token": "tok-plain", "exporter_type": "http"},
                {
                    "url": "https://override-on.example:4318",
                    "token": "tok-on",
                    "exporter_type": "http",
                    "capture_content": True,
                },
            ]
        ),
    )
    assert collect_caller_otel_targets() == [
        {
            "endpoint": "https://plain.example:4318",
            "token": "tok-plain",
            "protocol": "http",
            "capture_content": False,
        },
        {
            "endpoint": "https://override-on.example:4318",
            "token": "tok-on",
            "protocol": "http",
            "capture_content": True,
        },
        {
            "endpoint": "http://apm.example:4317",
            "token": "apm-tok",
            "protocol": "grpc",
            "capture_content": False,
        },
    ]

    # 2. 默认开启内容采集时，单端点显式 False 可单独关闭
    monkeypatch.delenv("BKAI_AGENT_OTEL_CAPTURE_CONTENT", raising=False)
    monkeypatch.setenv(
        "BKAI_AGENT_OTEL_ENDPOINTS",
        json.dumps(
            [
                {
                    "url": "https://override-off.example:4318",
                    "token": "tok-off",
                    "exporter_type": "http",
                    "capture_content": False,
                },
            ]
        ),
    )
    assert collect_caller_otel_targets() == [
        {
            "endpoint": "https://override-off.example:4318",
            "token": "tok-off",
            "protocol": "http",
            "capture_content": False,
        },
        {
            "endpoint": "http://apm.example:4317",
            "token": "apm-tok",
            "protocol": "grpc",
            "capture_content": True,
        },
    ]


@pytest.mark.parametrize("raw", ["[", "[" * 10000 + "]" * 10000])
def test_invalid_endpoints_preserve_apm_target(monkeypatch, raw):
    monkeypatch.setenv("BKAI_AGENT_OTEL_ENABLED", "true")
    monkeypatch.setenv("BKAI_AGENT_OTEL_ENDPOINTS", raw)
    monkeypatch.setenv("BKAI_AGENT_APM_OTEL_ENABLED", "true")
    monkeypatch.setenv("OTEL_GRPC_URL", "http://apm.example:4317")
    monkeypatch.setenv("OTEL_BK_DATA_TOKEN", "test-apm")
    assert collect_caller_otel_targets() == [
        {
            "endpoint": "http://apm.example:4317",
            "token": "test-apm",
            "protocol": "grpc",
            "capture_content": True,
        }
    ]


def test_serving_client_forwards_caller_otel_targets(monkeypatch):
    captured = {}

    def fake_post(url, json=None, headers=None, stream=False, allow_redirects=True, timeout=None):
        captured["json"] = json
        return _FakeResponse(
            200,
            [
                '{"threadId":"s1","runId":"r1","event":{"type":"RUN_STARTED","runId":"r1"}}',
                '{"threadId":"s1","runId":"r1","event":{"type":"RUN_FINISHED","runId":"r1"}}',
            ],
        )

    monkeypatch.setenv("BKAI_AGENT_OTEL_ENABLED", "true")
    monkeypatch.setenv("BKAI_AGENT_APM_OTEL_ENABLED", "true")
    monkeypatch.setenv("OTEL_GRPC_URL", "http://saas-apm.example:4317")
    monkeypatch.setenv("OTEL_BK_DATA_TOKEN", "saas-apm-token")
    monkeypatch.delenv("BKAI_AGENT_OTEL_ENDPOINTS", raising=False)
    monkeypatch.setattr("bk_plugin.services.channel_gateway.requests.post", fake_post)

    client = ChannelGatewayServingClient()
    client.invoke_serving(
        session_code="s1",
        run_id="r1",
        text="ping",
        access_token="user-tok",
        agent_code="demo-craw-agent",
        version="0.0.1",
        tenant_id="system",
        username="alice",
    )

    assert captured["json"]["otel_targets"] == [
        {
            "endpoint": "http://saas-apm.example:4317",
            "token": "saas-apm-token",
            "protocol": "grpc",
            "capture_content": True,
        }
    ]


def test_run_initialization_is_forwarded_without_persisting():
    writer = Mock()
    event = {
        "type": "CUSTOM",
        "name": "run.initialization",
        "value": {
            "runId": "r",
            "threadId": "s",
            "operation": "adapter_upgrade",
            "status": "started",
            "message": "Upgrading…",
        },
    }
    events = [event, {"type": "RUN_FINISHED", "runId": "r", "threadId": "s"}]
    frames = list(_encode_agui_sse(iter(events), run_id="r", session_code="s", writer=writer))
    assert json.loads(frames[0][5:]) == event
    writer.assert_called_once()
    assert writer.call_args.args[0].type == "RUN_FINISHED"


def test_missing_terminal_on_none_eof():
    response = _FakeResponse(200, [])
    response.raw = Mock()
    response.raw.read1.side_effect = [b'{"type":"RUN_STARTED"}\n', None]
    events = ChannelGatewayServingClient()._iter_serving_events(response)
    assert next(events)["type"] == "RUN_STARTED"
    with pytest.raises(ChannelGatewayError, match="终态"):
        next(events)
    assert response.closed
