import json
from dataclasses import replace
from threading import BoundedSemaphore
from types import SimpleNamespace

import pytest
from aidev_agent.services.messages_handler.config import MessageHandlerConfig
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from django.urls import Resolver404, resolve

execution_sdk = pytest.importorskip("bk_plugin_framework.kit.execution")

from aidev_bkplugin.services.execution_preview import output_stream_capability  # noqa: E402
from aidev_bkplugin.views import output_stream as views  # noqa: E402

OPENAPI_URLCONF = "aidev_bkplugin.openapi.urls"
REASONING_PATH = "/agent/execution/trace/reasoning/"


@pytest.fixture(params=["output_stream_enabled", "answer_stream"])
def record(mocker, request):
    execution = execution_sdk.Execution(
        "trace",
        "version",
        execution_sdk.State.POLL,
        {
            request.param: True,
            "agent_type": "chat",
            "node_execution_id": "node:version:1",
        },
        "sops",
    )
    mocker.patch.object(execution_sdk, "get_execution", return_value=execution)
    return execution


def test_output_stream_capability_uses_new_setting_first(settings, mocker):
    mocker.patch.object(MessageHandlerConfig, "has_redis_config", return_value=True)
    settings.ENABLE_PLUGIN_ANSWER_STREAM = True
    assert output_stream_capability() == {"protocol": "agui-sse-v1", "output_key": "output"}

    settings.ENABLE_PLUGIN_EXECUTION_PREVIEW = False
    assert output_stream_capability() is None

    settings.ENABLE_PLUGIN_EXECUTION_PREVIEW = True
    settings.ENABLE_PLUGIN_ANSWER_STREAM = False
    assert output_stream_capability() == {"protocol": "agui-sse-v1", "output_key": "output"}


@pytest.fixture
def reasoning_route(monkeypatch, mocker):
    monkeypatch.setenv("BK_APP_CONFIG_PATH", "tests.settings")
    mocker.patch("aidev_bkplugin.openapi.views.output_stream_capability", return_value=True)
    return resolve(REASONING_PATH, urlconf=OPENAPI_URLCONF)


def _request(app="sops", execution_id="node:version:1", verified=True, method="GET"):
    result = RequestFactory().generic(method, f"{REASONING_PATH}?node_execution_id={execution_id}")
    result.user = AnonymousUser()
    result.app = SimpleNamespace(bk_app_code=app, verified=verified)
    result.otel_trace_id = "request-trace"
    return result


def test_reasoning_is_an_execution_detail_action(reasoning_route):
    assert reasoning_route.url_name == "plugin_execution-reasoning"
    assert reasoning_route.func.actions["get"] == "reasoning"
    assert reasoning_route.func.login_exempt is True
    assert reasoning_route.kwargs == {"trace_id": "trace"}


@pytest.mark.parametrize(
    "path", ["/agent/answer_history/trace/", "/agent/execution/trace/", "/agent/execution/invalid+trace/reasoning/"]
)
def test_unregistered_reasoning_urls_do_not_resolve(reasoning_route, path):
    with pytest.raises(Resolver404):
        resolve(path, urlconf=OPENAPI_URLCONF)


@pytest.mark.parametrize("app,verified", [("other", True), ("sops", False), ("", True)])
def test_caller_denied_for_reasoning(record, reasoning_route, app, verified):
    response = reasoning_route.func(_request(app, verified=verified), **reasoning_route.kwargs).render()
    assert response.status_code == 404
    assert json.loads(response.content)["error"]["data"]["reason"] == "not_found"


def test_stream_attempt_mismatch(record):
    response = views.output_stream(_request(execution_id="node:next-version:1"), record)
    assert response.status_code == 409
    assert json.loads(response.content)["reason"] == "execution_mismatch"


def test_reasoning_attempt_mismatch(record, reasoning_route):
    response = reasoning_route.func(_request(execution_id="node:next-version:1"), **reasoning_route.kwargs).render()
    assert response.status_code == 409
    assert json.loads(response.content)["error"]["data"]["reason"] == "execution_mismatch"


def test_reasoning_waits_for_terminal_state(record, reasoning_route):
    response = reasoning_route.func(_request(), **reasoning_route.kwargs).render()
    assert response.status_code == 409
    payload = json.loads(response.content)
    assert payload["error"]["data"]["reason"] == "not_ready"
    assert payload["trace_id"] == "request-trace"


def test_reasoning_uses_standard_success_response(record, reasoning_route, mocker):
    execution_sdk.get_execution.return_value = replace(
        record,
        state=execution_sdk.State.SUCCESS,
        storage={**record.storage, "session_code": "session", "turn_id": "turn"},
    )
    manager = mocker.patch("aidev_bkplugin.services.agent_session.SessionManager")
    manager.return_value.list_session_contents.return_value = []
    response = reasoning_route.func(_request(), **reasoning_route.kwargs).render()
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    assert json.loads(response.content) == {
        "result": True,
        "code": "success",
        "message": "ok",
        "data": {"messages": []},
        "trace_id": "request-trace",
    }
    manager.return_value.list_session_contents.assert_called_once_with("session")


def test_reasoning_renders_http_method_error(reasoning_route):
    response = reasoning_route.func(_request(method="POST"), **reasoning_route.kwargs).render()
    assert response.status_code == 405
    assert json.loads(response.content)["error"]["code"] == "405"


def test_preview_connection_limit_releases_slot_on_disconnect(record, mocker):
    mocker.patch.object(views, "_stream_slots", BoundedSemaphore(1))
    mocker.patch.object(views, "replay_handler")
    mocker.patch.object(views, "iter_output_stream", side_effect=lambda *args: iter(["event: ready\n\n"]))

    first = views.output_stream(_request(), record)
    assert next(iter(first.streaming_content)) == b"event: ready\n\n"
    overflow = views.output_stream(_request(), record)
    assert b'"reason": "busy"' in b"".join(overflow.streaming_content)
    first.close()

    next_response = views.output_stream(_request(), record)
    assert b"".join(next_response.streaming_content) == b"event: ready\n\n"
