"""引擎无关的本地回环 MCP 代理：隔离授权头，只向本代次已授权的远程端点转发。"""

import asyncio
import json
import posixpath
import secrets
from collections.abc import Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from aiohttp import web

from ..builtin_mcp import BuiltinMCP, BuiltinRoute
from ..tool_runtime import DiscoveryTracker
from ...api.base import origin
from ...exceptions import PlatformError

_REQUEST_HEADERS = ("Accept", "Content-Type", "Mcp-Session-Id", "Mcp-Protocol-Version", "Last-Event-ID")
_RESPONSE_HEADERS = ("Content-Type", "Mcp-Session-Id", "Mcp-Protocol-Version", "Retry-After")
_MAX_SSE_LINE_BYTES = 256 * 1024
_ROOT_SSE_MESSAGE_ENDPOINTS = ("/messages", "/message")
_IDLE_ALLOWED_MCP_METHODS = frozenset(
    {
        "initialize",
        "notifications/initialized",
        "tools/list",
        "ping",
        "resources/list",
        "prompts/list",
    }
)


def _resolve_headers(configured_headers: dict[str, str], token_provider: Callable[[], str] | None) -> dict[str, str]:
    resolved: dict[str, str] = {}
    for key, value in configured_headers.items():
        if key.lower() in {"accept-encoding", "content-length"}:
            continue
        if token_provider is not None and key.lower() == "x-bkapi-authorization":
            resolved[key] = json.dumps({"access_token": token_provider()})
            continue
        resolved[key] = value
    return resolved


def _sse_endpoint_within_base(base_url: str, target_url: str) -> bool:
    """要求 SSE 服务端下发的 POST endpoint 必须同源且停留在原 MCP 路径前缀之内，防止跨 APIGW 接口劫持。"""
    if origin(target_url, allow_http=True) != origin(base_url, allow_http=True):
        return False
    base_path = urlsplit(base_url).path or "/"
    target_path = urlsplit(target_url).path or "/"
    if ".." in target_path.split("/") or ".." in unquote(target_path).split("/"):
        return False
    norm_base = posixpath.normpath(base_path)
    base_dir = posixpath.dirname(norm_base)
    norm_target = posixpath.normpath(target_path)
    clean_target = norm_target.rstrip("/") or "/"
    if base_dir == "/":
        # 根路径配置（如 https://apigw.example/sse 或 /）严禁退化为允许同源任意路径；
        # 仅放行约定的 MCP 消息端点（/messages、/message）或与原配置路径同前缀的子路径。
        if any(
            clean_target == allowed or clean_target.startswith(allowed + "/") for allowed in _ROOT_SSE_MESSAGE_ENDPOINTS
        ):
            return True
        clean_base = norm_base.rstrip("/") or "/"
        return clean_base != "/" and (clean_target == clean_base or clean_target.startswith(clean_base + "/"))
    if not base_dir.endswith("/"):
        base_dir += "/"
    if target_path.endswith("/") and not norm_target.endswith("/"):
        norm_target += "/"
    return norm_target == base_dir.rstrip("/") or norm_target.startswith(base_dir)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key: {key}")
        obj[key] = value
    return obj


def _validate_and_canonicalize_mcp_body(
    body: bytes,
    allowed_tools: frozenset[str] | None,
    *,
    require_active_turn: bool = False,
) -> tuple[bytes | None, dict | None]:
    """在可信代理边界校验 MCP 策略：空闲期仅允许只读握手/发现方法，tools/call 强制白名单并拒绝重复 JSON key。"""
    if not body:
        if require_active_turn:
            return None, {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32001, "message": "No active turn for MCP request"},
            }
        return body, None
    if allowed_tools is None and not require_active_turn:
        return body, None
    try:
        payload = json.loads(body, object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeDecodeError, ValueError):
        return None, {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32700, "message": "Invalid JSON payload for MCP tools/call policy"},
        }
    items = payload if isinstance(payload, list) else [payload] if isinstance(payload, dict) else []
    if require_active_turn and (
        not items
        or not all(isinstance(item, dict) and item.get("method") in _IDLE_ALLOWED_MCP_METHODS for item in items)
    ):
        first_id = items[0].get("id") if items and isinstance(items[0], dict) else None
        return None, {
            "jsonrpc": "2.0",
            "id": first_id,
            "error": {"code": -32001, "message": "No active turn for MCP request"},
        }
    if allowed_tools is not None:
        for item in items:
            if not isinstance(item, dict) or item.get("method") != "tools/call":
                continue
            params = item.get("params")
            tool_name = params.get("name") if isinstance(params, dict) else None
            if not isinstance(tool_name, str) or tool_name not in allowed_tools:
                return None, {
                    "jsonrpc": "2.0",
                    "id": item.get("id"),
                    "error": {"code": -32602, "message": "MCP tool is not allowed for this agent"},
                }
    canonical = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return canonical, None


def _check_selected_tools(body: bytes, allowed_tools: frozenset[str] | None) -> dict | None:
    """在可信代理边界强制校验 MCP tools/call 仅允许调用已授权工具白名单。"""
    _, denied = _validate_and_canonicalize_mcp_body(body, allowed_tools)
    return denied


class _Listener:
    def __init__(self):
        self.handlers = {}
        self.address = ""
        self.lock = asyncio.Lock()
        app = web.Application(client_max_size=16 * 1024 * 1024)
        app.router.add_route("*", "/{key}", self.dispatch)
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)

    async def dispatch(self, request):
        key = request.match_info["key"]
        contains_key = next((check for check in self.handlers if check(key)), None)
        route = self.handlers.get(contains_key)
        if route is None:
            raise web.HTTPNotFound()
        forward, pending = route
        task = asyncio.current_task()
        pending.add(task)
        try:
            return await forward(request, lambda: self.handlers.get(contains_key) is route)
        finally:
            pending.discard(task)

    @asynccontextmanager
    async def bind(self, contains, forward):
        async with self.lock:
            if not self.address:
                await self.runner.setup()
                await web.TCPSite(self.runner, "127.0.0.1", 0).start()
                host, port = self.runner.addresses[0]
                self.address = f"http://{host}:{port}"
        pending = set()
        self.handlers[contains] = forward, pending
        try:
            yield self.address
        finally:
            del self.handlers[contains]
            if pending:
                _, remaining = await asyncio.wait(pending, timeout=2)
                for task in remaining:
                    task.cancel()
                await asyncio.gather(*remaining, return_exceptions=True)


_listener: ContextVar[_Listener | None] = ContextVar("runtime_mcp_listener", default=None)


@asynccontextmanager
async def resident_mcp_listener():
    """每个 supervisor 独占监听器。各会话和代次使用独立的随机路径。"""
    listener = _Listener()
    token = _listener.set(listener)
    try:
        yield listener
    finally:
        _listener.reset(token)
        await listener.runner.cleanup()


@asynccontextmanager
async def serve_mcp_routes(
    routes,
    client,
    *,
    token_provider: Callable[[], str] | None = None,
    is_active: Callable[[], bool] | None = None,
    discovery_tracker: DiscoveryTracker | None = None,
):
    destinations = {}
    paths = {}
    builtins = {}
    for name, server in routes.items():
        key = secrets.token_urlsafe(24)
        paths[name] = "/" + key
        if isinstance(server, BuiltinRoute):
            builtins[key] = BuiltinMCP(
                server,
                token_provider,
                is_active=is_active,
                discovery_tracker=discovery_tracker,
            )
            continue
        origin(server["url"], allow_http=True, allow_local=False)
        raw_selected = server.get("selected_tools")
        if raw_selected is None:
            allowed_tools: frozenset[str] | None = None
        elif isinstance(raw_selected, (list, tuple, set, frozenset)):
            allowed_tools = frozenset(raw_selected)
        else:
            raise ValueError("invalid MCP selected_tools")
        destinations[key] = (
            server["url"],
            server.get("headers") or {},
            server.get("transport") == "sse",
            allowed_tools,
            False,
        )

    def contains(key):
        return key in destinations or key in builtins

    async def forward(request, is_current):
        key = request.match_info["key"]
        if key in builtins:
            return await builtins[key].handle(request, is_current=is_current)
        entry = destinations.get(key)
        if entry is None or request.query_string or request.method not in ("GET", "POST", "DELETE"):
            raise web.HTTPNotFound()
        url, configured_headers, legacy, allowed_tools, post_only = entry
        if post_only and request.method != "POST":
            raise web.HTTPMethodNotAllowed(request.method, ("POST",))
        body = await request.read()
        if not is_current():
            raise web.HTTPNotFound()
        idle_blocked = is_active is not None and not is_active()
        if request.method == "POST":
            canonical_body, denied = _validate_and_canonicalize_mcp_body(
                body,
                allowed_tools,
                require_active_turn=idle_blocked,
            )
            if denied is not None:
                return web.json_response(denied, status=403)
            assert canonical_body is not None
            body = canonical_body
        dynamic_headers = _resolve_headers(configured_headers, token_provider)
        headers = {k: request.headers[k] for k in _REQUEST_HEADERS if k in request.headers}
        override_keys = {k.lower() for k in dynamic_headers} | {"accept-encoding", "content-length"}
        headers = {k: v for k, v in headers.items() if k.lower() not in override_keys}
        headers.update(dynamic_headers)
        headers["Accept-Encoding"] = "identity"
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
                    # same-origin, path-contained destinations and restrict to POST.
                    post_key = secrets.token_urlsafe(24)
                    endpoint_event = False
                    try:
                        async for line in upstream.aiter_lines():
                            if len(line.encode("utf-8")) > _MAX_SSE_LINE_BYTES:
                                raise ValueError("upstream SSE line exceeds maximum length")
                            if line.startswith("event:"):
                                endpoint_event = line[6:].strip() == "endpoint"
                            elif not line:
                                endpoint_event = False
                            elif endpoint_event and line.startswith("data:"):
                                target = urljoin(url, line[5:].strip())
                                if not _sse_endpoint_within_base(url, target):
                                    raise ValueError("invalid upstream MCP endpoint")
                                destinations[post_key] = (target, configured_headers, False, allowed_tools, True)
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

    shared = _listener.get()
    listener = shared or _Listener()
    try:
        async with listener.bind(contains, forward) as address:
            yield {name: address + path for name, path in paths.items()}
    finally:
        if shared is None:
            await listener.runner.cleanup()


@asynccontextmanager
async def runtime_mcp_config(
    routes,
    access_token: str | Callable[[], str],
    *,
    serve_routes=None,
    is_active: Callable[[], bool] | None = None,
    discovery_tracker: DiscoveryTracker | None = None,
):
    if not routes:
        yield {}
        return
    token_provider = access_token if callable(access_token) else lambda: access_token
    initial_token = token_provider()
    authorized = {}
    for name, server in routes.items():
        if isinstance(server, BuiltinRoute):
            authorized[name] = server
            continue
        headers = dict(server.get("headers") or {})
        for key in headers:
            if key.lower() == "x-bkapi-authorization":
                headers[key] = json.dumps({"access_token": initial_token})
        authorized[name] = {**server, "headers": headers}
    async with httpx.AsyncClient(
        trust_env=False, follow_redirects=False, timeout=httpx.Timeout(None, connect=5)
    ) as client:
        if serve_routes is not None:
            async with serve_routes(authorized, client) as urls:
                yield urls
        else:
            async with serve_mcp_routes(
                authorized,
                client,
                token_provider=token_provider,
                is_active=is_active,
                discovery_tracker=discovery_tracker,
            ) as urls:
                yield urls
