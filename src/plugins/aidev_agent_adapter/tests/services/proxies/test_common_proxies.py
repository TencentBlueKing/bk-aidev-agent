import json

import httpx
from aidev_agent_adapter.services.proxies import (
    DEFAULT_SESSION_HEADER,
    CredentialStore,
    ModelRoute,
    PlatformModelProxy,
    serve_mcp_routes,
    serve_model_proxy,
)
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider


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
