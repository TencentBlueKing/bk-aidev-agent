import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
import yaml
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.exceptions import PlatformAPIError, PlatformError, PlatformTransportError
from aidev_agent_adapter.runtimes.hermes import builtin_plugin
from aidev_agent_adapter.runtimes.hermes.home import prepare_runtime_home
from aidev_agent_adapter.runtimes.openclaw.runner import _rewrite_openclaw_mcp_urls
from aidev_agent_adapter.runtimes.opencode.acp import _materialize_runtime_config
from aidev_agent_adapter.runtimes.pi.adapter import materialize_pi_home
from aidev_agent_adapter.services import tool_runtime
from aidev_agent_adapter.services.builtin_mcp import BUILTIN_NAME
from aidev_agent_adapter.services.config_sync import ConfigSynchronizer
from aidev_agent_adapter.services.proxies.mcp_proxy import runtime_mcp_config
from aidev_agent_adapter.services.tool_runtime import BuiltinRoute, ToolRuntime, _direct_parameters


def definition(name="lookup", credential="null"):
    return {
        "name": name,
        "description": "search",
        "inputSchema": {"type": "object", "properties": {"query__ip": {"type": "string"}}, "required": ["query__ip"]},
        "revision": "revision",
        "credential_type": credential,
        **({"target": {"url": "https://gateway.example/query", "method": "GET"}} if credential == "blueapps" else {}),
    }


@pytest.mark.parametrize("engine", list(EngineType))
async def test_engine_profile(settings, platform, api_data, engine):
    settings.engine = engine
    api_data["agent"].update(runtime_mcp=True, config_generation=17)
    snapshot = await ConfigSynchronizer(settings, platform).sync()
    assert snapshot.mcp_routes[BUILTIN_NAME].generation == 17
    assert "docs" in snapshot.mcp_routes
    async with runtime_mcp_config(snapshot.mcp_routes, "test") as urls:
        if engine == EngineType.OPENCLAW:
            _rewrite_openclaw_mcp_urls(snapshot, urls)
            path = snapshot.path / "openclaw.json"
        elif engine == EngineType.HERMES:
            path = prepare_runtime_home(settings.root, snapshot.path, urls, staging_root=settings.root) / "config.yaml"
        elif engine == EngineType.OPENCODE:
            (settings.root / "runtime").mkdir()
            path = _materialize_runtime_config(settings.root / "runtime", snapshot.path, urls)
        else:
            path = materialize_pi_home(settings.root, snapshot.path, urls) / "mcp.json"
        profile = path.read_text()
        if engine == EngineType.HERMES:
            config = yaml.safe_load(profile)
            assert config["platform_toolsets"]["acp"] == ["hermes-acp", builtin_plugin.TOOLSET]
            assert BUILTIN_NAME not in config["mcp_servers"]
            assert builtin_plugin.PLUGIN_NAME in config["plugins"]["enabled"]
            assert urls[BUILTIN_NAME] not in profile
            assert config["mcp_servers"]["docs"]["url"] == urls["docs"]
        elif engine == EngineType.PI:
            config = json.loads(profile)
            assert BUILTIN_NAME not in config["mcpServers"]
            assert urls[BUILTIN_NAME] not in profile
            assert config["mcpServers"]["docs"]["url"] == urls["docs"]
        else:
            assert all(url in profile for url in urls.values())
        assert "aidev-runtime.invalid" not in profile
        assert settings.access_token.get_secret_value() not in profile


async def test_legacy_and_invalid_manifest(settings, platform, api_data):
    snapshot = await ConfigSynchronizer(settings, platform).sync()
    assert BUILTIN_NAME not in snapshot.mcp_routes
    api_data["agent"]["runtime_mcp"] = True
    with pytest.raises(PlatformError):
        await platform.fetch_agent_info()
    api_data["agent"]["config_generation"] = 2
    api_data["agent"]["mcps"][0]["mcp_code"] = BUILTIN_NAME
    with pytest.raises(PlatformError):
        await ConfigSynchronizer(settings, platform).sync()


@pytest.mark.parametrize("count", [1, 21])
async def test_local_sessions_require_their_own_discovery(settings, monkeypatch, count):
    routes = {BUILTIN_NAME: BuiltinRoute(settings, 1)}
    revision = "v1"
    calls, listings = [], []

    async def request(self, token, action, **params):
        if action == "list":
            listings.append(self)
            tools = [definition(f"item_{i}") for i in range(count)]
            tools[0]["revision"] = revision
            return {"tools": tools}
        calls.append(params["revision"])
        return {"result": params["revision"]}

    monkeypatch.setattr(ToolRuntime, "_request", request)
    header = "Mcp-Session-Id"
    args = {"name": "item_0", "arguments": {"query__ip": "same"}}
    if count > 20:
        args = {"name": "tool_call", "arguments": {"tool_name": "item_0", "arguments": args["arguments"]}}

    async def rpc(client, method, session=None, **params):
        return await client.post(
            url,
            headers={header: session} if session else {},
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        )

    async def call(client, session):
        response = await rpc(client, "tools/call", session, **args)
        return response.json()["result"]["isError"]

    async with httpx.AsyncClient(trust_env=False) as a, httpx.AsyncClient(trust_env=False) as b:
        async with runtime_mcp_config(routes, "test") as urls:
            url = urls[BUILTIN_NAME]
            first = (await rpc(a, "initialize")).headers[header]
            assert await call(a, first)
            assert not listings
            assert (await rpc(a, "tools/list", first)).json()["result"]["tools"]
            assert not await call(a, first)
            revision = "v2"
            listings[0]._expires_at = 0
            assert await call(a, first)
            second = (await rpc(b, "initialize")).headers[header]
            assert second != first
            assert (await rpc(b, "tools/list", second)).json()["result"]["tools"]
            assert all(await asyncio.gather(*(call(a, first) for _ in range(5))))
            assert not await call(b, second)
            assert calls == ["v1", "v2"]
            # A 改用新 HTTP 连接，只有自己重新发现后才能调用新版。
            assert await call(b, first)
            await rpc(b, "tools/list", first)
            assert not await call(b, first)
            assert (await b.delete(url, headers={header: second})).status_code == 204
            assert (await rpc(b, "tools/call", second, **args)).status_code == 404
        async with runtime_mcp_config(routes, "test") as urls:
            url = urls[BUILTIN_NAME]
            assert (await rpc(a, "tools/call", first, **args)).status_code == 404
            assert (await rpc(a, "tools/call", **args)).status_code == 400
            new = (await rpc(a, "initialize")).headers[header]
            assert await call(a, new)
            assert calls == ["v1", "v2", "v2"]


async def test_mcp_session(settings, monkeypatch):
    async def request(self, token, action, **params):
        if action == "list":
            return {"tools": [definition()], "knowledge": True}
        if action == "knowledge":
            return {"result": {"passages": [params["arguments"]["query"]]}}
        raise PlatformError("private upstream diagnostics")

    monkeypatch.setattr(ToolRuntime, "_request", request)
    routes = {BUILTIN_NAME: BuiltinRoute(settings, 1, knowledge={"knowledge_base_id": [5]})}
    async with runtime_mcp_config(routes, "test") as urls, httpx.AsyncClient(trust_env=False) as client:
        url = urls[BUILTIN_NAME]

        async def rpc(method, **params):
            response = await client.post(url, json={"jsonrpc": "2.0", "id": 0, "method": method, "params": params})
            if method == "initialize":
                client.headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
            return response.json()["result"]

        assert "tools" in (await rpc("initialize", protocolVersion="2025-03-26"))["capabilities"]
        assert (await client.get(url)).status_code == 405
        assert (await client.post(url, json={}, headers={"Origin": "https://other.example"})).status_code == 403
        tools = (await rpc("tools/list"))["tools"]
        assert [tool["name"] for tool in tools] == ["lookup", "knowledge_retrieval"]
        assert "revision" not in str(tools) and "credential_type" not in str(tools)
        result = await rpc("tools/call", name="knowledge_retrieval", arguments={"query": "question"})
        assert json.loads(result["content"][0]["text"]) == {"passages": ["question"]}
        denied = await rpc("tools/call", name="lookup", arguments={"query__ip": "demo"})
        assert denied["isError"] and "private" not in str(denied)


@pytest.mark.parametrize("credential", ["custom", "null", "blueapps"])
async def test_dispatch_and_token_rotation(settings, monkeypatch, credential):
    requests = []

    async def send(self, request, **kwargs):
        requests.append(request)
        if request.url.host == "gateway.example":
            return httpx.Response(200, text="done", request=request)
        body = json.loads(request.content)
        path = {
            "list": "/openapi/aidev/agents/v1/runtime/tools/",
            "invoke": "/bkaidev/scene/tool_proxy/tool_proxy/runtime/tools/",
        }[body["action"]]
        assert request.method == "POST"
        assert request.url.path == path and not request.url.query
        assert body["version"] == settings.version and body["generation"] == 12 and body["call_id"]
        data = {
            "list": {"tools": [definition(credential=credential)]},
            "invoke": {"result": "done"},
        }[body["action"]]
        return httpx.Response(200, json={"result": True, "code": "success", "data": data}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    token = "initial"
    runtime = ToolRuntime(BuiltinRoute(settings, 12), lambda: token)
    public = await runtime.discover()
    assert "target" not in public[0] and "gateway.example" not in json.dumps(public)
    token = "rotated"
    args = {"query__ip": "demo"}
    assert await runtime.call("lookup", args) == "done"
    assert "initial" in requests[0].headers["X-Bkapi-Authorization"]
    assert all("rotated" in r.headers["X-Bkapi-Authorization"] for r in requests[1:])
    assert len(requests) == 2
    if credential == "blueapps":
        assert str(requests[1].url) == "https://gateway.example/query?ip=demo"
        assert json.loads(requests[1].headers["X-Bkapi-Authorization"]) == {"access_token": token}
        assert await runtime.call("lookup", args) == "done"
        assert [r.url.host for r in requests[1:]] == ["gateway.example", "gateway.example"]
    else:
        body = json.loads(requests[1].content)
        assert body["action"] == "invoke" and body["arguments"] == args


async def test_http_gateway_dispatch(settings, monkeypatch):
    item = definition(name="apigw__job__lookup", credential="blueapps")
    item["target"] = {"url": "http://gateway.example/query", "method": "GET", "allow_http": True}
    runtime = ToolRuntime(BuiltinRoute(settings, 12), lambda: "test-token")
    requests = []

    async def listing(token, action, **kwargs):
        assert action == "list"
        return {"tools": [item]}

    async def send(self, request, **kwargs):
        requests.append(request)
        return httpx.Response(200, text="done", request=request)

    monkeypatch.setattr(runtime, "_request", listing)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    (tool,) = await runtime.discover()
    assert "target" not in tool
    assert await runtime.call(tool["name"], {"query__ip": "demo"}) == "done"
    assert str(requests[0].url) == "http://gateway.example/query?ip=demo"


@pytest.mark.parametrize(
    "url", ["http://localhost/x", "http://127.0.0.1/x", "ftp://gateway.example/x", "http://user@gateway.example/x"]
)
def test_http_gateway_preserves_origin_policy(url):
    with pytest.raises(PlatformError):
        _direct_parameters({"method": "GET", "url": url, "allow_http": True}, {"properties": {}}, {})


def test_unmarked_http_target_rejected():
    with pytest.raises(PlatformError):
        _direct_parameters({"method": "GET", "url": "http://gateway.example/x"}, {"properties": {}}, {})


async def test_catalog_expiry_and_revocation(settings, monkeypatch):
    item = definition(credential="blueapps")
    runtime = ToolRuntime(BuiltinRoute(settings, 3), lambda: "current")
    listings = []

    async def request(token, action, **kwargs):
        assert action == "list"
        listings.append(action)
        await asyncio.sleep(0)
        return {"tools": [dict(item)] if item else []}

    async def direct(target, *args):
        return target["url"]

    monkeypatch.setattr(runtime, "_request", request)
    monkeypatch.setattr(tool_runtime, "_direct", direct)
    await runtime.discover()
    args = {"query__ip": "test"}
    runtime._expires_at = 0
    assert await asyncio.gather(*(runtime.call("lookup", args) for _ in range(3))) == [item["target"]["url"]] * 3
    assert len(listings) == 2
    item["revision"] = "changed"
    runtime._expires_at = 0
    with pytest.raises(PlatformError, match="definition changed"):
        await runtime.call("lookup", args)
    item.clear()
    runtime._expires_at = 0
    with pytest.raises(KeyError):
        await runtime.call("lookup", args)
    assert runtime.catalog == {}


@pytest.mark.parametrize("count", [1, 21])
async def test_changed_revision_requires_rediscovery(settings, monkeypatch, count):
    runtime = ToolRuntime(BuiltinRoute(settings, 3), lambda: "current")
    tools = [definition(f"tool_{i}") for i in range(count)]
    invoked, listings = [], []

    async def request(token, action, **kwargs):
        if action == "list":
            listings.append(action)
            await asyncio.sleep(0)
            return {"tools": [dict(tool) for tool in tools]}
        invoked.append(kwargs["revision"])
        return {"result": "ok"}

    monkeypatch.setattr(runtime, "_request", request)
    await runtime.discover()
    args = {"query__ip": "test"}
    name = "tool_0"
    if count > 20:
        name, args = "tool_call", {"tool_name": name, "arguments": args}
    tools[0]["revision"] = "v2"
    runtime._expires_at = 0
    results = await asyncio.gather(*(runtime.call(name, args) for _ in range(5)), return_exceptions=True)
    assert all(isinstance(exc, PlatformError) and "definition changed" in str(exc) for exc in results)
    assert len(listings) == 2
    for _ in range(2):
        with pytest.raises(PlatformError, match="definition changed"):
            await runtime.call(name, args)
    assert invoked == []
    await runtime.discover()
    assert await runtime.call(name, args) == "ok"
    assert invoked == ["v2"]


@pytest.mark.parametrize("before,after", [(20, 21), (21, 20)])
async def test_registered_call_mode_survives_refresh(settings, monkeypatch, before, after):
    runtime = ToolRuntime(BuiltinRoute(settings, 3), lambda: "current")
    count = before

    async def request(token, action, **kwargs):
        if action == "list":
            return {"tools": [definition(f"tool_{i}") for i in range(count)]}
        return {"result": kwargs["code"]}

    monkeypatch.setattr(runtime, "_request", request)
    await runtime.discover()
    count = after
    runtime._expires_at = 0
    args = {"query__ip": "test"}
    for _ in range(2):
        if before == 20:
            assert await runtime.call("tool_0", args) == "tool_0"
        else:
            assert await runtime.call("tool_call", {"tool_name": "tool_0", "arguments": args}) == "tool_0"
    names = [tool["name"] for tool in await runtime.discover()]
    assert ("tool_call" in names) == (after == 21)


@pytest.mark.parametrize("status", [None, 502, 503, 504])
async def test_gateway_outage_keeps_only_knowledge(settings, monkeypatch, status):
    runtime = ToolRuntime(BuiltinRoute(settings, 1, knowledge={"knowledge_base_id": [1]}), lambda: "current")
    available = True

    async def send(self, request, **kwargs):
        if request.url.path == "/openapi/aidev/resource/v1/knowledgebase/query/":
            return httpx.Response(200, request=request, json={"data": {"knowledge_content": ["found"]}})
        assert request.url.path == "/openapi/aidev/agents/v1/runtime/tools/"
        assert json.loads(request.content)["action"] == "list"
        if available:
            return httpx.Response(200, request=request, json={"data": {"tools": [definition()]}})
        if status is None:
            raise httpx.ReadTimeout("offline")
        return httpx.Response(status, request=request, text="unavailable")

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    await runtime.discover()
    available = False
    assert [tool["name"] for tool in await runtime.discover()] == ["knowledge_retrieval"]
    assert runtime.catalog is None
    expected = PlatformAPIError if status else PlatformTransportError
    with pytest.raises(expected):
        await runtime.call("lookup", {"query__ip": "test"})
    assert (await runtime.call("knowledge_retrieval", {"query": "question"}))["matched"]
    with pytest.raises(expected):
        await ToolRuntime(BuiltinRoute(settings, 1), lambda: "current").discover()


@pytest.mark.parametrize("status,code", [(403, "NO_PERMISSION"), (200, "ABORTED"), (503, "IAM_NO_PERMISSION")])
async def test_business_rejection_never_degrades_to_knowledge(settings, monkeypatch, status, code):
    runtime = ToolRuntime(BuiltinRoute(settings, 1, knowledge={"knowledge_base_id": [1]}), lambda: "current")

    async def send(self, request, **kwargs):
        return httpx.Response(status, request=request, json={"result": False, "error": {"code": code}})

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    with pytest.raises(PlatformAPIError):
        await runtime.discover()
    assert runtime.catalog is None


async def test_malformed_catalog_does_not_degrade_to_knowledge(settings, monkeypatch):
    runtime = ToolRuntime(BuiltinRoute(settings, 1, knowledge={"knowledge_base_id": [1]}), lambda: "current")
    item = definition()

    async def request(*args):
        return {"tools": [item]}

    monkeypatch.setattr(runtime, "_request", request)
    await runtime.discover()
    del item["revision"]
    with pytest.raises(PlatformError, match="missing tool revision"):
        await runtime.discover()
    assert runtime.catalog is None


async def test_bad_refresh_cannot_reuse_direct_target(settings, monkeypatch):
    runtime = ToolRuntime(BuiltinRoute(settings, 3), lambda: "current")
    item = definition(credential="blueapps")

    async def request(token, action, **kwargs):
        assert action == "list"
        return {"tools": [dict(item)]}

    monkeypatch.setattr(runtime, "_request", request)
    await runtime.discover()
    del item["target"]
    runtime._expires_at = 0
    with pytest.raises(PlatformError, match="missing gateway target"):
        await runtime.call("lookup", {"query__ip": "test"})
    assert runtime.catalog is None


async def test_no_redirect_or_token_echo(settings, monkeypatch):
    async def request(self, token, action, **payload):
        assert action == "list"
        return {"tools": [definition(credential="blueapps")]}

    async def send(self, request, **kwargs):
        assert request.url.host == "gateway.example"
        return httpx.Response(
            status, headers={"location": "https://other.example"}, text="echoed-token", request=request
        )

    monkeypatch.setattr(ToolRuntime, "_request", request)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    runtime = ToolRuntime(BuiltinRoute(settings, 3), lambda: "echoed-token")
    await runtime.discover()
    status = 302
    with pytest.raises(httpx.HTTPStatusError):
        await runtime.call("lookup", {"query__ip": "test"})
    status = 200
    with pytest.raises(PlatformError):
        await runtime.call("lookup", {"query__ip": "test"})


async def test_large_catalog(settings, monkeypatch):
    async def request(self, token, action, **payload):
        if action == "list":
            return {"tools": [definition(f"tool_{i}") for i in range(21)]}
        assert action == "invoke" and payload["code"] == "tool_20"
        return {"result": "ok"}

    monkeypatch.setattr(ToolRuntime, "_request", request)
    runtime = ToolRuntime(BuiltinRoute(settings, 3), None)
    assert [t["name"] for t in await runtime.discover()] == ["tool_search", "tool_describe", "tool_call"]
    assert (await runtime.call("tool_search", {"query": "20"}))[0]["name"] == "tool_20"
    assert "inputSchema" in await runtime.call("tool_describe", {"tool_name": "tool_20"})
    args = {"tool_name": "tool_20", "arguments": {"query__ip": "demo"}}
    assert await runtime.call("tool_call", args) == "ok"
    with pytest.raises(ValueError):
        await runtime.call("tool_20", args["arguments"])
    with pytest.raises(ValueError):
        await runtime.call("tool_call", {**args, "arguments": {"header__token": "unsafe"}})


@pytest.mark.parametrize("segment", ["..", "a/b", "%2f", "?q=1", 123])
def test_direct_path_policy(segment):
    schema = {"properties": {"path__id": {"type": "string"}, "body__enabled": {"type": "boolean", "default": False}}}
    target = {"method": "POST", "url": "https://gateway.example/v1/{id}"}
    with pytest.raises(ValueError):
        _direct_parameters(target, schema, {"path__id": segment})
    assert _direct_parameters(target, schema, {"path__id": "a b"}) == (
        "POST",
        "https://gateway.example/v1/a%20b",
        {"json": {"enabled": False}},
    )
    with pytest.raises(PlatformError):
        _direct_parameters({**target, "url": "https://localhost/admin"}, schema, {})


@pytest.mark.parametrize("context", [{}, {"session_id": "hermes-session"}], ids=["legacy", "hermes"])
def test_hermes_handler_uses_mcp_session(monkeypatch, context):
    endpoint = "http://127.0.0.1:12345/" + "a" * 32
    monkeypatch.setenv(builtin_plugin.ENDPOINT_ENV, endpoint)
    name = "httpbin_random_uuid"
    rpc = Mock(
        side_effect=[
            "mcp-session",
            None,
            {"tools": [definition(name), definition()]},
            {"content": [{"type": "text", "text": "ok"}]},
        ]
    )
    monkeypatch.setattr(builtin_plugin, "_rpc", rpc)
    tools = {}
    ctx = SimpleNamespace(register_tool=lambda **kw: tools.update({kw["name"]: kw}))
    builtin_plugin.register(ctx)

    rpc.reset_mock()
    args = {"query__ip": "demo", "session_id": "tool-argument"}
    assert tools[name]["handler"](args, **context) == "ok"
    rpc.assert_called_once_with(
        endpoint,
        "tools/call",
        {"name": name, "arguments": {"query__ip": "demo", "session_id": "tool-argument"}},
        "mcp-session",
    )


async def test_hermes_plugin_uses_real_mcp_loopback(settings, monkeypatch):
    async def request(self, token, action, **params):
        if action == "list":
            return {"tools": [definition()], "knowledge": True}
        assert action == "knowledge" and params["arguments"] == {"query": "probe"}
        return {"result": {"matched": True}}

    monkeypatch.setattr(ToolRuntime, "_request", request)
    tools = {}
    ctx = SimpleNamespace(register_tool=lambda **kw: tools.update({kw["name"]: kw}))
    async with runtime_mcp_config(
        {BUILTIN_NAME: BuiltinRoute(settings, 1, knowledge={"knowledge_base_id": [5]})}, lambda: "test"
    ) as urls:
        monkeypatch.setenv(builtin_plugin.ENDPOINT_ENV, urls[BUILTIN_NAME])
        await asyncio.to_thread(builtin_plugin.register, ctx)
        assert set(tools) == {"lookup", "knowledge_retrieval"}
        result = await asyncio.to_thread(tools["knowledge_retrieval"]["handler"], {"query": "probe"})
        assert json.loads(result) == {"matched": True}
        monkeypatch.setenv(builtin_plugin.ENDPOINT_ENV, "https://example.com")
        with pytest.raises(ValueError):
            await asyncio.to_thread(builtin_plugin.register, ctx)


async def test_knowledge_is_independent_of_tool_discovery(settings, monkeypatch):
    runtime = ToolRuntime(BuiltinRoute(settings, 1, knowledge={"knowledge_base_id": [1]}), lambda: "current")
    requests = []

    async def send(token, action, **payload):
        requests.append(action)
        if action == "list":
            raise PlatformTransportError("offline")
        assert action == "knowledge"
        return {"result": {"passages": [], "sources": []}}

    monkeypatch.setattr(runtime, "_request", send)
    await runtime.call("knowledge_retrieval", {"query": "test"})
    assert requests == ["knowledge"]
    runtime.catalog = {"lookup": definition()}
    assert [tool["name"] for tool in await runtime.discover()] == ["knowledge_retrieval"]
    assert runtime.catalog is None
    with pytest.raises(PlatformError):
        await runtime.call("lookup", {"query__ip": "test"})
    assert "invoke" not in requests

    async def denied(*args, **kwargs):
        raise PlatformAPIError("denied", {})

    monkeypatch.setattr(runtime, "_request", denied)
    with pytest.raises(PlatformAPIError):
        await runtime.discover()
