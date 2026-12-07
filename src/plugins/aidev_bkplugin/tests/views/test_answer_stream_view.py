import json
from threading import BoundedSemaphore
from types import SimpleNamespace

import pytest
from aidev_bkplugin.views import answer_stream as views
from django.test import RequestFactory
from django.urls import resolve

execution_sdk = pytest.importorskip("bk_plugin_framework.kit.execution")


@pytest.fixture
def record(mocker):
    mocker.patch.object(views, "answer_stream_capability", return_value=True)
    execution = execution_sdk.Execution(
        "trace",
        "version",
        execution_sdk.State.POLL,
        {
            "answer_stream": True,
            "agent_type": "chat",
            "node_execution_id": "node:version:1",
        },
        "sops",
    )
    mocker.patch.object(execution_sdk, "get_execution", return_value=execution)
    return execution


def request(app="sops", execution_id="node:version:1", verified=True):
    result = RequestFactory().get("/", {"node_execution_id": execution_id})
    result.app = SimpleNamespace(bk_app_code=app, verified=verified)
    return result


def test_history_route_stays_in_openapi(monkeypatch):
    monkeypatch.setenv("BK_APP_CONFIG_PATH", "tests.settings")
    match = resolve("/answer_history/trace/", urlconf="aidev_bkplugin.openapi.urls")
    assert match.func is views.answer_history
    assert match.kwargs == {"trace_id": "trace"}


@pytest.mark.parametrize("app,verified", [("other", True), ("sops", False), ("", True)])
def test_caller_denied_for_history(record, app, verified):
    assert views.answer_history(request(app, verified=verified), "trace").status_code == 404


def test_attempt_mismatch(record):
    response = views.output_stream(request(execution_id="node:next-version:1"), record)
    assert response.status_code == 409
    assert json.loads(response.content)["reason"] == "execution_mismatch"


def test_history_waits_for_terminal_state(record):
    response = views.answer_history(request(), "trace")
    assert response.status_code == 409
    assert json.loads(response.content)["reason"] == "not_ready"


def test_preview_connection_limit_releases_slot_on_disconnect(record, mocker):
    mocker.patch.object(views, "_stream_slots", BoundedSemaphore(1))
    mocker.patch.object(views, "replay_handler")
    mocker.patch.object(views, "stream_answer", side_effect=lambda *args: iter(["event: ready\n\n"]))

    first = views.output_stream(request(), record)
    assert next(iter(first.streaming_content)) == b"event: ready\n\n"
    overflow = views.output_stream(request(), record)
    assert b'"reason": "busy"' in b"".join(overflow.streaming_content)
    first.close()

    next_response = views.output_stream(request(), record)
    assert b"".join(next_response.streaming_content) == b"event: ready\n\n"
