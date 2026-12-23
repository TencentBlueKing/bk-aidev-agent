"""测试 Pi Coding Agent Runtime 配置渲染、JSONL RPC 适配闭环与平台模型代理。"""

import json
import stat
import sys
from pathlib import Path

import httpx
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.protocols.models import Bundle, Settings
from aidev_agent_adapter.runtimes.pi import adapter as pi_adapter_mod
from aidev_agent_adapter.runtimes.pi.adapter import PiAdapter
from aidev_agent_adapter.runtimes.pi.runner import _configure_proxy_profile
from aidev_agent_adapter.runtimes.pi.spec import PiSpec
from aidev_agent_adapter.services.config_sync import Snapshot
from aidev_agent_adapter.services.proxies import CredentialStore, ModelRoute, serve_model_proxy
from aidev_agent_adapter.services.proxies import model_proxy as proxy_mod
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

_FAKE_PI_RPC_SCRIPT = r"""
import json
import os
import sys
from pathlib import Path

agent_dir = Path(os.environ["PI_CODING_AGENT_DIR"])
sessions_dir = agent_dir / "sessions"
sessions_dir.mkdir(parents=True, exist_ok=True)
session_counter = 0
current_session = sessions_dir / "initial.jsonl"
current_session.write_text("", encoding="utf-8")
switched_log = agent_dir / "rpc_trace.jsonl"


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    req = json.loads(raw)
    cmd = req.get("type")
    req_id = req.get("id")
    with switched_log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"cmd": cmd, "sessionPath": req.get("sessionPath")}) + "\n")

    if cmd == "get_state":
        emit({"id": req_id, "type": "response", "command": "get_state", "success": True, "data": {"sessionFile": str(current_session)}})
    elif cmd == "new_session":
        session_counter += 1
        current_session = sessions_dir / f"session-{session_counter}.jsonl"
        current_session.write_text("", encoding="utf-8")
        emit({"id": req_id, "type": "response", "command": "new_session", "success": True, "data": {"cancelled": False}})
    elif cmd == "switch_session":
        target = Path(req["sessionPath"])
        current_session = target
        emit({"id": req_id, "type": "response", "command": "switch_session", "success": True, "data": {"cancelled": False}})
    elif cmd == "prompt":
        msg = req.get("message", "")
        emit({"id": req_id, "type": "response", "command": "prompt", "success": True, "data": {"disposition": "started"}})
        if msg == "hang":
            continue
        emit({"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "plan"}})
        if msg == "thinking_only":
            emit({"type": "message_end", "message": {"role": "assistant", "stopReason": "length"}})
            emit({"type": "agent_end"})
            continue
        emit({"type": "tool_execution_start", "toolCallId": "call-1", "toolName": "read", "args": {"path": "README.md"}})
        emit({"type": "tool_execution_update", "toolCallId": "call-1", "partialResult": "reading"})
        emit({"type": "tool_execution_end", "toolCallId": "call-1", "result": {"ok": True}, "isError": False})
        emit({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": f"echo:{msg}"}})
        if msg == "agent_end_only":
            emit({"type": "agent_end"})
            continue
        if msg == "message_end_error":
            emit({"type": "message_end", "message": {"stopReason": "error", "errorMessage": "quota exceeded"}})
            continue
        emit({"type": "agent_end"})
        emit({"type": "agent_settled"})
    elif cmd == "abort":
        emit({"id": req_id, "type": "response", "command": "abort", "success": True})
"""


def _pi_settings(tmp_path: Path, *, persistent: bool = True) -> Settings:
    return Settings(
        endpoint="https://platform.example",
        agent_code="demo",
        agent_app_code="demo-app",
        tenant_id="default",
        version="1.0.0",
        engine=EngineType.PI,
        config_source="agent_info",
        platform_model=True,
        ephemeral_state=not persistent,
        access_token="tok-v1",
        root=tmp_path / "root",
        native_config={"model": {"base_url": "https://llm.example/v1"}},
    )


def test_pi_spec_renders_models_settings_and_sanitized_mcp(tmp_path):
    settings = _pi_settings(tmp_path)
    _configure_proxy_profile(settings, "http://127.0.0.1:44444/v1")

    spec = PiSpec()
    rendered_mcp = spec.render_mcp(
        {
            "docs": {
                "url": "https://mcp.example/v1",
                "headers": {"Authorization": "Bearer secret-tok"},
            },
            "muted": {
                "url": "https://mcp.example/muted",
                "selected_tools": [],
            },
        }
    )
    assert rendered_mcp["docs"]["headers"] == {"Authorization": "Bearer secret-tok"}
    assert rendered_mcp["muted"]["enabled"] is False

    stage = tmp_path / "stage"
    stage.mkdir()
    bundle = Bundle(
        agent_code="demo", version="1.0.0", prompt="You are Pi.", model_code="deepseek-v3", mcp_servers=rendered_mcp
    )
    spec.render_config(stage, stage, settings, bundle, rendered_mcp, shared=None)

    models_doc = json.loads((stage / "models.json").read_text(encoding="utf-8"))
    settings_doc = json.loads((stage / "settings.json").read_text(encoding="utf-8"))
    mcp_doc = json.loads((stage / "mcp.json").read_text(encoding="utf-8"))

    assert stat.S_IMODE((stage / "models.json").stat().st_mode) == 0o600
    assert models_doc["providers"]["bkaidev"]["baseUrl"] == "http://127.0.0.1:44444/v1"
    assert models_doc["providers"]["bkaidev"]["api"] == "openai-completions"
    assert models_doc["providers"]["bkaidev"]["apiKey"] == "local-proxy"
    assert models_doc["providers"]["bkaidev"]["models"] == [{"id": "deepseek-v3", "name": "deepseek-v3"}]
    assert settings_doc["defaultProvider"] == "bkaidev"
    assert settings_doc["defaultModel"] == "deepseek-v3"
    assert mcp_doc["mcpServers"]["docs"] == {"url": "https://mcp.example/v1"}
    assert "secret-tok" not in (stage / "mcp.json").read_text(encoding="utf-8")


async def test_pi_adapter_rpc_e2e_streams_agui_events_persists_session_and_records_spans(tmp_path):
    fake_pi = tmp_path / "fake_pi.py"
    fake_pi.write_text(_FAKE_PI_RPC_SCRIPT, encoding="utf-8")

    settings = _pi_settings(tmp_path, persistent=True)
    _configure_proxy_profile(settings, "http://127.0.0.1:44444/v1")
    settings.command = [sys.executable, str(fake_pi)]

    snapshot_dir = tmp_path / "snap"
    snapshot_dir.mkdir()
    (snapshot_dir / "AGENTS.md").write_text("Follow workspace rules.", encoding="utf-8")
    (snapshot_dir / "skills" / "demo-skill").mkdir(parents=True)
    (snapshot_dir / "skills" / "demo-skill" / "SKILL.md").write_text("# Demo", encoding="utf-8")
    spec = PiSpec()
    rendered_mcp = spec.render_mcp(
        {"docs": {"url": "https://mcp.example/v1", "headers": {"Authorization": "Bearer secret-tok"}}}
    )
    bundle = Bundle(
        agent_code="demo",
        version="1.0.0",
        prompt="Follow workspace rules.",
        model_code="deepseek-v3",
        mcp_servers=rendered_mcp,
    )
    spec.render_config(snapshot_dir, snapshot_dir, settings, bundle, rendered_mcp, shared=None)
    snapshot = Snapshot(
        path=snapshot_dir,
        revision="rev-1",
        engine=EngineType.PI,
        model_code="deepseek-v3",
        mcp_routes={"docs": {"url": "https://mcp.example/v1", "headers": {"Authorization": "Bearer secret-tok"}}},
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    previous_tracer = pi_adapter_mod.tracer
    pi_adapter_mod.tracer = provider.get_tracer(__name__)
    try:
        async with PiAdapter(settings, snapshot) as adapter:
            await adapter.ready()
            # 验证物化后的 mcp.json 已改写为本地回环代理且不含密钥
            pi_home = settings.state_root / "pi-runtime"
            command = adapter._build_command(pi_home)
            assert command[command.index("--extension") + 1] == str(pi_home / "aidev-context.js")
            mat_mcp = json.loads((pi_home / "mcp.json").read_text(encoding="utf-8"))
            assert mat_mcp["mcpServers"]["docs"]["url"].startswith("http://127.0.0.1:")
            assert "secret-tok" not in (pi_home / "mcp.json").read_text(encoding="utf-8")

            # 第 1 轮：线程 A
            await adapter.submit("run-1", "thread-a", "hello-a")
            events_1 = [item["event"] async for item in adapter.events("run-1")]
            types_1 = [ev["type"] for ev in events_1]
            assert "TOOL_CALL_START" in types_1
            assert "TOOL_CALL_ARGS" in types_1
            assert "TOOL_CALL_END" in types_1
            assert "TOOL_CALL_RESULT" in types_1
            assert "TEXT_MESSAGE_CONTENT" in types_1
            assert types_1[-1] == "RUN_FINISHED"
            text_chunks = [ev["delta"] for ev in events_1 if ev["type"] == "TEXT_MESSAGE_CONTENT"]
            assert "".join(text_chunks) == "echo:hello-a"

            # 第 2 轮：切换到线程 B，再切回线程 A 验证 switch_session
            await adapter.submit("run-2", "thread-b", "hello-b")
            events_2 = [item["event"] async for item in adapter.events("run-2")]
            assert events_2[-1]["type"] == "RUN_FINISHED"

            await adapter.submit("run-3", "thread-a", "back-to-a")
            events_3 = [item["event"] async for item in adapter.events("run-3")]
            assert events_3[-1]["type"] == "RUN_FINISHED"

            # 验证 RPC 轨迹包含对 thread-a 会话文件的 switch_session
            rpc_trace = [
                json.loads(line)
                for line in (pi_home / "rpc_trace.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            switch_cmds = [row for row in rpc_trace if row["cmd"] == "switch_session"]
            assert len(switch_cmds) == 1
            assert switch_cmds[0]["sessionPath"].endswith("session-1.jsonl")

            # 验证仅收到 agent_end（无 agent_settled）时能立即收口，不会挂死
            await adapter.submit("run-agent-end", "thread-a", "agent_end_only")
            events_end = [item["event"] async for item in adapter.events("run-agent-end")]
            assert events_end[-1]["type"] == "RUN_FINISHED"

            assert events_end[-1]["result"]["stopReason"] == "end_turn"
            await adapter.submit("run-limit", "thread-a", "thinking_only")
            limited = [item["event"] async for item in adapter.events("run-limit")]
            assert limited[-1]["type"] == "RUN_FINISHED"
            assert limited[-1]["result"]["stopReason"] == "max_tokens"
            assert not any(e["type"] == "TEXT_MESSAGE_CONTENT" for e in limited)

            # 验证 message_end(stopReason=error) 立即发出 RUN_ERROR 收口
            await adapter.submit("run-msg-err", "thread-a", "message_end_error")
            events_err = [item["event"] async for item in adapter.events("run-msg-err")]
            assert events_err[-1]["type"] == "RUN_ERROR"
            assert events_err[-1]["code"] == "pi_model_error"
            assert "quota exceeded" in events_err[-1]["message"]

            # 验证取消（abort）
            await adapter.submit("run-cancel", "thread-a", "hang")
            await adapter.cancel("run-cancel")
            events_cancel = [item["event"] async for item in adapter.events("run-cancel")]
            assert events_cancel[-1]["type"] == "RUN_ERROR"
            assert events_cancel[-1]["code"] == "cancelled"
    finally:
        pi_adapter_mod.tracer = previous_tracer

    tool_spans = [s for s in exporter.get_finished_spans() if s.name == "tool.execution"]
    assert len(tool_spans) == 5
    assert tool_spans[0].attributes["aidev.engine.code"] == "pi"
    assert tool_spans[0].attributes["gen_ai.operation.name"] == "execute_tool"
    assert tool_spans[0].attributes["gen_ai.tool.name"] == "read"
    assert tool_spans[0].attributes["gen_ai.tool.type"] == "function"


async def test_pi_model_proxy_emits_span_and_rotates_token(tmp_path):
    settings = _pi_settings(tmp_path)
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
            with parent_tracer.start_as_current_span("turn.pi"):
                parent_ctx = trace.set_span_in_context(trace.get_current_span())
                proxy.route = ModelRoute(
                    settings=settings,
                    model="deepseek-v3",
                    trace_parent=lambda _sid: parent_ctx,
                    token_provider=store,
                    extra_headers={"X-Model-Name": "deepseek-v3"},
                    span_name="pi.model.call",
                )
                r1 = await caller.post(
                    f"{base_url}/chat/completions",
                    json={"model": "deepseek-v3", "messages": [{"role": "user", "content": "hi"}]},
                )
                assert store.update("tok-v2", version=2)
                r2 = await caller.post(
                    f"{base_url}/chat/completions",
                    json={"model": "deepseek-v3", "messages": [{"role": "user", "content": "hi2"}]},
                )
    finally:
        proxy_mod._TRACER = previous_tracer

    assert r1.status_code == 200 and r2.status_code == 200
    assert seen[0]["headers"]["x-model-name"] == "deepseek-v3"
    assert seen[0]["headers"]["authorization"] == "Bearer tok-v1"
    assert seen[1]["headers"]["authorization"] == "Bearer tok-v2"
    assert "traceparent" in seen[0]["headers"]

    model_spans = [s for s in exporter.get_finished_spans() if s.name == "pi.model.call"]
    assert len(model_spans) == 2
    assert model_spans[0].attributes["aidev.engine"] == "pi"
    assert model_spans[0].attributes["gen_ai.request.model"] == "deepseek-v3"
