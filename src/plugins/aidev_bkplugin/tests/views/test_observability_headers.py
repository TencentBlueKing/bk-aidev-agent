# -*- coding: utf-8 -*-
"""PaaS 环境解析与流式响应头单元测试。"""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

_bk_plugin_framework = MagicMock()
_bk_plugin_framework.kit.decorators.inject_user_token = lambda func: func
sys.modules.setdefault("bk_plugin_framework", _bk_plugin_framework)
sys.modules.setdefault("bk_plugin_framework.kit", _bk_plugin_framework.kit)
sys.modules.setdefault("bk_plugin_framework.kit.decorators", _bk_plugin_framework.kit.decorators)

from aidev_bkplugin.utils import get_paas_environment  # noqa: E402
from aidev_bkplugin.views import chat as chat_view_mod  # noqa: E402


@pytest.mark.parametrize(("raw_env", "expected"), [(None, "dev"), ("stag", "stag"), ("unknown", "prod")])
def test_get_paas_environment(monkeypatch, raw_env, expected):
    if raw_env is None:
        monkeypatch.delenv("BKPAAS_ENVIRONMENT", raising=False)
    else:
        monkeypatch.setenv("BKPAAS_ENVIRONMENT", raw_env)

    assert get_paas_environment() == expected


def test_streaming_response_exposes_otel_trace_id_header(monkeypatch):
    monkeypatch.setattr(chat_view_mod, "get_response_trace_id", lambda _req: "a" * 32)
    view = chat_view_mod.ChatCompletionViewSet()
    view.request = SimpleNamespace(_request=object())

    response = view.streaming_response(iter(["data: ok\n\n"]))

    assert response.headers["Otel-Trace-Id"] == "a" * 32
    assert "Otel-Trace-Id" in response.headers["Access-Control-Expose-Headers"]
