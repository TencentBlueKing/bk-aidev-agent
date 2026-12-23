"""Adapter 安全加固回归测试：双 UID 降权、MCP 工具白名单、SSE 路径边界、Model Proxy 闲置阻断与 Pi 防护。"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import httpx
import pytest
from aidev_agent_adapter.api.base import PlatformError, origin
from aidev_agent_adapter.api.bk_aidev import PlatformClient
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.packages import isolation, storage
from aidev_agent_adapter.protocols.models import Settings
from aidev_agent_adapter.runtimes import assets
from aidev_agent_adapter.runtimes.base import validate_mcp_server
from aidev_agent_adapter.runtimes.hermes.runner import HermesLauncher
from aidev_agent_adapter.runtimes.opencode.acp import OpenCodeACP
from aidev_agent_adapter.runtimes.pi.adapter import PiAdapter, _PiEventTranslator, materialize_pi_home
from aidev_agent_adapter.services.builtin_mcp import BUILTIN_NAME, BuiltinRoute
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


async def test_mcp_proxy_empty_selected_tools_rejects_all_tool_calls():
    """OPT-08: selected_tools=[] 必须转为 frozenset() 并拒绝所有 tools/call 请求。"""
    seen: list[dict] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})

    routes = {
        "muted": {
            "url": "https://mcp.example/api/v1/mcp",
            "headers": {"Authorization": "Bearer tok"},
            "selected_tools": [],
        }
    }
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client,
        serve_mcp_routes(routes, client) as urls,
        httpx.AsyncClient(trust_env=False) as caller,
    ):
        denied = await caller.post(
            urls["muted"],
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "any_tool"}},
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == -32602
        assert seen == []


def test_mcp_proxy_sse_endpoint_containment_blocks_sibling_path_and_traversal():
    base = "https://apigw.example/api/mcp-server-a/sse"
    assert _sse_endpoint_within_base(base, "https://apigw.example/api/mcp-server-a/messages?session=1")
    assert not _sse_endpoint_within_base(base, "https://apigw.example/api/mcp-server-b/messages")
    assert not _sse_endpoint_within_base(base, "https://apigw.example/api/mcp-server-a/../mcp-server-b/messages")
    assert not _sse_endpoint_within_base(base, "https://evil.example/api/mcp-server-a/messages")

    # OPT-09b: 根路径配置（dirname == "/"）不得退化为放行同源任意 API 路径
    root_sse = "https://apigw.example/sse"
    assert _sse_endpoint_within_base(root_sse, "https://apigw.example/messages?session_id=abc")
    assert _sse_endpoint_within_base(root_sse, "https://apigw.example/message?session_id=abc")
    assert _sse_endpoint_within_base(root_sse, "https://apigw.example/messages/sess-1")
    assert _sse_endpoint_within_base(root_sse, "https://apigw.example/sse/messages")
    assert _sse_endpoint_within_base(root_sse, "https://apigw.example/sse?session_id=abc")
    assert not _sse_endpoint_within_base(root_sse, "https://apigw.example/admin/delete")
    assert not _sse_endpoint_within_base(root_sse, "https://apigw.example/api/v1/other")
    assert not _sse_endpoint_within_base(root_sse, "https://apigw.example/sse-evil/messages")
    assert not _sse_endpoint_within_base(root_sse, "https://apigw.example/messages-evil")
    assert not _sse_endpoint_within_base(root_sse, "https://apigw.example/")
    assert not _sse_endpoint_within_base("https://apigw.example/", "https://apigw.example/admin")
    assert _sse_endpoint_within_base("https://apigw.example/", "https://apigw.example/messages?id=1")


async def test_mcp_proxy_active_turn_gate_blocks_idle_and_allows_active():
    """OPT-09a: 无活跃 turn 时拒绝转发 MCP 请求（返回 403 JSON-RPC 错误），活跃时正常放行。"""
    seen: list[bytes] = []
    active = False

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request.content)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})

    routes = {
        "docs": {
            "url": "https://mcp.example/api/v1/mcp",
            "headers": {"Authorization": "Bearer secret"},
            "selected_tools": ["search_docs"],
        }
    }
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client,
        serve_mcp_routes(routes, client, is_active=lambda: active) as urls,
        httpx.AsyncClient(trust_env=False) as caller,
    ):
        # 启动期只读握手与工具发现放行，避免引擎初始化 MCP 失败
        init_resp = await caller.post(
            urls["docs"],
            json={"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}},
        )
        assert init_resp.status_code == 200
        list_resp = await caller.post(
            urls["docs"],
            json={"jsonrpc": "2.0", "id": 0, "method": "tools/list", "params": {}},
        )
        assert list_resp.status_code == 200
        assert len(seen) == 2

        idle_resp = await caller.post(
            urls["docs"],
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search_docs"}},
        )
        assert idle_resp.status_code == 403
        assert idle_resp.json()["error"]["code"] == -32001
        assert len(seen) == 2

        active = True
        ok_resp = await caller.post(
            urls["docs"],
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "search_docs"}},
        )
        assert ok_resp.status_code == 200
        assert len(seen) == 3


async def test_mcp_proxy_rejects_duplicate_json_keys_and_forwards_canonical_bytes():
    """OPT-09c: 拒绝重复 JSON key 绕过白名单，校验通过后转发规范化重序列化 JSON 字节。"""
    forwarded_raw: list[bytes] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        forwarded_raw.append(request.content)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})

    routes = {
        "docs": {
            "url": "https://mcp.example/api/v1/mcp",
            "headers": {"Authorization": "Bearer secret"},
            "selected_tools": ["search_docs"],
        }
    }
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client,
        serve_mcp_routes(routes, client) as urls,
        httpx.AsyncClient(trust_env=False) as caller,
    ):
        dup_name_payload = (
            b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"delete_all","name":"search_docs"}}'
        )
        denied_name = await caller.post(
            urls["docs"], content=dup_name_payload, headers={"Content-Type": "application/json"}
        )
        assert denied_name.status_code == 403
        assert denied_name.json()["error"]["code"] == -32700

        dup_method_payload = (
            b'{"jsonrpc":"2.0","id":2,"method":"tools/call","method":"tools/list","params":{"name":"delete_all"}}'
        )
        denied_method = await caller.post(
            urls["docs"], content=dup_method_payload, headers={"Content-Type": "application/json"}
        )
        assert denied_method.status_code == 403
        assert denied_method.json()["error"]["code"] == -32700
        assert forwarded_raw == []

        # 合法请求经重新序列化后转发规范紧凑 JSON，且长度一致
        spaced_payload = (
            b'{\n  "jsonrpc" : "2.0", "id" : 3, "method" : "tools/call", "params" : { "name" : "search_docs" }\n}'
        )
        ok = await caller.post(urls["docs"], content=spaced_payload, headers={"Content-Type": "application/json"})
        assert ok.status_code == 200
        assert forwarded_raw == [b'{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"search_docs"}}']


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


async def test_progress_reporter_allows_platform_endpoint_origin_when_ws_host_differs(monkeypatch):
    monkeypatch.setenv("CHANNEL_RUNNER_URL", "wss://bkapi.example.com/api/bkaidev/prod/ws")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_URL", "https://bkaidev.apigw.example.com/prod/progress")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_TICKET", "secret-ticket")
    monkeypatch.setenv(
        "AIDEV_ADAPTER_CONFIG",
        json.dumps({"endpoint": "https://bkaidev.apigw.example.com/prod", "agent_app_code": "demo", "tenant_id": "t"}),
    )
    monkeypatch.setenv("SANDBOX_ID", "42")
    async with progress.reporting():
        assert progress._active.get() is not None


@pytest.mark.parametrize(
    ("runner_url", "progress_url"),
    [
        ("ws://channel.example/ws", "https://channel.example/progress"),
        ("ws://channel.example:443/ws", "https://channel.example/progress"),
        ("ws://channel.example:8080/ws", "https://channel.example:8080/progress"),
        ("wss://channel.example/ws", "http://channel.example/progress"),
        ("ws://channel.example/ws", "http://other.example/progress"),
        ("ws://channel.example/ws", "http://channel.example:8080/progress"),
        ("ws://channel.example/ws", "http://channel.example/progress?token=1"),
        ("", "http://channel.example/progress"),
        ("ws://channel.example:badport/ws", "https://channel.example/progress"),
        ("wss://channel.example/ws#", "https://channel.example/progress"),
        ("wss://channel.example/ws\\path", "https://channel.example/progress"),
        ("wss://channel.example:0/ws", "https://channel.example/progress"),
    ],
)
async def test_progress_reporter_blocks_ws_scheme_or_port_mismatch(monkeypatch, runner_url, progress_url):
    monkeypatch.delenv("AIDEV_ADAPTER_CONFIG", raising=False)
    if runner_url:
        monkeypatch.setenv("CHANNEL_RUNNER_URL", runner_url)
    else:
        monkeypatch.delenv("CHANNEL_RUNNER_URL", raising=False)
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_URL", progress_url)
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_TICKET", "secret-ticket")
    async with progress.reporting():
        assert progress._active.get() is None


async def test_progress_reporter_allows_explicit_trusted_http_without_app_secret(monkeypatch):
    captured = []

    async def post(client, url, *, json, headers):
        captured.append(
            {"url": url, "headers": dict(client.headers), "ticket": headers["X-Startup-Ticket"], "event": json}
        )
        return httpx.Response(204)

    monkeypatch.setenv("CHANNEL_RUNNER_URL", "ws://channel.example/ws")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_URL", "http://channel.example/progress")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_TICKET", "secret-ticket")
    monkeypatch.setenv("AIDEV_ACCESS_TOKEN", "tok-http")
    monkeypatch.setenv("AIDEV_APP_SECRET", "must-not-leak-over-http")
    monkeypatch.setenv(
        "AIDEV_ADAPTER_CONFIG",
        json.dumps({"endpoint": "https://res.example/stag", "agent_app_code": "demo", "tenant_id": "t"}),
    )
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    async with progress.reporting():
        assert progress._active.get() is not None
    assert captured
    assert all(item["url"] == "http://channel.example/progress" for item in captured)
    assert all("must-not-leak-over-http" not in str(item["headers"]) for item in captured)
    assert all(
        json.loads(item["headers"]["x-bkapi-authorization"]) == {"bk_app_code": "demo", "access_token": "tok-http"}
        for item in captured
    )


async def test_progress_reporter_allows_platform_endpoint_origin_when_runner_is_ws(monkeypatch):
    monkeypatch.setenv("CHANNEL_RUNNER_URL", "ws://bkapi.example.com/api/bkaidev/stag/ws")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_URL", "https://bkaidev.apigw.example.com/stag/progress")
    monkeypatch.setenv("AIDEV_STARTUP_PROGRESS_TICKET", "secret-ticket")
    monkeypatch.setenv(
        "AIDEV_ADAPTER_CONFIG",
        json.dumps({"endpoint": "https://bkaidev.apigw.example.com/stag", "agent_app_code": "demo", "tenant_id": "t"}),
    )
    async with progress.reporting():
        assert progress._active.get() is not None


def test_engine_writable_directory_allows_repeated_calls_with_engine_uid(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    target = root / "state"
    target.mkdir(mode=0o700)
    chown_calls: list[tuple[Path, int, int]] = []

    monkeypatch.setattr(storage, "engine_identity", lambda: (1000, 1000))
    monkeypatch.setattr(isolation, "engine_identity", lambda: (1000, 1000))
    monkeypatch.setattr(storage.os, "getuid", lambda: 0)
    monkeypatch.setattr(isolation.os, "geteuid", lambda: 0)
    monkeypatch.setattr(storage.os, "chown", lambda p, u, g, follow_symlinks=True: chown_calls.append((Path(p), u, g)))
    monkeypatch.setattr(
        isolation.os, "chown", lambda p, u, g, follow_symlinks=True: chown_calls.append((Path(p), u, g))
    )
    monkeypatch.setattr(isolation.os, "fchown", lambda fd, u, g: chown_calls.append((Path(str(fd)), u, g)))

    real_fstat = os.fstat

    class _FakeStat:
        def __init__(self, st, uid):
            self._st = st
            self.st_uid = uid

        def __getattr__(self, name):
            return getattr(self._st, name)

    # 模拟目录已由引擎 UID 1000 拥有（如已有 NFS user PV 或第 2 轮调用）
    monkeypatch.setattr(storage.os, "fstat", lambda fd: _FakeStat(real_fstat(fd), 1000))
    result = storage.engine_writable_directory(target, boundary=root)
    assert result == target.absolute()


def test_storage_directory_open_nofollow_blocks_symlink_toctou(tmp_path, monkeypatch):
    """OPT-07b: private_directory 与 engine_writable_directory 使用 O_NOFOLLOW 阻断 symlink 替换 TOCTOU。"""
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o755)
    target = tmp_path / "target"

    # 模拟在 is_symlink 预检之后、os.open 之前目录被替换为符号链接
    real_mkdir = Path.mkdir

    def race_swap(self, *args, **kwargs):
        if self == target.absolute():
            self.symlink_to(outside)
            return None
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", race_swap)
    with pytest.raises(ValueError, match="symlinked state path"):
        storage.private_directory(target)
    assert stat.S_IMODE(outside.stat().st_mode) == 0o755

    target.unlink()
    with pytest.raises(ValueError, match="symlinked engine directory"):
        storage.engine_writable_directory(target)
    assert stat.S_IMODE(outside.stat().st_mode) == 0o755


def test_runtime_files_keeps_managed_assets_root_readonly(tmp_path, monkeypatch):
    """OPT-07c: runtime_files 安装受管只读资产时保持 root 属主（0o644/0o755），不移交引擎 UID。"""
    home = tmp_path / "pi-runtime"
    home.mkdir(mode=0o700)
    snap = tmp_path / "snap"
    snap.mkdir(mode=0o700)
    (snap / "models.json").write_text("{}", encoding="utf-8")
    (snap / "AGENTS.md").write_text("rules", encoding="utf-8")
    (snap / "skills").mkdir(mode=0o700)
    script = snap / "skills" / "run.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o700)

    fchown_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(isolation, "engine_identity", lambda: (1000, 1000))
    monkeypatch.setattr(isolation.os, "geteuid", lambda: 0)
    monkeypatch.setattr(isolation.os, "getegid", lambda: 0)
    monkeypatch.setattr(isolation.os, "fchown", lambda _fd, uid, gid: fchown_calls.append((uid, gid)))

    with assets.runtime_files(home, snap, ["models.json", "AGENTS.md", "skills"]):
        pass

    assert all(uid == 0 and gid == 0 for uid, gid in fchown_calls)
    assert stat.S_IMODE((home / "models.json").stat().st_mode) == 0o644
    assert stat.S_IMODE((home / "AGENTS.md").stat().st_mode) == 0o644
    assert stat.S_IMODE((home / "skills").stat().st_mode) == 0o755
    assert stat.S_IMODE((home / "skills" / "run.sh").stat().st_mode) == 0o755


async def test_pi_adapter_safe_agents_md_and_extension_without_platform_model(tmp_path):
    """OPT-07d: Pi 非平台模型也挂载 --extension，且安全阻断 AGENTS.md 符号链接/FIFO DoS。"""
    settings = _make_settings(tmp_path, engine=EngineType.PI, platform_model=False)
    snap_dir = tmp_path / "snap"
    snap_dir.mkdir()
    (snap_dir / "models.json").write_text("{}", encoding="utf-8")
    (snap_dir / "settings.json").write_text("{}", encoding="utf-8")
    (snap_dir / "AGENTS.md").write_text("be safe", encoding="utf-8")

    pi_home = materialize_pi_home(settings.state_root, snap_dir)
    snapshot = Snapshot(path=snap_dir, revision="rev-1", engine=EngineType.PI, model_code=None)
    adapter = PiAdapter(settings, snapshot)
    try:
        cmd = adapter._build_command(pi_home)
        assert "--model" not in cmd
        assert "--extension" in cmd
        assert cmd[cmd.index("--extension") + 1] == str(pi_home / "aidev-context.js")
        assert "--append-system-prompt" in cmd

        # 引擎篡改 pi_home/AGENTS.md 为指向 /dev/zero 的软链：不得跟随或 OOM，也不传入 --append-system-prompt
        (pi_home / "AGENTS.md").unlink()
        (pi_home / "AGENTS.md").symlink_to("/dev/zero")
        cmd_symlink = adapter._build_command(pi_home)
        assert "--append-system-prompt" not in cmd_symlink

        # 引擎篡改 pi_home/AGENTS.md 为 FIFO：不得阻塞 Adapter
        (pi_home / "AGENTS.md").unlink()
        os.mkfifo(pi_home / "AGENTS.md")
        cmd_fifo = adapter._build_command(pi_home)
        assert "--append-system-prompt" not in cmd_fifo
    finally:
        await adapter.close()


def test_grant_engine_readonly_access_keeps_root_owner_and_private_locks(tmp_path, monkeypatch):
    snap = tmp_path / "agent"
    snap.mkdir(mode=0o700)
    (snap / "openclaw.json").write_text("{}", encoding="utf-8")
    (snap / ".sync.lock").write_text("", encoding="utf-8")
    script = snap / "run.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o700)

    monkeypatch.setattr(isolation, "engine_identity", lambda: (1000, 1000))
    monkeypatch.setattr(isolation.os, "geteuid", lambda: 0)
    monkeypatch.setattr(isolation.os, "getegid", lambda: 0)
    monkeypatch.setattr(isolation.os, "chown", lambda *a, **kw: None)
    monkeypatch.setattr(isolation.os, "fchown", lambda *a, **kw: None)

    isolation.grant_engine_readonly_access(snap)
    assert (snap.stat().st_mode & 0o777) == 0o755
    assert ((snap / "openclaw.json").stat().st_mode & 0o777) == 0o644
    assert ((snap / ".sync.lock").stat().st_mode & 0o777) == 0o600
    assert (script.stat().st_mode & 0o777) == 0o755


def test_hermes_launcher_inherits_in_memory_ticket_serve_resident():
    # HermesLauncher 不应覆写过时的 CHANNEL_RUNNER_TICKET_FILE 硬编码版本
    assert "serve_resident" not in HermesLauncher.__dict__


def test_opencode_acp_trace_parent_supports_concurrent_turns():
    runtime = OpenCodeACP()
    with runtime.turn("sess-1"):
        first = runtime.trace_parent("sess-1")
        assert first is not None
        assert runtime.trace_parent("") is first
        with runtime.turn("sess-2"):
            assert runtime.trace_parent("sess-1") is first
            assert runtime.trace_parent("sess-2") is not None
            assert runtime.trace_parent("") is None
            assert runtime.trace_parent("unknown") is None
        assert runtime.trace_parent("") is first
    assert runtime.trace_parent("") is None


def test_credential_store_reload_does_not_desync_refresh_version():
    store = CredentialStore("tok-1", version=5)
    assert store.update("tok-reload", bump_version=False) is True
    assert store.version == 5
    assert store.update("tok-6", version=6) is True
    assert store.token == "tok-6"
    assert store.version == 6


def test_reclaim_adapter_directory_preserves_exec_bit_and_skips_engine_subdirs(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    script = root / "skill-run.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)
    cfg = root / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    cfg.chmod(0o644)

    engine_home = root / "engine-home"
    engine_home.mkdir(mode=0o700)
    (engine_home / "cache-link").symlink_to("/tmp")

    chown_calls: list[Path] = []
    monkeypatch.setattr(isolation, "engine_identity", lambda: (1000, 1000))
    monkeypatch.setattr(isolation.os, "geteuid", lambda: 0)
    monkeypatch.setattr(isolation.os, "getegid", lambda: 0)
    monkeypatch.setattr(isolation.os, "chown", lambda p, u, g, follow_symlinks=True: chown_calls.append(Path(p)))

    isolation.reclaim_adapter_directory(root, exclude_names=("engine-home",))
    assert (script.stat().st_mode & 0o777) == 0o700
    assert (cfg.stat().st_mode & 0o777) == 0o600
    assert engine_home not in chown_calls
    assert (engine_home / "cache-link").is_symlink()


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:8080/mcp",
        "http://localhost/mcp",
        "http://sub.localhost/mcp",
        "http://[::1]:8080/mcp",
        "http://169.254.169.254/latest/meta-data",
        "http://0.0.0.0/mcp",
    ],
)
def test_validate_mcp_server_blocks_loopback_and_metadata_urls(bad_url):
    with pytest.raises(PlatformError):
        validate_mcp_server("bad_mcp", {"url": bad_url})


def test_origin_brackets_ipv6_literals():
    assert origin("https://[2001:db8::1]/api") == "https://[2001:db8::1]:443"
    assert origin("http://[2001:db8::1]:8080/api", allow_http=True) == "http://[2001:db8::1]:8080"


async def test_builtin_mcp_enforces_active_turn_gate_and_rejects_duplicate_json_keys(tmp_path):
    settings = _make_settings(tmp_path)
    route = BuiltinRoute(settings=settings, generation=1, has_tools=False)
    active = False

    async with (
        httpx.AsyncClient(trust_env=False) as client,
        serve_mcp_routes({BUILTIN_NAME: route}, client, is_active=lambda: active) as urls,
        httpx.AsyncClient(trust_env=False) as caller,
    ):
        url = urls[BUILTIN_NAME]
        # 1. 空闲期允许只读握手与发现（Hermes / Pi 启动期注册工具必需）
        init_resp = await caller.post(
            url,
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        )
        assert init_resp.status_code == 200
        session_id = init_resp.headers["Mcp-Session-Id"]
        headers = {"Content-Type": "application/json", "Mcp-Session-Id": session_id}

        notif_resp = await caller.post(
            url,
            json={"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            headers=headers,
        )
        assert notif_resp.status_code == 202

        list_resp = await caller.post(
            url,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=headers,
        )
        assert list_resp.status_code == 200
        assert list_resp.json()["result"]["tools"] == []

        # 2. 空闲期严格阻断 tools/call
        idle_call = await caller.post(
            url,
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "demo", "arguments": {}}},
            headers=headers,
        )
        assert idle_call.status_code == 403
        assert idle_call.json()["error"]["code"] == -32001

        # 3. 活跃轮次放行至工具执行边界（未注册工具返回 isError，而非 403 -32001）
        active = True
        active_call = await caller.post(
            url,
            json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "demo", "arguments": {}}},
            headers=headers,
        )
        assert active_call.status_code == 200
        assert active_call.json()["result"]["isError"] is True

        # 4. 拒绝重复 JSON key 走私
        dup_payload = b'{"jsonrpc":"2.0","id":5,"method":"tools/call","method":"ping","params":{}}'
        dup_resp = await caller.post(url, content=dup_payload, headers=headers)
        assert dup_resp.status_code == 200
        assert dup_resp.json()["error"]["code"] == -32700
