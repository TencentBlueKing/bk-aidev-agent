# -*- coding: utf-8 -*-
import time
from unittest.mock import Mock

import pytest
from aidev_bkplugin.packages.drf import exception as drf_exception
from aidev_bkplugin.packages.drf.exception import (
    custom_exception_handler,
    record_client_error_on_span,
    record_exception_on_span,
)
from blueapps.core.exceptions import BlueException
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response


class _ClientBlueException(BlueException):
    STATUS_CODE = 400
    ERROR_CODE = "1640002"
    MESSAGE = "invalid token=YWJjZA=="


class _StringCodeBlueException(BlueException):
    STATUS_CODE = 403
    ERROR_CODE = "FORBIDDEN"
    MESSAGE = "Authorization: Bearer eyJ0eXAiOiJKV1Q== denied"


@pytest.fixture()
def tracer_and_exporter(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test.bkplugin.exception")
    monkeypatch.setattr(drf_exception, "trace", trace)
    return tracer, exporter


class TestCustomExceptionHandler:
    def test_5xx_records_exception_and_error_status(self, tracer_and_exporter):
        tracer, exporter = tracer_and_exporter
        with tracer.start_as_current_span("view"):
            try:
                raise RuntimeError("boom token=YWJjZA== secret='a b'")
            except RuntimeError as exc:
                response = custom_exception_handler(exc, {})

        span = exporter.get_finished_spans()[0]
        assert response.status_code == 500
        assert span.status.status_code == StatusCode.ERROR
        assert "YWJjZA==" not in (span.status.description or "")
        assert "a b" not in (span.status.description or "")
        assert len(span.events) == 1
        assert span.events[0].name == "exception"
        exc_msg = span.events[0].attributes["exception.message"]
        exc_stack = span.events[0].attributes["exception.stacktrace"]
        assert exc_msg == "boom token=[REDACTED] secret='[REDACTED]'"
        assert "YWJjZA==" not in exc_stack
        assert "a b" not in exc_stack

    @pytest.mark.parametrize(
        "exc, expected_status, expected_type, expected_code, expected_message",
        [
            (ValidationError("input is required"), 400, "ValidationError", 400, "input is required"),
            (ValidationError({"input": ["不能为空"]}), 400, "ValidationError", 400, "input: 不能为空"),
            (
                ValidationError({"session_code": ["格式错误"]}),
                400,
                "ValidationError",
                400,
                "session_code: 格式错误",
            ),
            (
                ValidationError({"data": ["非法 JSON"], "code": ["已存在"]}),
                400,
                "ValidationError",
                400,
                "data: 非法 JSON; code: 已存在",
            ),
            (PermissionDenied("forbidden"), 403, "PermissionDenied", 403, "forbidden"),
            (_ClientBlueException(), 400, "_ClientBlueException", 1640002, "invalid token=[REDACTED]"),
            (_StringCodeBlueException(), 403, "_StringCodeBlueException", 403, "Authorization: [REDACTED]"),
        ],
    )
    def test_4xx_records_sanitized_context_without_error_status(
        self, tracer_and_exporter, exc, expected_status, expected_type, expected_code, expected_message
    ):
        tracer, exporter = tracer_and_exporter
        with tracer.start_as_current_span("view"):
            response = custom_exception_handler(exc, {})

        span = exporter.get_finished_spans()[0]
        assert response.status_code == expected_status
        assert span.status.status_code == StatusCode.UNSET
        assert span.attributes["error.type"] == expected_type
        assert span.attributes["result_code"] == expected_code
        assert span.attributes["result_message"] == expected_message
        assert span.events[0].name == "http.client_error"
        assert span.events[0].attributes["result_message"] == expected_message

    @pytest.mark.parametrize(
        "raw_message, leaked_fragments, expected_message",
        [
            ("bad token=YWJjZA== retry", ("YWJjZA==",), "bad token=[REDACTED]"),
            ("bad token=abc def== retry", ("abc", "def=="), "bad token=[REDACTED]"),
            ("bad token = abc def==", ("abc", "def=="), "bad token = [REDACTED]"),
            ("password=my secret phrase, field=x", ("secret", "phrase"), "password=[REDACTED], field=x"),
            ("token=abc def== secret='x y'", ("abc", "def==", "x y"), "token=[REDACTED] secret='[REDACTED]'"),
            ('bad token="abc def==" failed', ("abc", "def=="), 'bad token="[REDACTED]" failed'),
            ('bad token="abc def==', ("abc", "def=="), 'bad token="[REDACTED]'),
            ('password="abc\'def ghi" ok', ("abc", "def", "ghi"), 'password="[REDACTED]" ok'),
            ("password='abc\"def ghi' ok", ("abc", "def", "ghi"), "password='[REDACTED]' ok"),
            ("password=\"abc'def ghi", ("abc", "def", "ghi"), 'password="[REDACTED]'),
            ('password="abc\\"def ghi" ok', ("abc", "def", "ghi"), 'password="[REDACTED]" ok'),
            ("password='abc\\'def ghi' ok", ("abc", "def", "ghi"), "password='[REDACTED]' ok"),
            ('bad token="abc def\nnext error', ("abc", "def"), 'bad token="[REDACTED]\nnext error'),
            ('bad token="abc def\r\nnext error', ("abc", "def"), 'bad token="[REDACTED]\r\nnext error'),
            ('bad token="abc\\', ("abc", "\\"), 'bad token="[REDACTED]'),
            ('bad token="abc\\\nnext error', ("abc", "\\"), 'bad token="[REDACTED]\nnext error'),
            (
                'bad token="abc secret=inner_val" password=outer_val',
                ("abc", "inner_val", "outer_val"),
                'bad token="[REDACTED]" password=[REDACTED]',
            ),
            (
                '{\n  "access_token":\n    "YWJjZA==",\r\n  "bk_app_secret":\r\n    "s3cr3t=="\n}',
                ("YWJjZA==", "s3cr3t=="),
                '{\n  "access_token":\n    "[REDACTED]",\r\n  "bk_app_secret":\r\n    "[REDACTED]"\n}',
            ),
            ("token:\n  YWJjZA==\nnext=ok", ("YWJjZA==",), "token:\n  [REDACTED]\nnext=ok"),
            ('{"access_token": "eyJhbG.123==', ("eyJhbG.123==",), '{"access_token": "[REDACTED]'),
            ("Authorization: Bearer eyJhbG.123== denied", ("eyJhbG.123==",), "Authorization: [REDACTED]"),
            ("Authorization=Basic dXNlcjpwYXNz==", ("dXNlcjpwYXNz==",), "Authorization=[REDACTED]"),
            (
                '{"access_token": "YWJjZA==", "bk_app_secret": "s3cr3t=="}',
                ("YWJjZA==", "s3cr3t=="),
                '{"access_token": "[REDACTED]", "bk_app_secret": "[REDACTED]"}',
            ),
            (
                "https://example.com?token=abc def==&page=1",
                ("abc", "def=="),
                "https://example.com?token=[REDACTED]&page=1",
            ),
        ],
    )
    def test_4xx_redacts_credentials_and_base64_padding(
        self, tracer_and_exporter, raw_message, leaked_fragments, expected_message
    ):
        tracer, exporter = tracer_and_exporter
        with tracer.start_as_current_span("view"):
            custom_exception_handler(ValidationError(raw_message), {})

        span = exporter.get_finished_spans()[0]
        for fragment in leaked_fragments:
            assert fragment not in span.attributes["result_message"]
            assert fragment not in span.events[0].attributes["result_message"]
        assert span.attributes["result_message"] == expected_message
        assert drf_exception.sanitize_error_message(expected_message) == expected_message

    def test_record_client_error_truncates_and_tolerates_missing_otel(self, tracer_and_exporter, monkeypatch):
        tracer, exporter = tracer_and_exporter
        with tracer.start_as_current_span("view"):
            record_client_error_on_span(
                status_code=400,
                message="m" * 600 + ", token=YWJjZA==",
                error_type="ValidationError",
                result_code=2**63,
            )

        span = exporter.get_finished_spans()[0]
        assert span.attributes["result_code"] == 400
        assert len(span.attributes["result_message"]) == 512
        assert span.attributes["result_message"].endswith("...")
        assert "YWJjZA==" not in span.attributes["result_message"]

        monkeypatch.setattr(drf_exception, "trace", None)
        record_client_error_on_span(status_code=400, message="no otel")
        assert custom_exception_handler(ValidationError("no otel"), {}).status_code == 400

    @pytest.mark.parametrize("status_code", [200, 399, 500])
    def test_record_helpers_ignore_out_of_range_status_codes(self, tracer_and_exporter, status_code):
        tracer, exporter = tracer_and_exporter
        with tracer.start_as_current_span("view"):
            record_client_error_on_span(status_code=status_code, message="ignored")
            if status_code < 400:
                record_exception_on_span(ValueError("ignored"), Response({"ok": True}, status=status_code))

        span = exporter.get_finished_spans()[0]
        assert dict(span.attributes) == {}
        assert span.events == ()

    def test_record_helpers_skip_non_recording_span(self, monkeypatch):
        fake_span = Mock()
        fake_span.is_recording.return_value = False
        fake_trace = Mock()
        fake_trace.get_current_span.return_value = fake_span
        monkeypatch.setattr(drf_exception, "trace", fake_trace)

        record_client_error_on_span(status_code=400, message="bad")
        record_exception_on_span(ValidationError("bad"), Response(["bad"], status=400))
        record_exception_on_span(RuntimeError("boom"), Response({"code": 500}, status=500))

        fake_span.set_attribute.assert_not_called()
        fake_span.add_event.assert_not_called()
        fake_span.record_exception.assert_not_called()
        fake_span.set_status.assert_not_called()

    def test_sanitize_error_message_linear_time_on_long_whitespace(self):
        spaces = " " * 25000
        start = time.perf_counter()
        plain = drf_exception.sanitize_error_message(f"token=abc{spaces}tail", max_length=0)
        adjacent = drf_exception.sanitize_error_message(f"token=abc{spaces}secret=xyz_secret", max_length=0)
        elapsed = time.perf_counter() - start

        assert plain == "token=[REDACTED]"
        assert adjacent == f"token=[REDACTED]{spaces}secret=[REDACTED]"
        assert "xyz_secret" not in adjacent
        assert elapsed < 0.5
