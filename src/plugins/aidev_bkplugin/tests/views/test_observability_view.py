# -*- coding: utf-8 -*-
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

_bk_plugin_framework = MagicMock()
_bk_plugin_framework.kit.decorators.inject_user_token = lambda func: func
sys.modules.setdefault("bk_plugin_framework", _bk_plugin_framework)
sys.modules.setdefault("bk_plugin_framework.kit", _bk_plugin_framework.kit)
sys.modules.setdefault("bk_plugin_framework.kit.decorators", _bk_plugin_framework.kit.decorators)

from aidev_agent.packages.resource_manager import DISABLED_OBSERVABILITY_PAYLOAD  # noqa: E402
from aidev_bkplugin.views import chat as chat_mod  # noqa: E402
from aidev_bkplugin.views.agent import AgentInfoViewSet  # noqa: E402
from aidev_bkplugin.views.base import PluginViewSet  # noqa: E402
from aidev_bkplugin.views.chat import ChatCompletionViewSet  # noqa: E402


class _InMemoryObservabilityRM:
    """面向 ResourceManagerProtocol.get_agent_observability 的轻量内存适配器。"""

    def __init__(self, payload: dict | None = None, error: Exception | None = None):
        self.payload = payload
        self.error = error
        self.calls: list[dict] = []

    def get_agent_observability(self, *, username: str, environment: str = "", **kwargs) -> dict:
        self.calls.append({"username": username, "environment": environment, **kwargs})
        if self.error is not None:
            raise self.error
        return self.payload if self.payload is not None else dict(DISABLED_OBSERVABILITY_PAYLOAD)


def _make_agent_view(*, user_username: str = "", header_username: str = "", rm=None):
    view = AgentInfoViewSet()
    view.request = SimpleNamespace(
        user=SimpleNamespace(username=user_username),
        META={"HTTP_X_BKAIDEV_USER": header_username} if header_username else {},
    )
    if not hasattr(view, "get_username"):
        view.get_username = PluginViewSet.get_username.__get__(view)
    view.get_resource_manager = lambda: rm
    return view


@pytest.mark.parametrize(
    ("user_username", "header_username", "expected_user"),
    [
        ("alice", "", "alice"),
        ("", "openapi-alice", "openapi-alice"),
    ],
)
def test_agent_observability_endpoint_forwards_username_and_normalizes_config(
    user_username, header_username, expected_user
):
    template = (
        "https://bkmonitor.woa.com/?space_uid=bksaas__demo"
        "#/trace/home?app_name=bkapp_demo_prod&search_type=accurate&sceneMode=trace&trace_id={trace_id}"
    )
    rm = _InMemoryObservabilityRM(
        payload={
            "enabled": True,
            "bkmonitor_url": "https://bkmonitor.woa.com/",
            "space_uid": "bksaas__demo",
            "app_name": "bkapp_demo_prod",
            "trace_url_template": template,
        }
    )
    view = _make_agent_view(user_username=user_username, header_username=header_username, rm=rm)

    response = view.observability(view.request)

    assert response.data == {
        "enabled": True,
        "bkmonitor_url": "https://bkmonitor.woa.com",
        "space_uid": "bksaas__demo",
        "app_name": "bkapp_demo_prod",
        "trace_url_template": template,
    }
    assert rm.calls == [{"username": expected_user, "environment": ""}]


@pytest.mark.parametrize(
    ("user_username", "rm"),
    [
        ("", _InMemoryObservabilityRM()),
        ("alice", None),
        ("alice", _InMemoryObservabilityRM(error=RuntimeError("boom"))),
        ("alice", _InMemoryObservabilityRM(payload={"enabled": True, "trace_url_template": "javascript:alert(1)"})),
    ],
)
def test_agent_observability_endpoint_fails_closed(user_username, rm):
    view = _make_agent_view(user_username=user_username, rm=rm)

    response = view.observability(view.request)

    assert response.data == DISABLED_OBSERVABILITY_PAYLOAD


def test_streaming_response_exposes_otel_trace_id_header(monkeypatch):
    monkeypatch.setattr(chat_mod, "get_response_trace_id", lambda _req: "a" * 32)
    view = ChatCompletionViewSet()
    view.request = SimpleNamespace(_request=SimpleNamespace())

    response = view.streaming_response(iter(["data: ok\n\n"]))

    assert response.headers["Otel-Trace-Id"] == "a" * 32
    assert "Otel-Trace-Id" in response.headers["Access-Control-Expose-Headers"]
