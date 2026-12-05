from contextlib import asynccontextmanager

import httpx
import pytest
import yaml
from aidev_agent_adapter.runtimes.hermes import mcp_proxy
from aidev_agent_adapter.runtimes.hermes.home import prepare_runtime_home
from aidev_agent_adapter.runtimes.hermes.mcp_proxy import runtime_mcp_config, serve_mcp_routes
from aidev_agent_adapter.services.config_sync import ConfigSynchronizer


@pytest.mark.parametrize("blueapps", [False, True])
async def test_authenticated_mcp_snapshot_home_and_headers(settings, platform, api_data, monkeypatch, blueapps):
    settings.engine = "hermes"
    docs = api_data["agent"]["mcp_server_config"]["mcpServers"]["docs"]
    docs["headers"] = {"X-Test-Key": "private-fixture-value"}
    if blueapps:
        docs["credential_type"] = "blueapps"
    docs["url"] = settings.endpoint + "/mcp"
    snapshot = await ConfigSynchronizer(settings, platform).sync()
    token = settings.access_token.get_secret_value()
    received = []

    def upstream(request):
        received.append(request)
        return httpx.Response(200, json={"ok": True})

    @asynccontextmanager
    async def via_mock(routes, unused):
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client,
            serve_mcp_routes(routes, client) as urls,
        ):
            yield urls

    monkeypatch.setattr(mcp_proxy, "serve_mcp_routes", via_mock)
    async with runtime_mcp_config(snapshot.mcp_routes, token) as urls:
        home = prepare_runtime_home(settings.root, snapshot.path, urls)
        native = yaml.safe_load((home / "config.yaml").read_text())["mcp_servers"]["docs"]
        assert native["url"].startswith("http://127.0.0.1:")
        assert "headers" not in native
        assert native["tools"]["include"] == ["search"]
        async with httpx.AsyncClient(trust_env=False) as downstream:
            assert (await downstream.post(native["url"], json={"id": 1})).status_code == 200
    assert len(received) == 1
    assert received[0].headers["X-Test-Key"] == "private-fixture-value"
    if blueapps:
        assert token in received[0].headers["X-Bkapi-Authorization"]
    for folder in (home, snapshot.path):
        assert "private-fixture-value" not in (folder / "config.yaml").read_text()
        assert token not in (folder / "config.yaml").read_text()
    await platform.close()


async def test_proxy_injects_only_configured_auth_and_refuses_redirect():
    seen = []

    def upstream(request):
        seen.append(request)
        return httpx.Response(307, headers={"Location": "https://other.invalid/"})

    routes = {"docs": {"url": "https://test.invalid/mcp", "headers": {"X-Test": "server-header"}}}
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client,
        serve_mcp_routes(routes, client) as urls,
        httpx.AsyncClient(trust_env=False) as downstream,
    ):
        response = await downstream.post(urls["docs"], headers={"X-Test": "client-header"}, json={"id": 1})
    assert response.status_code == 502
    assert len(seen) == 1
    assert str(seen[0].url) == routes["docs"]["url"]
    assert seen[0].headers["X-Test"] == "server-header"
