# -*- coding: utf-8 -*-
import json
from pathlib import Path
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
    )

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
