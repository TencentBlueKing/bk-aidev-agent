# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from django.conf import settings
from rest_framework.test import APIRequestFactory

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

from bk_plugin.apis import chat as chat_mod
from bk_plugin.apis.chat import CrawChatCompletionViewSet, _extract_input_turn


def test_extract_input_turn_splits_files_and_images():
    data = {
        "chat_history": [
            {"role": "user", "content": "历史消息"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "分析附件"},
                    {"type": "binary", "outputId": "files/data.xlsx", "mime_type": "application/vnd.ms-excel"},
                    {"type": "binary", "outputId": "files/pic.png", "mime_type": "image/png", "filename": "pic.png"},
                ],
            },
        ]
    }
    text, images = _extract_input_turn(data, session_code="sess-99")
    assert text.startswith("分析附件")
    assert "- /app/.storage/session/sess-99/files/data.xlsx" in text
    assert "pic.png" not in text
    assert images == [{"path": "files/pic.png", "filename": "pic.png", "mime_type": "image/png"}]


def test_resolve_latest_session_user_turn_never_replays_older_text_turn():
    view = CrawChatCompletionViewSet()
    manager = MagicMock()
    manager.list_session_contents.return_value = [
        {"role": "user", "content": "第一轮历史文本", "property": {"turn_id": "turn-old"}},
        {
            "role": "user",
            "content": [{"type": "binary", "outputId": "files/latest.pdf", "mime_type": "application/pdf"}],
            "property": {"turn_id": "turn-new"},
        },
    ]
    text, images, turn_id = view._resolve_latest_session_user_turn(manager, "sess-100")
    assert turn_id == "turn-new"
    assert "第一轮历史文本" not in text
    assert "请查看并处理我上传的文件" in text
    assert "- /app/.storage/session/sess-100/files/latest.pdf" in text
    assert images == []


def test_resolve_latest_session_user_turn_empty_latest_does_not_fallback_to_older():
    view = CrawChatCompletionViewSet()
    manager = MagicMock()
    manager.list_session_contents.return_value = [
        {"role": "user", "content": "旧文本", "property": {"turn_id": "turn-old"}},
        {"role": "user", "content": [{"type": "text", "text": "   "}], "property": {"turn_id": "turn-empty"}},
    ]
    text, images, turn_id = view._resolve_latest_session_user_turn(manager, "sess-101")
    assert text == ""
    assert images == []
    assert turn_id == "turn-empty"


def test_create_forwards_images_to_invoke_serving_and_rejects_traversal(monkeypatch):
    captured = {}

    class FakeClient:
        def invoke_serving(self, **kwargs):
            captured.update(kwargs)
            return {"output": "ok", "events": []}

    class FakeView(CrawChatCompletionViewSet):
        permission_classes = []
        authentication_classes = []
        client_cls = FakeClient

        def get_username(self):
            return "alice"

        def get_resource_manager(self):
            return SimpleNamespace(get_agent_code=lambda: "demo-craw-agent", get_client=lambda: None)

    monkeypatch.setattr(chat_mod, "_resolve_user_access_token", lambda *a, **kw: "tok")
    factory = APIRequestFactory()

    req = factory.post(
        "/chat_completion/",
        {
            "session_code": "sess-200",
            "stream": False,
            "chat_history": [
                {
                    "role": "user",
                    "content": [{"type": "binary", "outputId": "files/img.png", "mime_type": "image/png"}],
                }
            ],
        },
        format="json",
    )
    req.user = SimpleNamespace(username="alice", is_authenticated=True)
    resp = FakeView.as_view({"post": "create"})(req)
    assert resp.status_code == 200
    assert captured["images"] == [{"path": "files/img.png", "filename": "img.png", "mime_type": "image/png"}]
    assert "请查看并处理我上传的图片" in captured["text"]

    bad_req = factory.post(
        "/chat_completion/",
        {
            "session_code": "sess-200",
            "stream": False,
            "chat_history": [
                {"role": "user", "content": [{"type": "binary", "outputId": "../escape.png", "mime_type": "image/png"}]}
            ],
        },
        format="json",
    )
    bad_req.user = SimpleNamespace(username="alice", is_authenticated=True)
    bad_resp = FakeView.as_view({"post": "create"})(bad_req)
    assert bad_resp.status_code == 400


@pytest.mark.parametrize(
    "payload",
    [
        {
            "session_code": "sess-old",
            "stream": False,
            "chat_history": [
                {"role": "user", "content": "上轮有效文本"},
                {"role": "user", "content": [{"type": "text", "text": "   "}]},
            ],
        },
        {
            "session_code": "sess-old",
            "stream": False,
            "chat_history": [
                {"role": "user", "content": "上轮有效文本"},
                {"role": "user", "content": [{"type": "image", "url": "https://example.com/external.png"}]},
            ],
        },
        {
            "session_code": "sess-old",
            "stream": False,
            "input": "   ",
        },
    ],
)
def test_create_rejects_empty_or_invalid_explicit_turn_without_replaying_db(monkeypatch, payload):
    invoked = MagicMock(return_value={"output": "should-not-run", "events": []})
    db_list = MagicMock(
        return_value=[{"role": "user", "content": "库中上一轮文本", "property": {"turn_id": "turn-old"}}]
    )

    class FakeClient:
        invoke_serving = invoked

    class FakeView(CrawChatCompletionViewSet):
        permission_classes = []
        authentication_classes = []
        client_cls = FakeClient

        def get_username(self):
            return "alice"

        def get_resource_manager(self):
            return SimpleNamespace(get_agent_code=lambda: "demo-craw-agent", get_client=lambda: None)

    monkeypatch.setattr(chat_mod, "_resolve_user_access_token", lambda *a, **kw: "tok")
    monkeypatch.setattr(chat_mod.SessionManager, "list_session_contents", db_list)

    factory = APIRequestFactory()
    req = factory.post("/chat_completion/", payload, format="json")
    req.user = SimpleNamespace(username="alice", is_authenticated=True)
    resp = FakeView.as_view({"post": "create"})(req)
    assert resp.status_code == 400
    db_list.assert_not_called()
    invoked.assert_not_called()


@pytest.mark.parametrize(
    "bad_path",
    [
        "$STORAGE_PATH/session//other/secret.txt",
        "${STORAGE_PATH}/session//other/secret.txt",
        "/app/.storage/session//other/secret.txt",
    ],
)
def test_create_rejects_double_slash_storage_prefix_paths(monkeypatch, bad_path):
    invoked = MagicMock(return_value={"output": "should-not-run", "events": []})

    class FakeClient:
        invoke_serving = invoked

    class FakeView(CrawChatCompletionViewSet):
        permission_classes = []
        authentication_classes = []
        client_cls = FakeClient

        def get_username(self):
            return "alice"

        def get_resource_manager(self):
            return SimpleNamespace(get_agent_code=lambda: "demo-craw-agent", get_client=lambda: None)

    monkeypatch.setattr(chat_mod, "_resolve_user_access_token", lambda *a, **kw: "tok")
    factory = APIRequestFactory()
    req = factory.post(
        "/chat_completion/",
        {
            "session_code": "sess-201",
            "stream": False,
            "chat_history": [
                {"role": "user", "content": [{"type": "binary", "outputId": bad_path, "mime_type": "image/png"}]}
            ],
        },
        format="json",
    )
    req.user = SimpleNamespace(username="alice", is_authenticated=True)
    resp = FakeView.as_view({"post": "create"})(req)
    assert resp.status_code == 400
    invoked.assert_not_called()
