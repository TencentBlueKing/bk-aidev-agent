"""无 OpenClaw 常驻进程的三种引擎继续按代次重新建连，覆盖配置和凭据交接。"""

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml
from aidev_agent_adapter.api.bk_aidev import PlatformAPI, PlatformClient
from aidev_agent_adapter.exceptions import PlatformAPIError
from aidev_agent_adapter.protocols.models import Bundle
from aidev_agent_adapter.runtimes.hermes.runner import HermesLauncher
from aidev_agent_adapter.runtimes.opencode.runner import OpenCodeLauncher
from aidev_agent_adapter.runtimes.pi.runner import PiLauncher
from aidev_agent_adapter.services import config_sync
from aidev_agent_adapter.services.builtin_mcp import BuiltinMCP
from aidev_agent_adapter.services.platform import _draft_grants
from aidev_agent_adapter.services.proxies import CredentialStore
from aidev_agent_adapter.services.tool_runtime import BuiltinRoute


def _assert_model_input(snapshot, vision):
    expected = ["text", "image"] if vision else ["text"]
    if snapshot.engine == "hermes":
        config = yaml.safe_load((snapshot.path / "config.yaml").read_text())
        assert config["model"]["supports_vision"] is vision
    elif snapshot.engine == "opencode":
        config = json.loads((snapshot.path / "opencode.json").read_text())
        model = config["providers"]["bkaidev"]["models"][snapshot.model_code]
        assert model["capabilities"]["input"] == expected
    else:
        models = json.loads((snapshot.path / "models.json").read_text())
        assert models["providers"]["bkaidev"]["models"][0]["input"] == expected


@pytest.mark.parametrize("launcher_type", [HermesLauncher, OpenCodeLauncher, PiLauncher])
async def test_standard_reload_switches_snapshot_after_drain(settings, monkeypatch, launcher_type):
    launcher = launcher_type()
    settings.engine = launcher.engine
    settings.source_revision = "a" * 64
    settings.generation = 1
    settings.platform_model = True
    launcher.configure_proxy_profile(settings, "http://localhost/v1")
    first = Bundle(agent_code="app", version="draft", prompt="before", model_code="one")
    # 与本地卷中的绑定版本一致，重载测试无需访问下载接口。
    versions = config_sync.AGENT_VOLUME / ".skill-versions"
    versions.mkdir(exist_ok=True)
    (versions / "sample").write_text("2.0", encoding="utf-8")
    second = Bundle(
        agent_code="app",
        version="draft",
        prompt="after",
        model_code="two",
        support_vision=True,
        skills=[{"id": 1, "skill_code": "sample", "version": "2.0"}],
        mcp_servers={"docs": {"url": "https://mcp.example.test", "headers": {"X-Test": "sample"}}},
    )
    monkeypatch.setattr(PlatformClient, "fetch", AsyncMock(side_effect=[first, second]))
    monkeypatch.setattr(
        PlatformAPI,
        "skill_detail",
        AsyncMock(
            return_value={"id": 1, "version": "2.0", "skill_code": "sample", "sandbox": {"envs": {"MODE": "updated"}}}
        ),
    )
    proxy = SimpleNamespace(route=None)
    transitions = []

    @asynccontextmanager
    async def connect(profile, snapshot):
        transitions.append(("start", profile.generation))
        yield SimpleNamespace(ready=AsyncMock(), snapshot=snapshot, runtime=Mock())
        transitions.append(("stop", profile.generation))

    async def register(adapter, **kwargs):
        adapter.ready.assert_awaited_once()
        if not kwargs["receipt"]:
            assert proxy.route.model == "one"
            _assert_model_input(adapter.snapshot, False)
            if settings.engine == "hermes":
                assert proxy.route.expected_prompt == "before"
            return {"revision": "b" * 64, "generation": 2, "access_token": "fresh", "proof": "proof"}
        assert kwargs["receipt"] == {"reload_proof": "proof"}
        assert proxy.route.model == "two"
        if settings.engine == "hermes":
            assert proxy.route.expected_prompt == "after"
        assert proxy.route.token_provider() == "fresh"
        snapshot = adapter.snapshot
        _assert_model_input(snapshot, True)
        assert snapshot.skill_env == {"MODE": "updated"}
        assert snapshot.mcp_routes.keys() == {"docs"}
        prompt = "SOUL.md" if settings.engine == "hermes" else "AGENTS.md"
        assert (snapshot.path / prompt).read_text() == "after"
        assert (snapshot.path / "skills/sample/SKILL.md").is_file()

    monkeypatch.setattr(launcher, "create_adapter", connect)
    monkeypatch.setattr(launcher, "serve_resident", register)
    await launcher.supervise_standard(settings, None, proxy, None, credential_store=CredentialStore("initial"))
    assert transitions == [("start", 1), ("stop", 1), ("start", 2), ("stop", 2)]
    assert proxy.route is None


async def test_rollback_failure_logs_stage_and_generations_before_exiting(settings, monkeypatch, caplog):
    launcher = PiLauncher()
    settings.engine = launcher.engine
    settings.source_revision = "a" * 64
    settings.generation = 1
    settings.platform_model = True
    launcher.configure_proxy_profile(settings, "http://localhost/v1")
    first = Bundle(agent_code="app", version="draft", prompt="before", model_code="one")
    monkeypatch.setattr(
        PlatformClient,
        "fetch",
        AsyncMock(
            side_effect=[
                first,
                PlatformAPIError("AIDev request failed: HTTP 409", {"code": "ABORTED"}, status_code=409),
            ]
        ),
    )
    proxy = SimpleNamespace(route=None)
    settings.version = "draft"
    access = {"code": settings.agent_code, "app_code": settings.agent_app_code, "allowed_access": True}
    settings._authorization = _draft_grants(access)
    monkeypatch.setattr(PlatformAPI, "agent_info", AsyncMock(return_value={**access, "config_generation": 2}))
    ready_calls = 0

    @asynccontextmanager
    async def connect(profile, snapshot):
        async def ready():
            nonlocal ready_calls
            ready_calls += 1
            if ready_calls == 2:
                raise PlatformAPIError("AIDev request failed: HTTP 409", {"code": "ABORTED"}, status_code=409)

        yield SimpleNamespace(ready=ready, snapshot=snapshot, runtime=Mock())

    async def register(adapter, **kwargs):
        return {"revision": "b" * 64, "generation": 2, "access_token": "fresh", "proof": "proof"}

    monkeypatch.setattr(launcher, "create_adapter", connect)
    monkeypatch.setattr(launcher, "serve_resident", register)

    with caplog.at_level("WARNING"), pytest.raises(PlatformAPIError) as exc_info:
        await launcher.supervise_standard(settings, None, proxy, None, credential_store=CredentialStore("initial"))
    assert exc_info.value.status_code == 409
    assert ready_calls == 2
    assert (
        "Configuration reload failed; restoring previous snapshot: PlatformAPIError "
        "(stage=config_sync, status=409, api_code=ABORTED, requested_generation=2, applied_generation=1)" in caplog.text
    )
    assert (
        "Configuration rollback failed; exiting adapter: "
        "stage=adapter_ready error=PlatformAPIError status=409 api_code=ABORTED "
        "requested_generation=2 applied_generation=1" in caplog.text
    )


async def test_builtin_mcp_logs_sanitized_warning_on_discovery_409(settings, caplog):
    mcp = BuiltinMCP(BuiltinRoute(settings, generation=123), lambda: "secret-token")

    def fake_request(body, headers):
        return SimpleNamespace(
            query_string="",
            headers=headers,
            host="127.0.0.1:18000",
            method="POST",
            content_type="application/json",
            read=AsyncMock(return_value=json.dumps(body).encode()),
        )

    init_resp = await mcp.handle(
        fake_request(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"MCP-Protocol-Version": "2025-11-25"},
        )
    )
    session_id = init_resp.headers["Mcp-Session-Id"]
    runtime = mcp._sessions[session_id]
    runtime.discover = AsyncMock(
        side_effect=PlatformAPIError("AIDev request failed: HTTP 409", {"code": "ABORTED"}, status_code=409)
    )

    with caplog.at_level("WARNING"):
        resp = await mcp.handle(
            fake_request(
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {"MCP-Protocol-Version": "2025-11-25", "Mcp-Session-Id": session_id},
            )
        )
    assert resp.status == 200
    assert (
        "Builtin MCP tool discovery failed: error=PlatformAPIError status=409 api_code=ABORTED generation=123"
        in caplog.text
    )
    assert "secret-token" not in caplog.text
