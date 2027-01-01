import json
from dataclasses import replace
from pathlib import Path
from threading import BoundedSemaphore
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from django.urls import Resolver404, resolve

execution_sdk = pytest.importorskip("bk_plugin_framework.kit.execution")

from aidev_bkplugin.services.execution_preview import (  # noqa: E402
    END_EVENT,
    OutputStreamObserver,
)
from aidev_bkplugin.views import output_stream as views  # noqa: E402

OPENAPI_URLCONF = "aidev_bkplugin.openapi.urls"
REASONING_PATH = "/agent/execution/trace/reasoning/"


@pytest.fixture
def record(mocker):
    execution = execution_sdk.Execution(
        "trace",
        "version",
        execution_sdk.State.POLL,
        {
            "output_stream_enabled": True,
            "agent_type": "chat",
            "node_execution_id": "node:version:1",
        },
        "sops",
    )
    mocker.patch.object(execution_sdk, "get_execution", return_value=execution)
    return execution


def test_only_async_assistant_declares_preview_without_redis(monkeypatch):
    monkeypatch.setenv("MESSAGE_HANDLER_TYPE", "rabbitmq")
    monkeypatch.delenv("MESSAGE_REDIS_URL", raising=False)
    template = Path(__file__).resolve().parents[5] / "template/builtin/{{cookiecutter.project_name}}"
    monkeypatch.syspath_prepend(str(template))
    from bk_plugin.versions.assistant import CommonAgent, CommonAgentSSE

    sync, asynchronous = CommonAgent.dict(), CommonAgentSSE.dict()
    assert "output_stream" not in sync
    assert "node_execution_id" not in sync["context_inputs"]["properties"]
    assert "contentMediaType" not in sync["outputs"]["properties"]["output"]
    assert asynchronous["output_stream"] == {"protocol": "agui-sse-v1", "output_key": "output"}
    assert "node_execution_id" not in asynchronous["context_inputs"]["required"]
    assert "node_execution_id" in asynchronous["context_inputs"]["properties"]
    assert asynchronous["outputs"]["properties"]["output"]["contentMediaType"] == "text/markdown"


@pytest.fixture
def reasoning_route(monkeypatch):
    monkeypatch.setenv("BK_APP_CONFIG_PATH", "tests.settings")
    return resolve(REASONING_PATH, urlconf=OPENAPI_URLCONF)


def _request(app="sops", execution_id="node:version:1", verified=True, method="GET", query="", headers=None):
    suffix = f"&{query}" if query else ""
    result = RequestFactory().generic(
        method, f"{REASONING_PATH}?node_execution_id={execution_id}{suffix}", **(headers or {})
    )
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


def test_reasoning_uses_standard_success_response_without_stream_producer(record, reasoning_route, mocker):
    mocker.patch("aidev_agent.services.messages_handler.producer.ProducerOnlyRunner", object)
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


@pytest.mark.django_db(transaction=True)
def test_preview_connection_limit_releases_slot_on_disconnect(record, mocker):
    mocker.patch.object(views, "_stream_slots", BoundedSemaphore(1))
    observer = OutputStreamObserver(record.trace_id)
    observer._publish([{"type": "TEXT_MESSAGE_CONTENT", "delta": "你好"}, {"type": END_EVENT, "reason": "completed"}])

    first = views.output_stream(_request(), record)
    assert next(iter(first.streaming_content)).startswith(b"event: ready\n")
    overflow = views.output_stream(_request(), record)
    assert b'"reason": "busy"' in b"".join(overflow.streaming_content)
    first.close()

    next_response = views.output_stream(_request(), record)
    body = b"".join(next_response.streaming_content).decode()
    assert 'id: 1\nevent: agui\ndata: {"type": "TEXT_MESSAGE_CONTENT", "delta": "你好"}' in body
    assert 'event: end\ndata: {"reason": "completed"}' in body


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "query,header,expected",
    [("1", None, [2, 3]), (None, "1", [2, 3]), ("1", "2", [3]), ("1", "invalid", [2, 3])],
)
def test_stream_supports_after_sequence_and_last_event_id_resume(record, query, header, expected):
    observer = OutputStreamObserver(record.trace_id)
    observer._publish([{"type": "TEXT_MESSAGE_CONTENT", "delta": "一"}])
    observer._publish([{"type": "TEXT_MESSAGE_CONTENT", "delta": "二"}])
    observer._publish([{"type": "TEXT_MESSAGE_CONTENT", "delta": "三"}])
    observer._publish([{"type": END_EVENT, "reason": "completed"}])

    request = _request(
        query=f"after_sequence={query}" if query else "",
        headers={"HTTP_LAST_EVENT_ID": header} if header else {},
    )
    body = b"".join(views.output_stream(request, record).streaming_content).decode()
    assert 'event: ready\ndata: {"output_key": "output", "resumed": true}' in body
    assert [line for line in body.splitlines() if line.startswith("id: ")] == [f"id: {seq}" for seq in expected]
    assert 'event: agui\ndata: {"type": "TEXT_MESSAGE_CONTENT", "delta": "三"}' in body


def test_reasoning_propagates_tenant_id_to_session_manager(record, reasoning_route, mocker):
    execution_sdk.get_execution.return_value = replace(
        record,
        state=execution_sdk.State.SUCCESS,
        storage={
            **record.storage,
            "session_code": "session",
            "turn_id": "turn",
            "plugin_username": "alice",
            "preview_tenant": {"id": "tenant-a", "source": "header"},
        },
    )
    rm_cls = mocker.patch("aidev_bkplugin.openapi.views.PluginResourceManager")
    manager = mocker.patch("aidev_bkplugin.services.agent_session.SessionManager")
    manager.return_value.list_session_contents.return_value = []

    req = _request(headers={"HTTP_X_BK_TENANT_ID": "tenant-a"})
    response = reasoning_route.func(req, **reasoning_route.kwargs).render()
    assert response.status_code == 200
    rm_cls.assert_called_once_with(username="", tenant_id="tenant-a")
    manager.assert_called_once_with("alice", resource_manager=rm_cls.return_value)


@pytest.mark.parametrize("other_tenant", ["", "tenant-b"])
def test_both_preview_endpoints_check_original_tenant(record, reasoning_route, mocker, other_tenant):
    from aidev_agent.utils.local import request_local_injection
    from aidev_bkplugin.services.execution_preview import current_preview_tenant

    original = _request()
    original.app.tenant_id = "tenant-a"
    with request_local_injection({"request": original}):
        tenant = current_preview_tenant()
    assert tenant == {"id": "tenant-a", "source": "identity"}
    bound = replace(
        record,
        state=execution_sdk.State.SUCCESS,
        storage={
            **record.storage,
            "session_code": "session",
            "turn_id": "turn",
            "preview_tenant": tenant,
        },
    )
    execution_sdk.get_execution.return_value = bound
    manager = mocker.patch("aidev_bkplugin.services.agent_session.SessionManager")
    req = _request(headers={"HTTP_X_BK_TENANT_ID": "tenant-a"})
    req.app.tenant_id = other_tenant
    assert views.output_stream(req, bound).status_code == 404
    assert reasoning_route.func(req, **reasoning_route.kwargs).status_code == 404
    manager.assert_not_called()


def test_reasoning_cache_is_scoped_by_tenant_and_excludes_empty_results(record, reasoning_route, mocker):
    manager = mocker.patch("aidev_bkplugin.services.agent_session.SessionManager")
    mocker.patch("aidev_bkplugin.openapi.views.PluginResourceManager")
    history = manager.return_value.list_session_contents
    prop = {"turn_id": "cached", "extra": {"plugin_execution_id": record.trace_id}}
    history.side_effect = [[], *[[{"property": prop, "role": "reasoning", "content": [text]}] for text in ["a", "b"]]]
    for tenant, text in [("a", ""), ("a", "a"), ("a", "a"), ("b", "b")]:
        execution_sdk.get_execution.return_value = replace(
            record,
            state=execution_sdk.State.SUCCESS,
            storage={
                **record.storage,
                "session_code": "session",
                "turn_id": "cached",
                "preview_tenant": {"id": tenant, "source": "identity"},
            },
        )
        req = _request()
        req.app.tenant_id = tenant
        response = reasoning_route.func(req, **reasoning_route.kwargs).render()
        messages = json.loads(response.content)["data"]["messages"]
        assert (messages[0]["content"][0] if messages else "") == text
    assert history.call_count == 3
