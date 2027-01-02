import json
from contextlib import asynccontextmanager

import httpx
import pytest
from aidev_agent_adapter.api.bk_aidev import PlatformAPI
from aidev_agent_adapter.packages.turn_model import SESSION_MODEL
from aidev_agent_adapter.protocols.models import GenerationOptions
from aidev_agent_adapter.services.proxies import ModelRoute, model_proxy, serve_model_proxy
from aidev_agent_adapter.telemetry.otel import RelaySpanProcessor
from opentelemetry import context, trace
from opentelemetry.sdk.trace import TracerProvider

URL = "https://llm.example/v1"


@asynccontextmanager
async def proxy_client(settings, handler, *, fallback="backup", selected=None, parent=None, **kwargs):
    async with serve_model_proxy(URL + "/chat/completions", session_header=None) as (proxy, address):
        await proxy.client.aclose()
        proxy.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        if selected:
            parent = context.set_value(SESSION_MODEL, selected, parent)
        proxy.route = ModelRoute(
            settings,
            "primary",
            fallback_model=fallback,
            **kwargs,
            model_parent=(lambda _: parent) if parent is not None else None,
            extra_headers={"X-Model-Name": "primary"},
            token_provider=lambda: "current",
        )
        async with httpx.AsyncClient(base_url=address + "/", trust_env=False) as client:
            yield client


@pytest.mark.parametrize("temperature", [0.0, 0.9])
async def test_snapshot_overrides_engine_for_both_attempts(settings, temperature):
    requests = []

    def handler(request):
        if request.method == "GET":
            return catalog()
        requests.append(json.loads(request.content))
        return httpx.Response(500 if len(requests) == 1 else 200)

    options = GenerationOptions(temperature=temperature, max_tokens=10)
    async with proxy_client(settings, handler, generation_options=options) as client:
        response = await client.post(
            "chat/completions",
            json={"model": "primary", "temperature": 1, "max_tokens": 8192, "max_completion_tokens": 8192},
        )
    assert response.status_code == 200
    assert requests == [{"model": name, "temperature": temperature, "max_tokens": 10} for name in ("primary", "backup")]


def catalog(**properties):
    return httpx.Response(200, json={"data": [{"id": "backup", "property": properties}]})


@pytest.mark.parametrize("status", [500, 503])
async def test_same_turn_fallback_trace_and_no_sticky_override(settings, monkeypatch, status):
    provider = TracerProvider()
    relay = RelaySpanProcessor()
    provider.add_span_processor(relay)
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(model_proxy, "_TRACER", tracer)
    calls = []
    payload = {
        "model": "primary",
        "messages": [{"role": "user", "content": "private"}],
        "tools": [{"type": "function"}],
        "stream": True,
    }

    def handler(request):
        if request.method == "GET":
            assert str(request.url) == URL + "/models"
            assert "x-model-name" not in request.headers
            return catalog(support_tools=True)
        body = json.loads(request.content)
        model = request.headers["x-model-name"]
        assert body == {**payload, "model": model}
        assert request.headers["authorization"] == "Bearer current"
        calls.append((model, request.headers["traceparent"]))
        if len(calls) == 1:
            return httpx.Response(status, json={"error": {"message": "private"}})
        return httpx.Response(200, content=b"data: [DONE]\n\n", headers={"Content-Type": "text/event-stream"})

    with tracer.start_as_current_span("agent.execution", attributes={"aidev.engine_code": "openclaw"}) as span:
        async with proxy_client(settings, handler, parent=trace.set_span_in_context(span)) as client:
            for _ in range(2):
                result = await client.post("chat/completions", json=payload)
                assert result.status_code == 200 and result.content == b"data: [DONE]\n\n"
    assert [code for code, _ in calls] == ["primary", "backup", "primary"]
    records = relay.drain(20)
    chats = [s for s in records if s["name"] == "chat_model.generate"]
    attempts = [s for s in records if s["name"] == "adapter.model.request"]
    (switch,) = [s for s in records if s["name"] == "adapter.model.fallback"]
    assert len(chats) == 2
    assert all(c["parent_span_id"] == format(span.get_span_context().span_id, "016x") for c in chats)
    assert all(c["attributes"]["gen_ai.operation.name"] == "chat" for c in chats)
    assert all(c["attributes"]["gen_ai.request.model"] == "primary" for c in chats)
    assert all(c["attributes"]["gen_ai.response.status"] == "completed" for c in chats)
    assert switch["attributes"] == {"aidev.reason": f"http_{status}", "gen_ai.request.model": "backup"}
    assert attempts[0]["status"] == "ERROR" and attempts[1]["status"] != "ERROR"
    assert [s["attributes"]["http.response.status_code"] for s in attempts] == [status, 200, 200]
    assert [s["parent_span_id"] for s in attempts] == [chats[0]["span_id"], chats[0]["span_id"], chats[1]["span_id"]]
    assert [tp.split("-")[2] for _, tp in calls] == [s["span_id"] for s in attempts]
    assert "private" not in str(records)


@pytest.mark.parametrize(
    "status,error,switch",
    [
        (429, {"code": 42903}, True),
        (429, {"type": "provider_rate_limited", "reason": "queue_full"}, True),
        (429, {"type": "provider_rate_limited", "reason": "quota_exhausted"}, False),
        (429, {"code": 42901}, False),
        (429, {"code": 42902}, False),
        (429, {}, False),
        (503, {"type": "provider_quota_unavailable"}, False),
        (400, {}, False),
        (401, {}, False),
        (403, {}, False),
        (500, {}, True),
        (500, {"type": "provider_quota_unavailable"}, False),
        (500, {"code": 42901}, False),
        (502, {}, True),
        (504, {}, True),
    ],
)
async def test_only_eligible_failures_switch_once(settings, status, error, switch):
    seen = []

    def handler(request):
        if request.method == "GET":
            return catalog()
        seen.append(json.loads(request.content)["model"])
        return httpx.Response(status, json={"error": error}, headers={"Retry-After": "4"})

    async with proxy_client(settings, handler) as client:
        r = await client.post("chat/completions", json={"model": "primary"})
    assert seen == (["primary", "backup"] if switch else ["primary"])
    assert r.status_code == status and r.json() == {"error": error} and r.headers["retry-after"] == "4"


@pytest.mark.parametrize("fallback,selected", [(None, None), ("backup", "explicit"), ("primary", None)])
async def test_no_fallback_for_unbound_or_user_selection(settings, fallback, selected):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content)["model"])
        return httpx.Response(503)

    tracer = TracerProvider().get_tracer(__name__)
    with tracer.start_as_current_span("agent.execution") as span:
        parent = trace.set_span_in_context(span) if selected else None
        async with proxy_client(settings, handler, fallback=fallback, selected=selected, parent=parent) as client:
            assert (await client.post("chat/completions", json={"model": "backup"})).status_code == 403
            r = await client.post("chat/completions", json={"model": "primary", "fallback_model": "arbitrary"})
    assert seen == [selected or "primary"] and r.status_code == 503


@pytest.mark.parametrize(
    "payload",
    [
        {"tools": [{"type": "function"}]},
        {"messages": [{"role": "tool", "content": "result"}]},
        {"messages": [{"role": "user", "content": [{"type": "image_url"}]}]},
    ],
)
async def test_incompatible_backup_preserves_primary_error(settings, payload):
    def handler(request):
        if request.method == "GET":
            return catalog(support_tools=False, support_vision=False)
        assert json.loads(request.content)["model"] == "primary"
        return httpx.Response(503, text="overloaded")

    async with proxy_client(settings, handler) as client:
        r = await client.post("chat/completions", json={"model": "primary", **payload})
    assert r.status_code == 503 and r.text == "overloaded"


class TimeoutStream(httpx.AsyncByteStream):
    def __init__(self, first):
        self.first = first

    async def __aiter__(self):
        if self.first:
            yield self.first
        raise httpx.ReadTimeout("upstream stall")


@pytest.mark.parametrize("first", [None, b'data: {"content":"text"}\n\n', b'data: {"tool_calls":[]}\n\n'])
async def test_timeout_before_or_after_first_chunk(settings, monkeypatch, first):
    seen = []
    relay = RelaySpanProcessor()
    provider = TracerProvider()
    provider.add_span_processor(relay)
    monkeypatch.setattr(model_proxy, "_TRACER", provider.get_tracer("aidev_agent_adapter.model_proxy"))
    tracer = provider.get_tracer(__name__)

    def handler(request):
        if request.method == "GET":
            return catalog()
        seen.append(json.loads(request.content)["model"])
        if len(seen) == 1:
            return httpx.Response(200, stream=TimeoutStream(first))
        return httpx.Response(200, text="backup")

    with tracer.start_as_current_span("agent.execution", attributes={"aidev.engine_code": "openclaw"}) as span:
        async with proxy_client(settings, handler, parent=trace.set_span_in_context(span)) as client:
            if first:
                with pytest.raises(httpx.RemoteProtocolError):
                    await client.post("chat/completions", json={"model": "primary", "stream": True})
                assert seen == ["primary"]
            else:
                result = await client.post("chat/completions", json={"model": "primary", "stream": True})
                assert seen == ["primary", "backup"] and result.text == "backup"

    chats = [s for s in relay.drain(20) if s["name"] == "chat_model.generate"]
    assert len(chats) == 1
    if first:
        assert chats[0]["status"] == "ERROR"
        assert chats[0]["attributes"]["gen_ai.response.status"] == "failed"
        assert chats[0]["attributes"]["error.type"] == "ReadTimeout"
    else:
        assert chats[0]["status"] == "OK"
        assert chats[0]["attributes"]["gen_ai.response.status"] == "completed"


@pytest.mark.parametrize("generation,candidate,expected", [(7, "backup", 200), (7, None, 502), (8, "backup", 502)])
async def test_draft_override_only_on_failure_with_current_identity(
    settings, monkeypatch, generation, candidate, expected
):
    settings.version = "draft"
    settings.generation = 7
    settings.openclaw_model_provider = "bkaidev"
    requests = []

    async def info(self, app_code, version):
        assert self.settings.access_token.get_secret_value() == "current"
        requests.append((app_code, version))
        return {
            "code": settings.agent_code,
            "app_code": app_code,
            "allowed_access": True,
            "config_generation": generation,
            "model": {"llm_code": "primary", "fallback_model": candidate},
        }

    monkeypatch.setattr(PlatformAPI, "agent_info", info)

    def handler(request):
        if request.method == "GET":
            return catalog()
        if json.loads(request.content)["model"] == "primary":
            raise httpx.ConnectError("unavailable")
        return httpx.Response(200)

    async with proxy_client(settings, handler, fallback="stale" if candidate is None else None) as client:
        r = await client.post("chat/completions", json={"model": "primary"})
    assert requests == [(settings.agent_app_code, "draft")]
    assert r.status_code == expected


@pytest.mark.parametrize("status,payload", [(403, {}), (200, {"data": []}), (200, {"data": [{"id": "another"}]})])
async def test_missing_catalog_permission_keeps_primary_error(settings, status, payload):
    attempts = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(status, json=payload)
        attempts.append(json.loads(request.content)["model"])
        return httpx.Response(503, text="busy", headers={"Retry-After": "2"})

    async with proxy_client(settings, handler) as client:
        result = await client.post("chat/completions", json={"model": "primary"})
    assert attempts == ["primary"]
    assert result.status_code == 503 and result.text == "busy" and result.headers["retry-after"] == "2"


async def test_healthy_draft_no_extra_requests_and_revoked_access(settings, monkeypatch):
    settings.version = "draft"
    settings.generation = 7
    settings.openclaw_model_provider = "bkaidev"
    calls = []

    async def info(self, app_code, version):
        calls.append("info")
        return {"allowed_access": False}

    monkeypatch.setattr(PlatformAPI, "agent_info", info)

    def handler(request):
        assert request.method == "POST"
        calls.append("chat")
        return httpx.Response(200 if len(calls) == 1 else 503, text="original")

    async with proxy_client(settings, handler) as client:
        assert (await client.post("chat/completions", json={"model": "primary"})).status_code == 200
        assert calls == ["chat"]
        response = await client.post("chat/completions", json={"model": "primary"})
    assert calls == ["chat", "chat", "info"]
    assert response.status_code == 503 and response.text == "original"
