import asyncio
import json
import stat
import time

import httpx
import pytest
from aidev_agent_adapter.packages.framework_prompt import prompt_context
from aidev_agent_adapter.runtimes.openclaw.acp import OpenClawACP
from aidev_agent_adapter.runtimes.openclaw.runner import _configure_proxy_profile, _rewrite_openclaw_mcp_urls
from aidev_agent_adapter.runtimes.opencode.acp import OpenCodeACP
from aidev_agent_adapter.services.config_sync import Snapshot
from aidev_agent_adapter.services.proxies import (
    DEFAULT_SESSION_HEADER,
    CredentialStore,
    ModelRoute,
    PlatformModelProxy,
    model_proxy,
    serve_mcp_routes,
    serve_model_proxy,
)
from aidev_agent_adapter.telemetry.turn_context import TurnTelemetryState, attach_turn_telemetry
from aiohttp import web
from aiohttp.test_utils import TestServer
from opentelemetry import context, trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator


async def test_common_model_proxy_forwards_openai_request_with_trace_and_credentials(settings):
    captured = {}

    def upstream(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        captured["url"] = str(request.url)
        return httpx.Response(200, json={"id": "cmpl-1", "choices": []})

    provider = TracerProvider()
    tracer = provider.get_tracer(__name__)
    async with serve_model_proxy("https://llm.example/v1/chat/completions") as (proxy, base_url):
        assert isinstance(proxy, PlatformModelProxy)
        await proxy.client.aclose()
        proxy.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        with tracer.start_as_current_span("turn.common"):
            parent_ctx = trace.set_span_in_context(trace.get_current_span())
            proxy.route = ModelRoute(
                settings=settings, model="demo-model", trace_parent=lambda sid: parent_ctx if sid == "s1" else None
            )
            async with httpx.AsyncClient() as client:
                resp = await client.post(
                    f"{base_url}/chat/completions",
                    json={"model": "demo-model", "messages": [{"role": "user", "content": "hi"}]},
                    headers={DEFAULT_SESSION_HEADER: "s1"},
                )
    assert resp.status_code == 200
    assert "traceparent" in captured["headers"]
    assert captured["headers"]["authorization"] == f"Bearer {settings.access_token.get_secret_value()}"


@pytest.mark.parametrize(
    ("messages", "matched"),
    [
        ([{"role": "system", "content": "Framework\nNew greeting\nTools"}], True),
        ([{"role": "developer", "content": [{"type": "text", "text": "New greeting"}]}], True),
        (
            [
                {"role": "system", "content": "Old greeting"},
                {"role": "assistant", "content": "New greeting"},
                {"role": "user", "content": "New greeting"},
            ],
            False,
        ),
        ([{"role": "system", "content": [{"type": "image", "text": "New greeting"}]}], False),
        ([], False),
    ],
)
async def test_model_request_verifies_current_system_prompt_without_exporting_text(settings, messages, matched):
    tracer = TracerProvider().get_tracer(__name__)
    forwarded = []

    def upstream(request):
        forwarded.append(json.loads(request.content)["messages"])
        return httpx.Response(200, json={})

    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions") as (proxy, url),
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client,
        httpx.AsyncClient() as caller,
    ):
        proxy.client = client
        with tracer.start_as_current_span("agent.run") as span:
            parent = trace.set_span_in_context(span)
            proxy.route = ModelRoute(settings, "demo", trace_parent=lambda _: parent, expected_prompt="New greeting")
            assert "New greeting" not in repr(proxy.route)
            response = await caller.post(f"{url}/chat/completions", json={"model": "demo", "messages": messages})
            assert response.status_code == 200
            assert dict(span.attributes) == {"aidev.config.prompt_matched": matched}
        assert forwarded == [messages]


async def test_common_mcp_proxy_injects_headers_without_leaking_to_engine():
    captured = {}

    def upstream(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        return httpx.Response(200, content=b'{"ok":true}', headers={"Content-Type": "application/json"})

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client,
        serve_mcp_routes(
            {"docs": {"url": "https://mcp.example/v1", "headers": {"Authorization": "Bearer secret-tok"}}},
            client,
        ) as urls,
        httpx.AsyncClient() as caller,
    ):
        resp = await caller.post(urls["docs"], json={"method": "tools/list"})
    assert resp.status_code == 200
    assert captured["headers"]["authorization"] == "Bearer secret-tok"


async def test_credential_store_and_proxies_hot_rotate_without_restart(settings):
    store = CredentialStore("tok-v1", version=1)
    assert not store.update("stale-tok", version=1)
    assert not store.update("bad\ntok", version=2)
    assert store.token == "tok-v1"

    model_seen: list[dict] = []

    def model_upstream(request: httpx.Request) -> httpx.Response:
        model_seen.append({"headers": dict(request.headers), "body": json.loads(request.content)})
        return httpx.Response(200, json={"id": "cmpl-1", "choices": []})

    mcp_seen: list[dict] = []

    def mcp_upstream(request: httpx.Request) -> httpx.Response:
        mcp_seen.append(dict(request.headers))
        return httpx.Response(200, content=b'{"ok":true}', headers={"Content-Type": "application/json"})

    settings.openclaw_model_provider = "bkaidev"
    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, model_url),
        httpx.AsyncClient(transport=httpx.MockTransport(mcp_upstream)) as mcp_client,
        serve_mcp_routes(
            {"docs": {"url": "https://mcp.example/v1", "headers": {"X-Bkapi-Authorization": "placeholder"}}},
            mcp_client,
            token_provider=store,
        ) as mcp_urls,
        httpx.AsyncClient() as caller,
    ):
        await proxy.client.aclose()
        proxy.client = httpx.AsyncClient(transport=httpx.MockTransport(model_upstream))
        proxy.route = ModelRoute(
            settings=settings,
            model="aidev-chat-fast",
            token_provider=store,
            extra_headers={"X-Model-Name": "aidev-chat-fast"},
        )
        incoming_tp = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
        r1 = await caller.post(
            f"{model_url}/chat/completions",
            json={"model": "bkaidev/aidev-chat-fast", "messages": []},
            headers={"traceparent": incoming_tp},
        )
        m1 = await caller.post(mcp_urls["docs"], json={"method": "tools/list"})
        assert r1.status_code == 200 and m1.status_code == 200

        # 模拟 WSS credential.refresh 零重启热刷新
        assert store.update("tok-v2", version=2)
        r2 = await caller.post(
            f"{model_url}/chat/completions",
            json={"model": "aidev-chat-fast", "messages": []},
            headers={"traceparent": incoming_tp},
        )
        m2 = await caller.post(mcp_urls["docs"], json={"method": "tools/list"})
        assert r2.status_code == 200 and m2.status_code == 200

    assert model_seen[0]["body"]["model"] == "aidev-chat-fast"
    assert model_seen[0]["headers"]["x-model-name"] == "aidev-chat-fast"
    assert model_seen[0]["headers"]["traceparent"] == incoming_tp
    assert model_seen[0]["headers"]["authorization"] == "Bearer tok-v1"
    assert model_seen[1]["headers"]["authorization"] == "Bearer tok-v2"
    assert json.loads(model_seen[1]["headers"]["x-bkapi-authorization"])["access_token"] == "tok-v2"
    assert json.loads(mcp_seen[0]["x-bkapi-authorization"]) == {"access_token": "tok-v1"}
    assert json.loads(mcp_seen[1]["x-bkapi-authorization"]) == {"access_token": "tok-v2"}


def test_rewrite_openclaw_mcp_urls_atomically_replaces_existing_configs(tmp_path):
    openclaw_json = tmp_path / "openclaw.json"
    mcp_json = tmp_path / "mcp.json"
    openclaw_json.write_text(
        json.dumps(
            {"mcp": {"servers": {"docs": {"url": "https://mcp.example/sse", "headers": {"Authorization": "x"}}}}}
        ),
        encoding="utf-8",
    )
    mcp_json.write_text(
        json.dumps({"mcpServers": {"docs": {"url": "https://mcp.example/sse", "headers": {"Authorization": "x"}}}}),
        encoding="utf-8",
    )
    snapshot = Snapshot(path=tmp_path, revision="rev-1", engine="openclaw")
    _rewrite_openclaw_mcp_urls(snapshot, {"docs": "http://127.0.0.1:41234/secret-path"})

    rewritten_openclaw = json.loads(openclaw_json.read_text(encoding="utf-8"))
    rewritten_mcp = json.loads(mcp_json.read_text(encoding="utf-8"))
    assert rewritten_openclaw["mcp"]["servers"]["docs"] == {"url": "http://127.0.0.1:41234/secret-path"}
    assert rewritten_mcp["mcpServers"]["docs"] == {"url": "http://127.0.0.1:41234/secret-path"}
    assert stat.S_IMODE(openclaw_json.stat().st_mode) == 0o600
    assert stat.S_IMODE(mcp_json.stat().st_mode) == 0o600


@pytest.mark.parametrize("skills", [{}, {"workshop": {"autonomous": {"mode": "auto", "channelNotices": True}}}])
def test_openclaw_platform_proxy_disables_only_autonomous_workshop(settings, skills):
    settings.openclaw_model_provider = "bkaidev"
    settings.native_config = {
        "models": {"providers": {"bkaidev": {}}},
        "skills": {**skills, "entries": {"demo": {"enabled": True}}},
    }
    _configure_proxy_profile(settings, "http://127.0.0.1:18791/v1")
    configured = settings.native_config["skills"]
    assert configured["workshop"]["autonomous"]["mode"] == "off"
    assert configured["entries"]["demo"]["enabled"] is True
    if skills:
        assert configured["workshop"]["autonomous"]["channelNotices"] is True


@pytest.mark.parametrize("upstream_status", [200, 401, 403])
async def test_openclaw_idle_call_does_not_impersonate_provider_auth_failure(settings, upstream_status):
    runtime = OpenClawACP()
    tracer = TracerProvider().get_tracer(__name__)
    calls = []

    def upstream(request):
        calls.append(request.url)
        return httpx.Response(upstream_status, json={})

    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, url),
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client,
        httpx.AsyncClient() as caller,
    ):
        proxy.client = client
        proxy.route = ModelRoute(settings=settings, model="demo", model_parent=runtime.model_parent)
        endpoint = f"{url}/chat/completions"
        idle = await caller.post(endpoint, json={"model": "demo"})
        assert idle.status_code == 400
        assert not calls
        with tracer.start_as_current_span("turn"), runtime.turn("session"):
            response = await caller.post(endpoint, json={"model": "demo"})
        assert response.status_code == upstream_status
        assert len(calls) == 1


async def test_openclaw_concurrent_proxy_only_propagates_verified_turns(settings):
    settings.engine = "openclaw"
    runtime = OpenClawACP()
    tracer = TracerProvider().get_tracer(__name__)
    seen = []

    def upstream(request):
        seen.append(request.headers.get("traceparent"))
        return httpx.Response(200, json={})

    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, url),
        httpx.AsyncClient() as caller,
    ):
        await proxy.client.aclose()
        proxy.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        proxy.route = ModelRoute(settings=settings, model="demo", model_parent=runtime.model_parent)

        async def invoke(headers):
            res = await caller.post(f"{url}/chat/completions", json={"model": "demo"}, headers=headers)
            return res.status_code

        assert await invoke({}) == 400
        a, b = {}, {}
        with tracer.start_as_current_span("a", context=Context()), runtime.turn("a"):
            TraceContextTextMapPropagator().inject(a)
            assert await invoke({}) == 200
            with tracer.start_as_current_span("b", context=Context()), runtime.turn("b"):
                TraceContextTextMapPropagator().inject(b)
                assert runtime.trace_parent("") is None
                for headers in (a, b, a, b):
                    assert await invoke(headers) == 200
                for invalid in ({}, {"traceparent": "00-" + "f" * 32 + "-" + "e" * 16 + "-01"}):
                    assert await invoke(invalid) == 400
        assert seen == [
            a["traceparent"],
            a["traceparent"],
            b["traceparent"],
            a["traceparent"],
            b["traceparent"],
        ]
        assert await invoke(a) == 400


async def test_openclaw_session_model_is_private_to_each_turn(adapter, monkeypatch):
    runtime = OpenClawACP()
    adapter.settings.openclaw_model_provider = "platform"
    tracer = TracerProvider().get_tracer(__name__)
    seen = []
    running = {}
    ready = asyncio.Event()
    done = asyncio.Event()

    def upstream(request):
        seen.append((json.loads(request.content)["model"], request.headers["X-Model-Name"]))
        return httpx.Response(200, json={})

    async def execute(run_id, thread_id, text, *, images=None):
        with tracer.start_as_current_span(run_id), runtime.turn(thread_id):
            headers = {}
            TraceContextTextMapPropagator().inject(headers)
            running[run_id] = headers
            if len(running) == 2:
                ready.set()
            await done.wait()

    monkeypatch.setattr(adapter, "_run_locked", execute)
    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, url),
        httpx.AsyncClient() as caller,
    ):
        await proxy.client.aclose()
        proxy.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        proxy.route = ModelRoute(
            settings=adapter.settings,
            model="default",
            model_parent=runtime.model_parent,
            extra_headers={"X-Model-Name": "default"},
        )
        for name, model in (("first", "selected"), ("second", None)):
            await adapter.submit(name, name, "hello", session_model=model)
        try:
            await asyncio.wait_for(ready.wait(), 3)
            for key in ("first", "second", "first"):
                response = await caller.post(f"{url}/chat/completions", json={"model": "default"}, headers=running[key])
                assert response.status_code == 200
            for model, headers, status in (("default", {}, 400), ("selected", running["first"], 403)):
                response = await caller.post(f"{url}/chat/completions", json={"model": model}, headers=headers)
                assert response.status_code == status
            assert seen == [("selected", "selected"), ("default", "default"), ("selected", "selected")]
            with pytest.raises(ValueError):
                await adapter.submit("first", "first", "hello", session_model="changed")
            with pytest.raises(ValueError):
                await adapter.submit("unsafe", "first", "hello", session_model="a\nb")
        finally:
            done.set()
            await asyncio.gather(*adapter._tasks.values())


async def test_model_proxy_uses_bound_directory_only(adapter, tmp_path):
    adapter.settings.mounted_storage = True
    captured = []

    def upstream(request):
        captured.append(json.loads(request.content)["messages"])
        return httpx.Response(200, json={})

    tracer = TracerProvider().get_tracer(__name__)
    history = [
        {"role": "assistant", "content": "prior"},
        {"role": "user", "content": [{"type": "text", "text": "{session_dir}"}]},
    ]
    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions") as (proxy, url),
        httpx.AsyncClient() as caller,
    ):
        await proxy.client.aclose()
        proxy.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        with tracer.start_as_current_span("turn"):
            parents = {sid: prompt_context(adapter.settings, adapter.snapshot, tmp_path / sid) for sid in ("a", "b")}
            proxy.route = ModelRoute(adapter.settings, "demo", trace_parent=parents.get)
            for sid in ("a", "b", "unknown"):
                response = await caller.post(
                    f"{url}/chat/completions",
                    json={"model": "demo", "messages": history},
                    headers={DEFAULT_SESSION_HEADER: sid},
                )
                assert response.status_code == (403 if sid == "unknown" else 200)
    assert captured == [
        [{"role": "system", "content": f"当前会话文件目录为 {tmp_path / sid}。"}, *history] for sid in ("a", "b")
    ]


@pytest.mark.parametrize(
    "headers", [{DEFAULT_SESSION_HEADER: "expired"}, {"traceparent": "00-" + "1" * 32 + "-" + "2" * 16 + "-01"}]
)
async def test_stale_hint_cannot_borrow_current_directory(adapter, tmp_path, headers):
    adapter.settings.mounted_storage = True
    captured = []

    def upstream(request):
        captured.append(json.loads(request.content)["messages"])
        return httpx.Response(200, json={})

    history = [{"role": "user", "content": "hi"}]
    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, url),
        httpx.AsyncClient() as caller,
    ):
        await proxy.client.aclose()
        proxy.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        with TracerProvider().get_tracer(__name__).start_as_current_span("turn"):
            parent = prompt_context(adapter.settings, adapter.snapshot, tmp_path)
            proxy.route = ModelRoute(adapter.settings, "demo", model_parent=lambda _: parent)
            response = await caller.post(
                f"{url}/chat/completions", json={"model": "demo", "messages": history}, headers=headers
            )
            assert response.status_code == 400
    assert captured == []


@pytest.mark.parametrize("engine", ["openclaw", "opencode", "pi"])
async def test_first_bound_proxy_ingress_precedes_generation(settings, engine, monkeypatch):
    settings.engine = engine
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(trace, "get_tracer", lambda *args, **kwargs: tracer)
    calls = {}

    def upstream(request):
        trace_id = int(request.headers["traceparent"].split("-")[1], 16)
        calls.setdefault(trace_id, []).append(time.time_ns())
        return httpx.Response(200, json={"choices": []})

    runtime = OpenCodeACP() if engine == "opencode" else OpenClawACP()
    states = [TurnTelemetryState(engine=engine) for _ in range(2)]
    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, url),
        httpx.AsyncClient() as client,
    ):
        await proxy.client.aclose()
        proxy.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        parents = {}
        proxy.route = ModelRoute(
            settings=settings,
            model="demo",
            model_parent=runtime.model_parent if engine != "pi" else None,
            trace_parent=runtime.trace_parent if engine != "pi" else lambda sid: parents.get(sid),
        )

        async def run(idx):
            state = states[idx]
            token = context.attach(attach_turn_telemetry(state, Context()))
            try:
                with tracer.start_as_current_span(str(idx)) as parent, runtime.turn(str(idx)):
                    headers = {}
                    TraceContextTextMapPropagator().inject(headers)
                    parents[""] = runtime.trace_parent(str(idx))
                    if engine == "opencode":
                        headers["X-Opencode-Session-Id"] = str(idx)
                    state.mark_prompt_dispatch()
                    state.observe_model_request(parents[""], 1)
                    for _ in range(2):
                        response = await client.post(f"{url}/chat/completions", headers=headers, json={"model": "demo"})
                        assert response.status_code == 200
            finally:
                context.detach(token)
            return parent.get_span_context()

        if engine != "pi":
            contexts = await asyncio.gather(run(0), run(1))
        else:
            contexts = [await run(0)]
    phases = [s for s in exporter.get_finished_spans() if s.name.endswith(".prompt_to_first_model_request")]
    assert len(phases) == len(contexts)
    assert {s.parent.span_id for s in phases} == {ctx.span_id for ctx in contexts}
    protocol = "rpc" if engine == "pi" else "acp"
    for phase in phases:
        arrivals = calls[phase.context.trace_id]
        assert len(arrivals) == 2
        assert phase.name == f"{engine}.{protocol}.prompt_to_first_model_request"
        assert phase.start_time <= phase.end_time <= arrivals[0]
        assert not phase.attributes


@pytest.mark.parametrize("mismatch", ["trace", "engine"])
async def test_proxy_ignores_unbound_or_wrong_engine(settings, monkeypatch, mismatch):
    settings.engine = "openclaw"
    runtime = OpenClawACP()
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)
    state = TurnTelemetryState(engine="pi" if mismatch == "engine" else "openclaw")
    headers = {"traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01"} if mismatch == "trace" else {}
    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, url),
        httpx.AsyncClient() as client,
    ):
        await proxy.client.aclose()
        proxy.client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"choices": []}))
        )
        proxy.route = ModelRoute(settings=settings, model="demo", model_parent=runtime.model_parent)
        token = context.attach(attach_turn_telemetry(state, Context()))
        try:
            with trace.get_tracer(__name__).start_as_current_span("parent"), runtime.turn("active"):
                state.mark_prompt_dispatch()
                response = await client.post(f"{url}/chat/completions", headers=headers, json={"model": "demo"})
                assert response.status_code == (400 if mismatch == "trace" else 200)
                assert not any(s.name.endswith(".prompt_to_first_model_request") for s in exporter.get_finished_spans())
                # 未归属请求不能消耗本轮计时。
                state.observe_model_request(context.get_current(), time.time_ns())
                assert (
                    len([s for s in exporter.get_finished_spans() if s.name.endswith(".prompt_to_first_model_request")])
                    == 1
                )
        finally:
            context.detach(token)


@pytest.fixture
def stop_tracing(monkeypatch):
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(model_proxy, "_TRACER", tracer)
    return tracer, exporter


@pytest.mark.parametrize(("stop", "embedded"), [(True, False), (False, False), (True, True)])
async def test_downstream_disconnect_scoped_to_user_stop(settings, stop_tracing, stop, embedded):
    app, release, calls = _stream_until_disconnect(embedded)
    tracer, exporter = stop_tracing
    state = TurnTelemetryState(engine="pi")
    async with TestServer(app) as upstream, serve_model_proxy(str(upstream.make_url("/"))) as (proxy, url):
        with tracer.start_as_current_span("turn") as parent:
            ctx = attach_turn_telemetry(state, trace.set_span_in_context(parent))
            proxy.route = ModelRoute(
                settings=settings, model="primary", fallback_model="backup", trace_parent=lambda _: ctx
            )
            async with (
                httpx.AsyncClient(trust_env=False) as client,
                client.stream("POST", url + "/chat/completions", json={"model": "primary", "stream": True}) as response,
            ):
                assert response.status_code == 200
                assert await anext(response.aiter_bytes())
                state.user_stop_requested = stop
            release.set()
            async with asyncio.timeout(3):
                while proxy.route.pending:
                    await asyncio.sleep(0.01)
    spans = [s for s in exporter.get_finished_spans() if s.name != "turn"]
    assert len(calls) == 1
    _assert_disconnect_spans(spans, stop, embedded)


def _stream_until_disconnect(embedded):
    release = asyncio.Event()
    calls = []

    async def stream(request):
        calls.append(1)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(b'data: {"error":{"type":"bad_request"}}\n\n' if embedded else b'data: {"choices":[]}\n\n')
        await release.wait()
        await response.write(b'data: {"choices":[]}\n\n' * 100)
        return response

    app = web.Application()
    app.router.add_post("/", stream)
    return app, release, calls


def _assert_disconnect_spans(spans, stop, embedded):
    assert len(spans) == 2
    for span in spans:
        if stop and not embedded:
            assert span.attributes["gen_ai.response.status"] == "cancelled"
            assert "error.type" not in span.attributes
            assert span.status.status_code != trace.StatusCode.ERROR
        else:
            assert span.status.status_code == trace.StatusCode.ERROR
    attempt, logical = spans
    assert attempt.name == "adapter.model.request"
    if embedded:
        assert attempt.status.description == "bad_request"
        assert logical.attributes["error.type"] == "bad_request"
        assert logical.attributes["gen_ai.response.status"] == "failed"
    elif not stop:
        assert attempt.status.description == "client_disconnected"
        assert logical.attributes["gen_ai.response.status"] == "failed"


@pytest.mark.parametrize("status", [200, 403])
async def test_stop_during_response_prepare(settings, monkeypatch, stop_tracing, status):
    tracer, exporter = stop_tracing
    state = TurnTelemetryState(engine="pi")
    state.user_stop_requested = True
    app, prepared = _disconnect_on_prepare(monkeypatch, status)
    async with (
        TestServer(app) as upstream,
        serve_model_proxy(str(upstream.make_url("/"))) as (proxy, url),
        httpx.AsyncClient(trust_env=False) as client,
    ):
        with tracer.start_as_current_span("turn") as parent:
            ctx = attach_turn_telemetry(state, trace.set_span_in_context(parent))
            proxy.route = ModelRoute(
                settings=settings, model="primary", fallback_model="backup", trace_parent=lambda _: ctx
            )
            with pytest.raises(httpx.TransportError):
                await client.post(url + "/chat/completions", json={"model": "primary", "stream": True})
            async with asyncio.timeout(3):
                while proxy.route.pending:
                    await asyncio.sleep(0.01)
    assert prepared == [status]
    attempt, logical = [s for s in exporter.get_finished_spans() if s.name != "turn"]
    _assert_prepare_spans(attempt, logical, status)


def _disconnect_on_prepare(monkeypatch, status):
    prepared = []

    async def upstream_handler(request):
        return web.Response(status=status, body=b"partial")

    async def disconnect(request, response):
        # 在 aiohttp 写响应头之前关闭真实下游连接。
        request.transport.abort()

    original_prepare = web.StreamResponse.prepare

    async def observe_prepare(response, request):
        try:
            return await original_prepare(response, request)
        except ConnectionError:
            prepared.append(response.status)
            raise

    monkeypatch.setattr(web.StreamResponse, "prepare", observe_prepare)
    app = web.Application()
    app.router.add_post("/", upstream_handler)
    # 使用生产 AppRunner。TestServer 默认在客户端断开时直接取消请求任务。
    original_app = model_proxy.proxy_application

    def app_with_disconnect(proxy):
        downstream = original_app(proxy)
        downstream.on_response_prepare.append(disconnect)
        return downstream

    monkeypatch.setattr(model_proxy, "proxy_application", app_with_disconnect)
    return app, prepared


def _assert_prepare_spans(attempt, logical, status):
    for span in (attempt, logical):
        assert span.attributes["http.response.status_code"] == status
        if status == 200:
            assert span.attributes["gen_ai.response.status"] == "cancelled"
            assert span.status.status_code != trace.StatusCode.ERROR
            assert "error.type" not in span.attributes
        else:
            assert span.status.status_code == trace.StatusCode.ERROR
    if status == 403:
        assert attempt.status.description == "HTTP 403"
        assert logical.attributes["error.type"] == "HTTP_403"
        assert logical.attributes["gen_ai.response.status"] == "failed"


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("during_catalog", [False, True])
async def test_stop_prevents_fallback_only_in_current_turn(settings, status, during_catalog):
    calls = []
    state = TurnTelemetryState(engine="pi")

    app = _fallback_app(status, during_catalog, calls, lambda: state)
    tracer = TracerProvider().get_tracer(__name__)
    async with (
        TestServer(app) as upstream,
        serve_model_proxy(str(upstream.make_url("/chat/completions"))) as (proxy, url),
        httpx.AsyncClient(trust_env=False) as client,
    ):
        proxy.route = ModelRoute(
            settings=settings, model="primary", fallback_model="backup", trace_parent=lambda _: ctx
        )
        for turn in range(2):
            with tracer.start_as_current_span("turn") as parent:
                state = TurnTelemetryState(engine="pi")
                ctx = attach_turn_telemetry(state, trace.set_span_in_context(parent))
                response = await client.post(url + "/chat/completions", json={"model": "primary"})
                assert response.status_code == (status if turn == 0 else 200)
    assert calls == ["primary"] + (["catalog"] if during_catalog else []) + ["primary", "catalog", "backup"]


def _fallback_app(status, during_catalog, calls, current_state):
    async def chat(request):
        model = (await request.json())["model"]
        calls.append(model)
        if model == "backup":
            return web.json_response({"choices": []})
        if not during_catalog and len(calls) == 1:
            current_state().user_stop_requested = True
        return web.json_response({"error": {"code": "42903"}}, status=status)

    async def models(request):
        calls.append("catalog")
        if during_catalog and len(calls) == 2:
            current_state().user_stop_requested = True
        return web.json_response({"data": [{"id": "backup"}]})

    app = web.Application()
    app.router.add_post("/chat/completions", chat)
    app.router.add_get("/models", models)
    return app


async def test_stop_does_not_retry_first_byte_timeout(settings):
    state = TurnTelemetryState(engine="pi")
    release = asyncio.Event()
    paths = []

    async def slow(request):
        paths.append(request.path)
        state.user_stop_requested = True
        await release.wait()
        return web.json_response({})

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", slow)
    tracer = TracerProvider().get_tracer(__name__)
    async with (
        TestServer(app) as upstream,
        serve_model_proxy(str(upstream.make_url("/chat/completions"))) as (proxy, url),
        httpx.AsyncClient(trust_env=False) as client,
    ):
        proxy.client.timeout = httpx.Timeout(5, read=0.2)
        with tracer.start_as_current_span("turn") as parent:
            ctx = attach_turn_telemetry(state, trace.set_span_in_context(parent))
            proxy.route = ModelRoute(
                settings=settings, model="primary", fallback_model="backup", trace_parent=lambda _: ctx
            )
            try:
                response = await client.post(url + "/chat/completions", json={"model": "primary"})
            finally:
                release.set()
    assert response.status_code == 502
    assert paths == ["/chat/completions"]


async def test_concurrent_mcp_routes_keep_credentials_separate():
    seen = []

    async def upstream(request):
        await asyncio.sleep(0)
        seen.append((request.url.path, request.headers["authorization"]))
        return httpx.Response(200, json={"ok": True})

    def route(identity):
        return {"docs": {"url": "https://mcp.example/" + identity, "headers": {"Authorization": identity}}}

    active = True
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client,
        serve_mcp_routes(route("first"), client, is_active=lambda: active) as first,
        serve_mcp_routes(route("second"), client, is_active=lambda: True) as second,
        httpx.AsyncClient(trust_env=False) as caller,
    ):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "read"}}
        responses = await asyncio.gather(
            *(caller.post(urls["docs"], headers={"Authorization": "wrong"}, json=body) for urls in (first, second))
        )
        assert [r.status_code for r in responses] == [200, 200]
        active = False
        assert (await caller.post(first["docs"], json=body)).status_code == 403
        assert (await caller.post(second["docs"] + "?identity=first", json=body)).status_code == 404
    assert sorted(seen) == [("/first", "first"), ("/second", "second")]
