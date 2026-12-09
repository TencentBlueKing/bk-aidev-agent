"""引擎无关的本地回环 MCP 代理：隔离授权头，只向本代次已授权的远程端点转发。"""

import json
import secrets
from contextlib import asynccontextmanager
from urllib.parse import urljoin

import httpx
from aiohttp import web

from ...api.base import origin
from ...exceptions import PlatformError

_REQUEST_HEADERS = ("Accept", "Content-Type", "Mcp-Session-Id", "Mcp-Protocol-Version", "Last-Event-ID")
_RESPONSE_HEADERS = ("Content-Type", "Mcp-Session-Id", "Mcp-Protocol-Version", "Retry-After")


@asynccontextmanager
async def serve_mcp_routes(routes, client):
    destinations = {}
    paths = {}
    for name, server in routes.items():
        origin(server["url"])
        key = secrets.token_urlsafe(24)
        paths[name] = "/" + key
        destinations[key] = (server["url"], server["headers"], server.get("transport") == "sse")

    async def forward(request):
        entry = destinations.get(request.match_info["key"])
        if entry is None or request.query_string or request.method not in ("GET", "POST", "DELETE"):
            raise web.HTTPNotFound()
        url, configured_headers, legacy = entry
        headers = {k: request.headers[k] for k in _REQUEST_HEADERS if k in request.headers}
        override_keys = {k.lower() for k in configured_headers} | {"accept-encoding"}
        headers = {k: v for k, v in headers.items() if k.lower() not in override_keys}
        headers.update({k: v for k, v in configured_headers.items() if k.lower() != "accept-encoding"})
        headers["Accept-Encoding"] = "identity"
        body = await request.read()
        response = None
        stream_timeout = (
            httpx.Timeout(None, connect=5) if (legacy and request.method == "GET") else httpx.Timeout(120, connect=5)
        )
        try:
            async with client.stream(
                request.method, url, headers=headers, content=body, timeout=stream_timeout
            ) as upstream:
                if upstream.is_redirect:
                    raise web.HTTPBadGateway()
                response = web.StreamResponse(
                    status=upstream.status_code,
                    headers={k: upstream.headers[k] for k in _RESPONSE_HEADERS if k in upstream.headers},
                )
                await response.prepare(request)
                if legacy and request.method == "GET" and upstream.status_code == 200:
                    # Legacy SSE advertises a POST endpoint per connection. Accept only
                    # same-origin destinations from that upstream and expire them on disconnect.
                    post_key = secrets.token_urlsafe(24)
                    endpoint_event = False
                    try:
                        async for line in upstream.aiter_lines():
                            if line.startswith("event:"):
                                endpoint_event = line[6:].strip() == "endpoint"
                            elif not line:
                                endpoint_event = False
                            elif endpoint_event and line.startswith("data:"):
                                target = urljoin(url, line[5:].strip())
                                if origin(target) != origin(url):
                                    raise ValueError("invalid upstream MCP endpoint")
                                destinations[post_key] = (target, configured_headers, False)
                                line = "data: /" + post_key
                            await response.write((line + "\n").encode())
                    finally:
                        destinations.pop(post_key, None)
                else:
                    async for chunk in upstream.aiter_bytes():
                        await response.write(chunk)
                return response
        except (httpx.HTTPError, ConnectionError, ValueError, PlatformError):
            if response is not None and response.prepared:
                if request.transport is not None:
                    request.transport.close()
                return response
            raise web.HTTPBadGateway() from None

    app = web.Application(client_max_size=16 * 1024 * 1024)
    app.router.add_route("*", "/{key}", forward)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
    try:
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        host, port = runner.addresses[0]
        yield {name: f"http://{host}:{port}{path}" for name, path in paths.items()}
    finally:
        await runner.cleanup()


@asynccontextmanager
async def runtime_mcp_config(routes, access_token, *, serve_routes=None):
    if not routes:
        yield {}
        return
    authorized = {}
    for name, server in routes.items():
        headers = dict(server["headers"])
        for key in headers:
            if key.lower() == "x-bkapi-authorization":
                headers[key] = json.dumps({"access_token": access_token})
        authorized[name] = {**server, "headers": headers}
    serve = serve_routes or serve_mcp_routes
    async with (
        httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(None, connect=5)) as client,
        serve(authorized, client) as urls,
    ):
        yield urls
