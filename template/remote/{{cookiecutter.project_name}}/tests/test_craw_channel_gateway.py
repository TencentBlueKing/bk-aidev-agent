# -*- coding: utf-8 -*-
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aidev_agent.services.event_handlers.agui_writer import AGUISessionWriter
from django.conf import settings

if not settings.configured:
    settings.configure(
        APP_CODE="demo-craw-agent",
        SECRET_KEY="demo-secret",
        AIDEV_GATEWAY_NAME="bkaidev",
        BK_APIGW_STAGE="stag",
        BK_APIGW_MANAGER_URL_TMPL="https://{api_name}.apigw.example.com",
        CHANNEL_GATEWAY_SERVING_TIMEOUT=180,
    )

from bk_plugin.services import auth as auth_service
from bk_plugin.services.agui_persistence import encode_agui_sse as _encode_agui_sse
from bk_plugin.services.channel_gateway import ChannelGatewayError, ChannelGatewayServingClient


class _FakeResponse:
    def __init__(self, status_code: int, lines: list[str], json_body=None):
        self.status_code = status_code
        self._lines = lines
        self._json = json_body
        self.text = "\n".join(lines)
        self.closed = False

    def iter_lines(self, decode_unicode: bool = True):
        yield from self._lines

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
    )

    assert captured["url"] == "https://bkaidev.apigw.example.com/stag/api/aidev/channel-gateway/runtime/serving/"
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
        http_client.serving_url() == "http://bkaidev.apigw.example.com/stag/api/aidev/channel-gateway/runtime/serving/"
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
    assert '_router.register("abilities"' not in openapi_urls
    assert 'include("aidev_bkplugin.private.urls")' not in private_urls
    assert "PrivatePingViewSet" not in private_urls
    assert "PrivateCrawPingViewSet" in private_urls
    assert 'BK_APIGW_CORS_ALLOW_ORIGINS\n            value: "**"' not in app_desc
    meta_src = (root / "bk_plugin" / "meta.py").read_text(encoding="utf-8")
    assert '"""' not in meta_src.split("description =", 1)[1]
    dev_block = patch_urls.split('if settings.ENVIRONMENT == "dev":', 1)[1]
    assert "schema-json" in dev_block and "schema-redoc" in dev_block


def test_app_mode_token_resolution_distinguishes_verified_app_and_unverified_caller():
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

    # 2. APIGW 应用态验签通过（无用户态 JWT）：不信任伪造 header token，但允许按用户名换票
    app_mode_req = SimpleNamespace(
        headers={"X-Bkapi-Authorization": json.dumps({"access_token": "spoofed-tok"})},
        app=SimpleNamespace(verified=True, bk_app_code="caller-app"),
        jwt=SimpleNamespace(payload={"user": {"verified": False, "username": ""}}),
    )
    assert (
        auth_service.resolve_user_access_token(app_mode_req, "alice", oauth_client=fake_oauth, allow_header_token=True)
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
