"""测试 OpenCode Runtime 配置渲染、ACP 本地回环 MCP 代理与平台模型代理闭环。"""

import json
import stat
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from acp.schema import ToolCallProgress, ToolCallStart
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.protocols.models import Bundle, Settings
from aidev_agent_adapter.runtimes.opencode.acp import OpenCodeACP
from aidev_agent_adapter.runtimes.opencode.runner import OpenCodeLauncher, _configure_proxy_profile
from aidev_agent_adapter.runtimes.opencode.spec import OpenCodeSpec
from aidev_agent_adapter.services.config_sync import Snapshot
from aidev_agent_adapter.services.proxies import CredentialStore, ModelRoute, serve_model_proxy
from aidev_agent_adapter.services.proxies import model_proxy as proxy_mod
from aidev_agent_adapter.telemetry import hermes_tools as tool_spans_mod
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


def _opencode_settings(tmp_path: Path) -> Settings:
    return Settings(
        endpoint="https://platform.example",
        agent_code="demo",
        agent_app_code="demo-app",
        tenant_id="default",
        version="draft",
        engine=EngineType.OPENCODE,
        config_source="agent_info",
        platform_model=True,
        access_token="tok-v1",
        root=tmp_path / "root",
        native_config={"model": {"base_url": "https://llm.example/v1"}},
    )


@pytest.mark.parametrize(("vision", "inputs"), [(True, ["text", "image"]), (False, ["text"])])
def test_opencode_spec_renders_config_and_strips_mcp_headers(tmp_path, vision, inputs):
    settings = _opencode_settings(tmp_path)
    _configure_proxy_profile(settings, "http://127.0.0.1:43210/v1")

    spec = OpenCodeSpec()
    rendered_mcp = spec.render_mcp(
        {
            "docs": {
                "url": "https://mcp.example/v1",
                "transport": "streamable_http",
                "headers": {"X-Bkapi-Authorization": '{"access_token":"tok-v1"}'},
            },
            "disabled-tool": {
                "url": "https://mcp.example/disabled",
                "transport": "http",
                "selected_tools": [],
            },
        }
    )
    assert rendered_mcp["docs"]["type"] == "remote"
    assert rendered_mcp["docs"]["headers"] == {"X-Bkapi-Authorization": '{"access_token":"tok-v1"}'}
    assert rendered_mcp["disabled-tool"]["disabled"] is True

    stage = tmp_path / "stage"
    final = tmp_path / "final"
    stage.mkdir()
    bundle = Bundle(
        agent_code="demo",
        version="draft",
        prompt="You are OpenCode.",
        support_vision=vision,
        model_code="deepseek-v3",
        mcp_servers=rendered_mcp,
    )
    spec.render_config(stage, final, settings, bundle, rendered_mcp, shared=None)

    cfg_path = stage / "opencode.json"
    assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert cfg["$schema"] == "https://opencode.ai/config.json"
    assert cfg["permission"] == "allow"
    assert cfg["autoupdate"] is False
    assert cfg["model"] == "bkaidev/deepseek-v3"
    assert cfg["providers"]["bkaidev"]["package"] == "@ai-sdk/openai-compatible"
    assert cfg["providers"]["bkaidev"]["settings"] == {
        "baseURL": "http://127.0.0.1:43210/v1",
        "apiKey": "local-proxy",
    }
    assert cfg["providers"]["bkaidev"]["models"] == {
        "deepseek-v3": {"name": "deepseek-v3", "capabilities": {"input": inputs}}
    }
    assert cfg["instructions"] == [str(final / "AGENTS.md")]
    assert cfg["agents"]["title"] == {"disabled": True}
    assert cfg["skills"]["paths"] == [str(final / "skills")]
    assert cfg["mcp"]["servers"]["docs"] == {"type": "remote", "url": "https://mcp.example/v1"}
    assert "headers" not in cfg["mcp"]["servers"]["docs"]
    assert "tok-v1" not in cfg_path.read_text(encoding="utf-8")


async def test_opencode_acp_connect_rewrites_mcp_to_loopback_and_emits_tool_spans(tmp_path):
    settings = _opencode_settings(tmp_path)
    _configure_proxy_profile(settings, "http://127.0.0.1:43210/v1")

    snapshot_dir = tmp_path / "snap"
    snapshot_dir.mkdir()
    spec = OpenCodeSpec()
    rendered_mcp = spec.render_mcp(
        {
            "docs": {
                "url": "https://mcp.example/v1",
                "headers": {"Authorization": "Bearer secret-tok"},
            }
        }
    )
    bundle = Bundle(agent_code="demo", version="draft", prompt="hi", model_code="deepseek-v3", mcp_servers=rendered_mcp)
    spec.render_config(snapshot_dir, snapshot_dir, settings, bundle, rendered_mcp, shared=None)
    snapshot = Snapshot(
        path=snapshot_dir,
        revision="rev-1",
        engine=EngineType.OPENCODE,
        model_code="deepseek-v3",
        mcp_routes={"docs": {"url": "https://mcp.example/v1", "headers": {"Authorization": "Bearer secret-tok"}}},
    )

    seen_env: dict[str, str] = {}

    @asynccontextmanager
    async def fake_start_acp(env):
        seen_env.update(env)
        yield SimpleNamespace(id="conn"), SimpleNamespace(pid=1234)

    runtime = OpenCodeACP()
    async with runtime.connect(settings, snapshot, tmp_path, {}, fake_start_acp) as (conn, proc):
        assert conn.id == "conn"
        assert proc.pid == 1234
        runtime_cfg_path = Path(seen_env["OPENCODE_CONFIG"])
        assert runtime_cfg_path.is_file()
        assert seen_env["OPENCODE_CONFIG_DIR"] == str(runtime_cfg_path.parent)
        assert "XDG_CONFIG_HOME" in seen_env
        assert "XDG_DATA_HOME" in seen_env
        assert "XDG_CACHE_HOME" in seen_env
        assert seen_env["TMPDIR"] == str(settings.root / "opencode-tmp")
        runtime_cfg = json.loads(runtime_cfg_path.read_text(encoding="utf-8"))
        proxy_url = runtime_cfg["mcp"]["servers"]["docs"]["url"]
        assert proxy_url.startswith("http://127.0.0.1:")
        assert "headers" not in runtime_cfg["mcp"]["servers"]["docs"]
        assert "secret-tok" not in runtime_cfg_path.read_text(encoding="utf-8")

    # 验证 turn() 上下文跟踪与工具 Span 采集（只上报协议枚举 gen_ai.tool.type，不泄露 title 参数）
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    previous_get_tracer = tool_spans_mod.trace.get_tracer
    tool_spans_mod.trace.get_tracer = provider.get_tracer
    try:
        parent_tracer = provider.get_tracer("test.parent")
        with parent_tracer.start_as_current_span("turn.opencode"):
            with runtime.turn("sess-1"):
                assert runtime.trace_parent("sess-1") is not None
                assert runtime.trace_parent("") is not None
                runtime.observe_update(
                    "sess-1",
                    ToolCallStart(
                        session_update="tool_call",
                        tool_call_id="tc-1",
                        title="cat /etc/passwd",
                        kind="read",
                        status="in_progress",
                    ),
                )
                runtime.observe_update(
                    "sess-1",
                    ToolCallProgress(
                        session_update="tool_call_update",
                        tool_call_id="tc-1",
                        title="cat /etc/passwd",
                        kind="read",
                        status="completed",
                    ),
                )
            assert runtime.trace_parent("sess-1") is None
    finally:
        tool_spans_mod.trace.get_tracer = previous_get_tracer

    tool_spans = [s for s in exporter.get_finished_spans() if s.name == "tool.execution"]
    assert len(tool_spans) == 1
    assert tool_spans[0].attributes["aidev.engine_code"] == "opencode"
    assert tool_spans[0].attributes["gen_ai.operation.name"] == "execute_tool"
    assert tool_spans[0].attributes["gen_ai.tool.type"] == "function"
    assert tool_spans[0].attributes["aidev.tool.kind"] == "read"
    assert "gen_ai.tool.name" not in tool_spans[0].attributes


async def test_opencode_model_proxy_emits_span_normalizes_prefix_and_rotates_token(tmp_path):
    settings = _opencode_settings(tmp_path)
    store = CredentialStore("tok-v1", version=1)
    seen: list[dict] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append({"headers": dict(request.headers), "body": json.loads(request.content)})
        return httpx.Response(200, json={"id": "cmpl-1", "choices": []})

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    previous_tracer = proxy_mod._TRACER
    proxy_mod._TRACER = provider.get_tracer(__name__)
    try:
        parent_tracer = provider.get_tracer("test.parent")
        async with (
            serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, base_url),
            httpx.AsyncClient() as caller,
        ):
            await proxy.client.aclose()
            proxy.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
            with parent_tracer.start_as_current_span("turn.opencode"):
                parent_ctx = trace.set_span_in_context(trace.get_current_span())
                proxy.route = ModelRoute(
                    settings=settings,
                    model="deepseek-v3",
                    trace_parent=lambda _sid: parent_ctx,
                    token_provider=store,
                    extra_headers={"X-Model-Name": "deepseek-v3"},
                    span_name="opencode.model.call",
                )
                r1 = await caller.post(
                    f"{base_url}/chat/completions",
                    json={"model": "bkaidev/deepseek-v3", "messages": [{"role": "user", "content": "hi"}]},
                )
                assert store.update("tok-v2", version=2)
                r2 = await caller.post(
                    f"{base_url}/chat/completions",
                    json={"model": "deepseek-v3", "messages": [{"role": "user", "content": "hi2"}]},
                )
    finally:
        proxy_mod._TRACER = previous_tracer

    assert r1.status_code == 200 and r2.status_code == 200
    assert seen[0]["body"]["model"] == "deepseek-v3"
    assert seen[0]["headers"]["x-model-name"] == "deepseek-v3"
    assert seen[0]["headers"]["authorization"] == "Bearer tok-v1"
    assert seen[1]["headers"]["authorization"] == "Bearer tok-v2"
    assert "traceparent" in seen[0]["headers"]

    model_spans = [s for s in exporter.get_finished_spans() if s.name == "opencode.model.call"]
    assert len(model_spans) == 2
    assert model_spans[0].attributes["aidev.engine_code"] == "opencode"
    assert model_spans[0].attributes["gen_ai.request.model"] == "deepseek-v3"
    assert model_spans[0].attributes["http.response.status_code"] == 200


def test_opencode_offline_env_and_autoupdate_preserve_explicit_overrides(tmp_path):
    launcher = OpenCodeLauncher()
    default_settings = _opencode_settings(tmp_path)
    launcher.configure_settings(default_settings)
    assert default_settings.engine_env == {
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_LSP_DOWNLOAD": "1",
        "DO_NOT_TRACK": "1",
    }

    override_settings = _opencode_settings(tmp_path)
    override_settings.engine_env = {"OPENCODE_DISABLE_MODELS_FETCH": "0", "DO_NOT_TRACK": "0"}
    override_settings.native_config.update(
        autoupdate=True,
        agents={"title": {"disabled": False}},
        skills={"urls": ["https://example.test/skills"], "paths": ["custom"]},
    )
    launcher.configure_settings(override_settings)
    _configure_proxy_profile(override_settings, "http://127.0.0.1:43210/v1")
    assert override_settings.engine_env == {
        "OPENCODE_DISABLE_MODELS_FETCH": "0",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_LSP_DOWNLOAD": "1",
        "DO_NOT_TRACK": "0",
    }

    stage = tmp_path / "override-stage"
    stage.mkdir()
    bundle = Bundle(agent_code="demo", version="draft", prompt="", model_code="deepseek-v3")
    OpenCodeSpec().render_config(stage, stage, override_settings, bundle, {}, shared=None)
    cfg = json.loads((stage / "opencode.json").read_text(encoding="utf-8"))
    assert cfg["autoupdate"] is True
    assert cfg["agents"]["title"] == {"disabled": False}
    assert cfg["skills"] == {"urls": ["https://example.test/skills"], "paths": ["custom", str(stage / "skills")]}


@pytest.mark.parametrize("section", ["agent", "mode", "agents"])
def test_title_override_and_skill_list_survive_render(tmp_path, section):
    settings = _opencode_settings(tmp_path)
    _configure_proxy_profile(settings, "http://127.0.0.1:43210/v1")
    settings.native_config[section] = {"title": {"model": "custom"}}
    settings.native_config["skills"] = ["custom", "https://example.test/skills"]
    bundle = Bundle(agent_code="demo", version="draft", prompt="", model_code="demo")
    OpenCodeSpec().render_config(tmp_path, tmp_path, settings, bundle, {}, shared=None)
    cfg = json.loads((tmp_path / "opencode.json").read_text(encoding="utf-8"))
    assert cfg[section] == settings.native_config[section]
    if section != "agents":
        assert "title" not in cfg.get("agents", {})
    assert cfg["skills"]["paths"] == ["custom", "https://example.test/skills", str(tmp_path / "skills")]


@pytest.mark.parametrize(
    ("agents", "expected"),
    [
        ({"build": {"model": "custom"}}, {"build": {"model": "custom"}, "title": {"disabled": True}}),
        (None, None),
        (["invalid"], ["invalid"]),
    ],
)
def test_title_preserves_siblings_and_malformed_agents(tmp_path, agents, expected):
    settings = _opencode_settings(tmp_path)
    _configure_proxy_profile(settings, "http://127.0.0.1:43210/v1")
    settings.native_config["agents"] = agents
    bundle = Bundle(agent_code="demo", version="draft", prompt="", model_code="demo")
    OpenCodeSpec().render_config(tmp_path, tmp_path, settings, bundle, {}, shared=None)
    assert json.loads((tmp_path / "opencode.json").read_text())["agents"] == expected
