"""无 OpenClaw 常驻进程的三种引擎继续按代次重新建连，覆盖配置和凭据交接。"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aidev_agent_adapter.api.bk_aidev import PlatformClient
from aidev_agent_adapter.protocols.models import Bundle
from aidev_agent_adapter.runtimes.hermes.runner import HermesLauncher
from aidev_agent_adapter.runtimes.opencode.runner import OpenCodeLauncher
from aidev_agent_adapter.runtimes.pi.runner import PiLauncher
from aidev_agent_adapter.services.proxies import CredentialStore


@pytest.mark.parametrize("launcher_type", [HermesLauncher, OpenCodeLauncher, PiLauncher])
async def test_standard_reload_switches_snapshot_after_drain(settings, monkeypatch, launcher_type):
    launcher = launcher_type()
    settings.engine = launcher.engine
    settings.source_revision = "a" * 64
    settings.generation = 1
    settings.platform_model = True
    launcher.configure_proxy_profile(settings, "http://localhost/v1")
    first = Bundle(agent_code="app", version="draft", prompt="before", model_code="one")
    second = Bundle(
        agent_code="app",
        version="draft",
        prompt="after",
        model_code="two",
        skills=[{"id": 1, "skill_code": "sample", "version": "2.0"}],
        mcp_servers={"docs": {"url": "https://mcp.example.test", "headers": {"X-Test": "sample"}}},
    )
    monkeypatch.setattr(PlatformClient, "fetch", AsyncMock(side_effect=[first, second]))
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
            if settings.engine == "hermes":
                assert proxy.route.expected_prompt == "before"
            return {"revision": "b" * 64, "generation": 2, "access_token": "fresh", "proof": "proof"}
        assert kwargs["receipt"] == {"reload_proof": "proof"}
        assert proxy.route.model == "two"
        if settings.engine == "hermes":
            assert proxy.route.expected_prompt == "after"
        assert proxy.route.token_provider() == "fresh"
        snapshot = adapter.snapshot
        assert snapshot.mcp_routes.keys() == {"docs"}
        prompt = "SOUL.md" if settings.engine == "hermes" else "AGENTS.md"
        assert (snapshot.path / prompt).read_text() == "after"
        assert (snapshot.path / "skills/sample/SKILL.md").is_file()

    monkeypatch.setattr(launcher, "create_adapter", connect)
    monkeypatch.setattr(launcher, "serve_resident", register)
    await launcher.supervise_standard(settings, None, proxy, None, credential_store=CredentialStore("initial"))
    assert transitions == [("start", 1), ("stop", 1), ("start", 2), ("stop", 2)]
    assert proxy.route is None
