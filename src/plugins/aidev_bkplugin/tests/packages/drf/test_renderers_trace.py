import json
from types import SimpleNamespace

import pytest
from aidev_bkplugin.packages.drf.renderers import APIRenderer, get_response_trace_id


def test_get_response_trace_id_falls_back_to_current_span(mocker):
    trace_id = "b" * 32
    mocker.patch("aidev_bkplugin.packages.drf.renderers.get_current_trace_id", return_value=trace_id)

    assert get_response_trace_id(SimpleNamespace()) == trace_id


def test_error_renderer_returns_current_trace_id(mocker):
    trace_id = "c" * 32
    mocker.patch("aidev_bkplugin.packages.drf.renderers.get_current_trace_id", return_value=trace_id)
    data = {"code": "invalid", "message": "bad request", "data": None}
    context = {
        "request": SimpleNamespace(),
        "response": SimpleNamespace(status_code=400, data=data),
    }

    content = APIRenderer().render(data, renderer_context=context)

    assert json.loads(content)["trace_id"] == trace_id


@pytest.mark.parametrize(
    "status_code, data, expected_code, expected_message, expected_data",
    [
        (400, {"error": "input is required"}, "400", "input is required", {"error": "input is required"}),
        (
            403,
            {"detail": "Authentication credentials were not provided."},
            "403",
            "Authentication credentials were not provided.",
            {"detail": "Authentication credentials were not provided."},
        ),
        (
            400,
            {"input": ["required"], "non_field_errors": ["conflict"]},
            "400",
            "input:required; conflict",
            {"input": ["required"], "non_field_errors": ["conflict"]},
        ),
        (400, {"code": "INVALID_INPUT"}, "INVALID_INPUT", "code:INVALID_INPUT", None),
        (400, {"code": "400", "detail": "detail fallback"}, "400", "detail fallback", None),
        (400, {"code": "400", "error": "error fallback"}, "400", "error fallback", None),
        (400, {"message": "only message"}, "400", "only message", None),
        (
            400,
            {"result": False, "code": "400", "message": {"error": "input is required"}, "data": None},
            "400",
            "input is required",
            None,
        ),
        (
            403,
            {"result": False, "code": "403", "message": {"detail": "nested detail"}, "data": None},
            "403",
            "nested detail",
            None,
        ),
        (
            403,
            {"error": {"code": "403", "message": "forbidden", "data": {"reason": "no_token"}}},
            "403",
            "forbidden",
            {"reason": "no_token"},
        ),
        (400, {"ids": [1, 2]}, "400", "ids:1 2", {"ids": [1, 2]}),
        (
            400,
            {"code": ["already exists"], "name": ["required"]},
            "400",
            "code:already exists; name:required",
            {"code": ["already exists"], "name": ["required"]},
        ),
    ],
)
def test_error_renderer_handles_missing_code_or_message_without_key_error(
    mocker, status_code, data, expected_code, expected_message, expected_data
):
    trace_id = "d" * 32
    mocker.patch("aidev_bkplugin.packages.drf.renderers.get_current_trace_id", return_value=trace_id)
    context = {
        "request": SimpleNamespace(),
        "response": SimpleNamespace(status_code=status_code, data=data),
    }

    payload = json.loads(APIRenderer().render(data, renderer_context=context))

    assert payload["trace_id"] == trace_id
    assert payload["error"] == {
        "code": expected_code,
        "message": expected_message,
        "data": expected_data,
        "trace_id": trace_id,
    }
