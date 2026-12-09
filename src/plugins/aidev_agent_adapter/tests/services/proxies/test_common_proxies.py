import httpx
from aidev_agent_adapter.services.proxies import (
    DEFAULT_SESSION_HEADER,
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
