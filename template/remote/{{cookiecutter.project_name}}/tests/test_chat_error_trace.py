# -*- coding: utf-8 -*-
"""薄壳对话接口 400/403/上游错误 APIRenderer 兼容与 Span 脱敏上下文回归测试。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from aidev_bkplugin.packages.drf.renderers import APIRenderer
from bk_plugin.apis import chat as chat_api
from bk_plugin.apis.chat import CrawChatCompletionViewSet
from bk_plugin.services.channel_gateway import ChannelGatewayError
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode


def _make_tracer_and_exporter():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider.get_tracer("test.remote.chat_error_trace"), exporter


def _make_request(data: dict):
    return SimpleNamespace(
        data=data,
        COOKIES={},
        headers={"Accept-Language": "zh-CN"},
        TENANT_ID="system",
        _request=SimpleNamespace(),
    )


def _make_view(monkeypatch, *, token: str = "user-tok", gateway_exc: ChannelGatewayError | None = None):
    monkeypatch.setattr(chat_api, "_resolve_user_access_token", lambda *args, **kwargs: token)
    view = CrawChatCompletionViewSet()
    view.get_username = lambda: "alice"
    view.get_resource_manager = lambda: SimpleNamespace(
        get_agent_code=lambda: "demo-craw-agent", get_client=lambda: None
    )
    if gateway_exc is not None:

        class _FailingClient:
            def invoke_serving(self, **kwargs):
                raise gateway_exc

        view.client_cls = _FailingClient
    return view


class TestCrawChatErrorTraceAndRenderer:
    @pytest.mark.parametrize(
        "payload, token, expected_status, expected_type, expected_message",
        [
            ({"session_code": "../bad", "input": "hi"}, "user-tok", 400, "ValidationError", "invalid session_code"),
            ({"thread_id": "../bad", "input": "hi"}, "user-tok", 400, "ValidationError", "invalid thread_id"),
            ({"run_id": "../bad", "input": "hi"}, "user-tok", 400, "ValidationError", "invalid run_id"),
            ({"input": "   "}, "user-tok", 400, "ValidationError", "input is required"),
            ({"input": "hello"}, "", 403, "PermissionDenied", "用户凭据不可用，请重新登录"),
        ],
    )
    def test_400_and_403_render_with_api_renderer_and_record_span_context(
        self, monkeypatch, payload, token, expected_status, expected_type, expected_message
    ):
        tracer, exporter = _make_tracer_and_exporter()
        view = _make_view(monkeypatch, token=token)
        request = _make_request(payload)

        with tracer.start_as_current_span("POST /chat_completion/") as span:
            expected_trace = format(span.get_span_context().trace_id, "032x")
            response = view.create(request)
            rendered = json.loads(
                APIRenderer().render(response.data, renderer_context={"request": request, "response": response})
            )

        finished = exporter.get_finished_spans()[0]
        assert response.status_code == expected_status
        assert rendered["trace_id"] == expected_trace
        assert rendered["error"]["code"] == str(expected_status)
        assert rendered["error"]["message"] == expected_message
        assert finished.status.status_code == StatusCode.UNSET
        assert finished.attributes["error.type"] == expected_type
        assert finished.attributes["result_code"] == expected_status
        assert finished.attributes["result_message"] == expected_message
        assert finished.events[0].name == "http.client_error"

    def test_400_rendered_after_plugin_finalize_response_has_clean_message(self, monkeypatch):
        view = _make_view(monkeypatch, token="user-tok")
        request = _make_request({"input": ""})
        response = view.create(request)
        view.headers = {}
        finalized = view.finalize_response(request, response)
        rendered = json.loads(
            APIRenderer().render(finalized.data, renderer_context={"request": request, "response": finalized})
        )

        assert finalized.status_code == 400
        assert rendered["error"]["code"] == "400"
        assert rendered["error"]["message"] == "input is required"

    @pytest.mark.parametrize(
        "exc, expected_span_status, expected_event_name, expected_message",
        [
            (
                ChannelGatewayError("rejected token=YWJjZA== invalid", status_code=400),
                StatusCode.UNSET,
                "http.client_error",
                "rejected token=[REDACTED]",
            ),
            (
                ChannelGatewayError("upstream crash token=YWJjZA== secret='a b'", status_code=502),
                StatusCode.ERROR,
                "exception",
                "上游服务暂时不可用，请稍后重试",
            ),
        ],
    )
    def test_non_streaming_gateway_error_records_span_and_renders(
        self, monkeypatch, exc, expected_span_status, expected_event_name, expected_message
    ):
        tracer, exporter = _make_tracer_and_exporter()
        view = _make_view(monkeypatch, gateway_exc=exc)
        request = _make_request({"input": "hello", "stream": False})

        with tracer.start_as_current_span("POST /chat_completion/"):
            response = view.create(request)
            rendered = json.loads(
                APIRenderer().render(response.data, renderer_context={"request": request, "response": response})
            )

        finished = exporter.get_finished_spans()[0]
        assert response.status_code == exc.status_code
        assert rendered["error"]["code"] == str(exc.status_code)
        assert finished.status.status_code == expected_span_status
        assert finished.events[0].name == expected_event_name
        if exc.status_code < 500:
            assert finished.attributes["result_code"] == exc.status_code
            assert finished.attributes["result_message"] == expected_message
            assert "YWJjZA==" not in finished.attributes["result_message"]
            assert "YWJjZA==" not in rendered["error"]["message"]
        else:
            assert rendered["error"]["message"] == expected_message
            assert "YWJjZA==" not in (finished.status.description or "")
            assert "a b" not in (finished.status.description or "")
            exc_attrs = finished.events[0].attributes
            assert "YWJjZA==" not in exc_attrs["exception.message"]
            assert "a b" not in exc_attrs["exception.message"]
            assert "YWJjZA==" not in exc_attrs["exception.stacktrace"]
            assert "a b" not in exc_attrs["exception.stacktrace"]

    @pytest.mark.parametrize(
        "raw_error",
        [
            "x" * 235 + ' token="secret_part_1 secret_part_2"',
            'upstream rejected token="secret_part_1 secret_part_2',
            "upstream rejected token=secret_part_1 secret_part_2",
            'upstream rejected password="secret_part_1\'secret_part_2" ok',
            "upstream rejected password='secret_part_1\"secret_part_2' ok",
            "upstream rejected password=\"secret_part_1'secret_part_2",
            f"token=secret_part_1{' ' * 20000}secret=secret_part_2",
        ],
    )
    def test_non_streaming_400_truncation_does_not_leak_unclosed_or_spaced_secret(self, monkeypatch, raw_error):
        tracer, exporter = _make_tracer_and_exporter()
        exc = ChannelGatewayError(raw_error, status_code=400)
        view = _make_view(monkeypatch, gateway_exc=exc)
        request = _make_request({"input": "hello", "stream": False})

        with tracer.start_as_current_span("POST /chat_completion/"):
            response = view.create(request)
            rendered = json.loads(
                APIRenderer().render(response.data, renderer_context={"request": request, "response": response})
            )

        finished = exporter.get_finished_spans()[0]
        for leaked in ("secret_part_1", "secret_part_2"):
            assert leaked not in rendered["error"]["message"]
            assert leaked not in finished.attributes["result_message"]
            assert leaked not in finished.events[0].attributes["result_message"]
        assert "[REDACTED]" in finished.attributes["result_message"]
        assert "[REDACTED]" in finished.events[0].attributes["result_message"]

    @pytest.mark.parametrize(
        "raw_error, leaked_fragments, expected_message",
        [
            (
                '{\n  "access_token":\n    "secret_part_1",\r\n  "bk_app_secret":\r\n    "secret_part_2"\n}',
                ("secret_part_1", "secret_part_2"),
                '{\n  "access_token":\n    "[REDACTED]",\r\n  "bk_app_secret":\r\n    "[REDACTED]"\n}',
            ),
            (
                'bad token="secret_part_1\nnext error',
                ("secret_part_1",),
                'bad token="[REDACTED]\nnext error',
            ),
            (
                'bad token="secret_part_1\\',
                ("secret_part_1", "\\"),
                'bad token="[REDACTED]',
            ),
            (
                'bad token="secret_part_1 secret=inner_val" password=secret_part_2',
                ("secret_part_1", "inner_val", "secret_part_2"),
                'bad token="[REDACTED]" password=[REDACTED]',
            ),
        ],
    )
    def test_non_streaming_400_multiline_escape_and_nested_key_exact_redaction(
        self, monkeypatch, raw_error, leaked_fragments, expected_message
    ):
        tracer, exporter = _make_tracer_and_exporter()
        exc = ChannelGatewayError(raw_error, status_code=400)
        view = _make_view(monkeypatch, gateway_exc=exc)
        request = _make_request({"input": "hello", "stream": False})

        with tracer.start_as_current_span("POST /chat_completion/"):
            response = view.create(request)
            rendered = json.loads(
                APIRenderer().render(response.data, renderer_context={"request": request, "response": response})
            )

        finished = exporter.get_finished_spans()[0]
        for leaked in leaked_fragments:
            assert leaked not in rendered["error"]["message"]
            assert leaked not in finished.attributes["result_message"]
            assert leaked not in finished.events[0].attributes["result_message"]
        assert rendered["error"]["message"] == expected_message
        assert finished.attributes["result_message"] == expected_message
        assert finished.events[0].attributes["result_message"] == expected_message
