"""Adapter 安全加固回归测试：双 UID 降权、MCP 工具白名单、SSE 路径边界、Model Proxy 闲置阻断与 Pi 防护。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from aidev_agent_adapter.api.base import PlatformError
from aidev_agent_adapter.api.bk_aidev import PlatformClient
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.packages import isolation
from aidev_agent_adapter.protocols.models import Settings
from aidev_agent_adapter.runtimes.pi.adapter import PiAdapter, _PiEventTranslator, materialize_pi_home
from aidev_agent_adapter.services.config_sync import Snapshot
from aidev_agent_adapter.services.proxies import CredentialStore, ModelRoute, serve_model_proxy
from aidev_agent_adapter.services.proxies.mcp_proxy import _sse_endpoint_within_base, serve_mcp_routes
from aidev_agent_adapter.services.proxies.model_proxy import upstream_chat_url
from aidev_agent_adapter.telemetry import progress
from opentelemetry import context as otel_context


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    data = {
        "endpoint": "https://platform.example",
        "agent_code": "demo",
        "agent_app_code": "demo-app",
        "tenant_id": "default",
        "version": "draft",
        "engine": EngineType.PI,
        "config_source": "agent_info",
        "platform_model": True,
        "access_token": "tok-secret",
        "root": tmp_path / "root",
        "native_config": {"model": {"base_url": "https://llm.example/v1"}},
    }
    data.update(overrides)
    return Settings(**data)


def test_isolation_wrap_engine_command_uses_setpriv_in_dual_uid_mode(monkeypatch):
    monkeypatch.setattr(isolation.sys, "platform", "linux")
    monkeypatch.setattr(isolation.os, "geteuid", lambda: 0)
    monkeypatch.setenv("AIDEV_ENGINE_UID", "1000")
    monkeypatch.setenv("AIDEV_ENGINE_GID", "1000")
    monkeypatch.setattr(isolation.shutil, "which", lambda name: "/usr/bin/setpriv" if name == "setpriv" else None)

    wrapped = isolation.wrap_engine_command(["openclaw", "acp"])
    assert wrapped == [
        "/usr/bin/setpriv",
        "--reuid=1000",
        "--regid=1000",
        "--clear-groups",
        "--no-new-privs",
        "--",
        "openclaw",
        "acp",
    ]


def test_isolation_rejects_non_positive_engine_uid(monkeypatch):
    monkeypatch.setattr(isolation.sys, "platform", "linux")
    monkeypatch.setattr(isolation.os, "geteuid", lambda: 0)
    monkeypatch.setenv("AIDEV_ENGINE_UID", "0")
    with pytest.raises(ValueError):
        isolation.engine_identity()


async def test_mcp_proxy_enforces_selected_tools_allowlist():
    seen: list[dict] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})

    routes = {
        "docs": {
            "url": "https://mcp.example/api/v1/mcp",
            "headers": {"Authorization": "Bearer tok"},
            "selected_tools": ["search_docs"],
        }
    }
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client,
        serve_mcp_routes(routes, client) as urls,
        httpx.AsyncClient(trust_env=False) as caller,
    ):
        denied = await caller.post(
            urls["docs"],
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "delete_all"}},
        )
        assert denied.status_code == 403
        assert seen == []

        allowed = await caller.post(
            urls["docs"],
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "search_docs"}},
        )
        assert allowed.status_code == 200
        assert len(seen) == 1


def test_mcp_proxy_sse_endpoint_containment_blocks_sibling_path_and_traversal():
    base = "https://apigw.example/api/mcp-server-a/sse"
    assert _sse_endpoint_within_base("https://apigw.example/api/mcp-server-a/messages?session=1", base)
    assert not _sse_endpoint_within_base("https://apigw.example/api/mcp-server-b/messages", base)
    assert not _sse_endpoint_within_base("https://apigw.example/api/mcp-server-a/../mcp-server-b/messages", base)
    assert not _sse_endpoint_within_base("https://evil.example/api/mcp-server-a/messages", base)


async def test_model_proxy_rejects_userinfo_url_and_idle_untracked_request(tmp_path):
    bad_settings = _make_settings(tmp_path, native_config={"model": {"base_url": "https://user:pass@llm.example/v1"}})
    with pytest.raises(ValueError):
        upstream_chat_url(bad_settings)

    settings = _make_settings(tmp_path)
    store = CredentialStore("tok-1", version=1)
    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, base_url),
        httpx.AsyncClient(trust_env=False) as caller,
    ):
        proxy.route = ModelRoute(
            settings=settings,
            model="deepseek-v3",
            trace_parent=lambda _sid: None,
            token_provider=store,
        )
        resp = await caller.post(
            f"{base_url}/chat/completions",
            json={"model": "deepseek-v3", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 403


async def test_fetch_agent_info_supports_platform_model_and_rejects_flag_injection(tmp_path):
    settings = _make_settings(tmp_path, engine=EngineType.OPENCODE, platform_model=True)

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "code": "demo",
                    "app_code": "demo-app",
                    "allowed_access": True,
                    "prompt": {"content": "hi"},
                    "model": {"llm_code": "deepseek-v3"},
                    "mcps": [],
                    "skills": [],
                }
            },
        )

    client = PlatformClient(settings, transport=httpx.MockTransport(_ok_handler))
    try:
        bundle = await client.fetch_agent_info()
    finally:
        await client.close()
    assert bundle.model_code == "deepseek-v3"

    def _bad_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "code": "demo",
                    "app_code": "demo-app",
                    "allowed_access": True,
                    "prompt": {"content": "hi"},
                    "model": {"llm_code": "--exec=pwn"},
                    "mcps": [],
                    "skills": [],
                }
            },
        )

    bad_client = PlatformClient(settings, transport=httpx.MockTransport(_bad_handler))
    try:
        with pytest.raises(PlatformError, match="invalid platform model code"):
            await bad_client.fetch_agent_info()
    finally:
        await bad_client.close()


async def test_pi_adapter_hardening_guards_model_session_symlinks_and_limits(tmp_path):
    settings = _make_settings(tmp_path, engine=EngineType.PI)
    snap_dir = tmp_path / "snap"
    snap_dir.mkdir()
    (snap_dir / "models.json").write_text("{}", encoding="utf-8")
    (snap_dir / "settings.json").write_text("{}", encoding="utf-8")
    (snap_dir / "AGENTS.md").write_text("hi", encoding="utf-8")
    (snap_dir / "skills").mkdir()
    (snap_dir / "skills" / "a.md").write_text("ok", encoding="utf-8")

    # 恶意 skills 软链不应被跟随或递归删除目标目录
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "keep.txt"
    victim.write_text("safe", encoding="utf-8")
    runtime_dir = settings.state_root / "pi-runtime"
    runtime_dir.mkdir(parents=True)
    (runtime_dir / "skills").symlink_to(outside)

    pi_home = materialize_pi_home(settings.state_root, snap_dir)
    assert victim.exists()
    assert not (pi_home / "skills").is_symlink()
    assert (pi_home / "skills" / "a.md").read_text(encoding="utf-8") == "ok"

    # 非法 model_code（前导 '-'）在 _build_command 中被阻断
    bad_snapshot = Snapshot(path=snap_dir, revision="rev-1", engine=EngineType.PI, model_code="--shell=sh")
    bad_adapter = PiAdapter(settings, bad_snapshot)
    with pytest.raises(ValueError, match="invalid Pi model code"):
        bad_adapter._build_command(pi_home)
    await bad_adapter.close()

    # sessionFile 越界路径与软链被拒绝；合法会话文件允许
    good_snapshot = Snapshot(path=snap_dir, revision="rev-1", engine=EngineType.PI, model_code="deepseek-v3")
    adapter = PiAdapter(settings, good_snapshot)
    adapter._pi_home = pi_home
    sessions_dir = pi_home / "sessions"
    sessions_dir.mkdir(exist_ok=True)
    valid_session = sessions_dir / "s1.jsonl"
    valid_session.write_text("{}", encoding="utf-8")
    symlink_session = sessions_dir / "escape.jsonl"
    symlink_session.symlink_to(victim)

    assert adapter._validate_session_file(str(valid_session)) == str(valid_session.resolve())
    assert adapter._validate_session_file(str(victim)) is None
    assert adapter._validate_session_file(str(symlink_session)) is None
    assert adapter._validate_session_file(str(sessions_dir / ".." / "models.json")) is None

    # 超大 prompt 与 require_existing 缺失会话校验
    with pytest.raises(ValueError):
        await adapter.submit("r-big", "t-1", "a" * (1024 * 1024 + 1))

    await adapter.submit("r-missing", "t-missing", "hello", require_existing=True)
    events = adapter.journal.replay("r-missing")
    assert events[-1]["event"]["type"] == "RUN_ERROR"
    assert events[-1]["event"]["code"] == "SESSION_NOT_RECOVERABLE"

    # 工具 Span 名称脱敏与 256 上限
    translator = _PiEventTranslator(adapter.journal, "r-tools", "t-tools", otel_context.get_current())
    adapter.journal.claim("r-tools", "t-tools", {"text": "hi"})
    for idx in range(260):
        translator.handle_record(
            {"type": "tool_execution_start", "toolCallId": f"id-{idx}", "toolName": "bad name /etc/passwd"}
        )
    assert len(translator.tool_spans) == 256
    translator.finish(stop_reason="end_turn")
    await adapter.close()


async def test_progress_reporter_blocks_origin_mismatch(monkeypatch):
    monkeypatch.setenv("CHANNEL_RUNNER_URL", "wss://channel.example/ws")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_URL", "https://evil.example/progress")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_TICKET", "secret-ticket")
    monkeypatch.setenv("SANDBOX_ID", "42")
    async with progress.reporting():
        assert progress._active.get() is None
