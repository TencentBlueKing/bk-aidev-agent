"""测试 Pi Coding Agent Runtime 配置渲染、JSONL RPC 适配闭环与平台模型代理。"""

import asyncio
import json
import stat
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.protocols.models import Bundle, Settings
from aidev_agent_adapter.runtimes.pi import adapter as pi_adapter_mod
from aidev_agent_adapter.runtimes.pi.adapter import (
    PiAdapter,
    _external_mcp_alias,
    _serve_tool_registry,
    materialize_pi_home,
)
from aidev_agent_adapter.runtimes.pi.runner import PiLauncher, _configure_proxy_profile
from aidev_agent_adapter.runtimes.pi.spec import PiSpec
from aidev_agent_adapter.services.builtin_mcp import BUILTIN_NAME
from aidev_agent_adapter.services.config_sync import Snapshot
from aidev_agent_adapter.services.proxies import CredentialStore, ModelRoute, serve_model_proxy
from aidev_agent_adapter.services.proxies import model_proxy as proxy_mod
from aidev_agent_adapter.telemetry.otel import RelaySpanProcessor
from opentelemetry import context, trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

_FAKE_PI_RPC_SCRIPT = r"""
import json
import os
import time
import sys
from urllib.request import Request, urlopen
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
        if msg == "call_local_proxy":
            provider = json.loads((agent_dir / "models.json").read_text())["providers"]["bkaidev"]
            data = json.dumps({"model": "demo", "messages": []}).encode()
            for _ in range(2):
                with urlopen(Request(provider["baseUrl"] + "/chat/completions", data, {"Content-Type":"application/json"}), timeout=3) as response:
                    response.read()
        if msg in ("hang", "silent", "finish-race", "error-race"):
            continue
        emit({"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "plan"}})
        if msg.startswith("continue-"):
            emit({"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":f"{current_session.name}:{msg}"}})
            emit({"type":"agent_end"})
            continue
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
        if msg in ("finish-race", "error-race"):
            reason = "stop" if msg == "finish-race" else "error"
            emit({"type": "message_end", "message": {"role": "assistant", "stopReason": reason, "errorMessage": "quota"}})
            emit({"type": "agent_end"})
        elif msg == "hang":
            emit({"id": req_id, "type": "response", "command": "abort", "success": True})
            emit({"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"stale"}})
            time.sleep(2.1)
            emit({"type":"message_end","message":{"role":"assistant","stopReason":"aborted"}})
            time.sleep(0.1)
            emit({"type":"agent_end"})
            continue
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


@pytest.mark.parametrize(("support_vision", "expected_input"), [(True, ["text", "image"]), (False, ["text"])])
def test_pi_spec_renders_models_settings_and_sanitized_mcp(tmp_path, support_vision, expected_input):
    settings = _pi_settings(tmp_path)
    _configure_proxy_profile(settings, "http://127.0.0.1:44444/v1")

    spec = PiSpec()
    rendered_mcp = spec.render_mcp(
        {
            "docs": {
                "url": "https://mcp.example/v1",
                "headers": {"Authorization": "Bearer secret-tok"},
                "selected_tools": ["search_docs"],
            },
            "legacy_sse": {
                "url": "https://mcp.example/sse",
                "transport": "sse",
            },
            "muted": {
                "url": "https://mcp.example/muted",
                "selected_tools": [],
            },
            BUILTIN_NAME: {
                "url": "https://aidev-runtime.invalid/mcp",
            },
        }
    )
    assert rendered_mcp["docs"]["headers"] == {"Authorization": "Bearer secret-tok"}
    assert rendered_mcp["docs"]["transport"] == "streamable-http"
    assert rendered_mcp["docs"]["selectedTools"] == ["search_docs"]
    assert rendered_mcp["legacy_sse"]["transport"] == "sse"
    assert rendered_mcp["muted"]["enabled"] is False

    stage = tmp_path / "stage"
    stage.mkdir()
    bundle = Bundle(
        agent_code="demo",
        version="1.0.0",
        prompt="You are Pi.",
        model_code="deepseek-v3",
        support_vision=support_vision,
        mcp_servers=rendered_mcp,
    )
    spec.render_config(stage, stage, settings, bundle, rendered_mcp, shared=None)

    models_doc = json.loads((stage / "models.json").read_text(encoding="utf-8"))
    settings_doc = json.loads((stage / "settings.json").read_text(encoding="utf-8"))
    mcp_doc = json.loads((stage / "mcp.json").read_text(encoding="utf-8"))

    assert stat.S_IMODE((stage / "models.json").stat().st_mode) == 0o600
    assert models_doc["providers"]["bkaidev"]["baseUrl"] == "http://127.0.0.1:44444/v1"
    assert models_doc["providers"]["bkaidev"]["api"] == "openai-completions"
    assert models_doc["providers"]["bkaidev"]["apiKey"] == "local-proxy"
    assert models_doc["providers"]["bkaidev"]["models"] == [
        {"id": "deepseek-v3", "name": "deepseek-v3", "input": expected_input}
    ]
    assert settings_doc["defaultProvider"] == "bkaidev"
    assert settings_doc["defaultModel"] == "deepseek-v3"
    assert settings_doc["enableInstallTelemetry"] is False
    assert BUILTIN_NAME not in mcp_doc["mcpServers"]
    assert mcp_doc["mcpServers"]["docs"] == {
        "url": "https://mcp.example/v1",
        "transport": "streamable-http",
        "selectedTools": ["search_docs"],
    }
    assert mcp_doc["mcpServers"]["legacy_sse"] == {
        "url": "https://mcp.example/sse",
        "transport": "sse",
    }
    assert mcp_doc["mcpServers"]["muted"] == {
        "url": "https://mcp.example/muted",
        "transport": "streamable-http",
        "enabled": False,
    }
    assert "secret-tok" not in (stage / "mcp.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("terminal", ["agent_end", "agent_settled"])
def test_pi_aborted_message_waits_for_turn_terminal(terminal):
    journal = Mock()
    translator = pi_adapter_mod._PiEventTranslator(journal, "run", "thread", context.get_current())
    translator.stopping = True
    assert not translator.handle_record({"type": "message_end", "message": {"stopReason": "aborted"}})
    assert not translator.done
    journal.append.assert_not_called()
    assert translator.handle_record({"type": terminal})
    assert translator.error_code == "CANCELLED"
    assert translator.handle_record({"type": "agent_settled"})
    journal.append.assert_called_once()


async def test_pi_adapter_rpc_e2e_streams_agui_events_persists_session_and_records_spans(tmp_path, monkeypatch):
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

            # abort 到达时引擎已经自行结束，后续轮次仍可复用原会话。
            for race in ("finish-race", "error-race"):
                await adapter.submit(race, "thread-a", race)
                async with asyncio.timeout(3):
                    while adapter._active_run_id != race:
                        await asyncio.sleep(0.01)
                await adapter.cancel(race)
                terminal = adapter.journal.replay(race)[-1]["event"]
                if race == "finish-race":
                    assert terminal["type"] == "RUN_FINISHED"
                else:
                    assert terminal["code"] == "pi_model_error"
                following_id = f"after-{race}"
                await adapter.submit(following_id, "thread-a", "thinking_only")
                following = [item["event"] async for item in adapter.events(following_id)]
                assert following[-1]["type"] == "RUN_FINISHED"

            # 验证取消（abort）
            await adapter.submit("run-cancel", "thread-a", "hang")
            async with asyncio.timeout(3):
                while adapter._active_run_id != "run-cancel":
                    await asyncio.sleep(0.01)
            waiter = asyncio.create_task(adapter.cancel("run-cancel"))
            async with asyncio.timeout(1):
                while not adapter._active_translator.stopping:
                    await asyncio.sleep(0.01)
            assert adapter._active_translator.turn_state.user_stop_requested
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            await asyncio.gather(adapter.cancel("run-cancel"), adapter.cancel("run-cancel"))
            events_cancel = [item["event"] async for item in adapter.events("run-cancel")]
            assert events_cancel[-1]["type"] == "RUN_ERROR"
            assert events_cancel[-1]["code"] == "CANCELLED"
            assert not any(event["type"] == "TEXT_MESSAGE_CONTENT" for event in events_cancel)
            for run_id in ("continue-1", "continue-2"):
                await adapter.submit(run_id, "thread-a", run_id)
                await adapter.cancel("run-cancel")
                following = [item["event"] async for item in adapter.events(run_id)]
                assert following[-1]["type"] == "RUN_FINISHED"
                assert [e["delta"] for e in following if e["type"] == "TEXT_MESSAGE_CONTENT"] == [
                    f"session-1.jsonl:{run_id}"
                ]
            commands = [json.loads(line)["cmd"] for line in (pi_home / "rpc_trace.jsonl").read_text().splitlines()]
            assert commands.count("abort") == 3  # 两次终态竞态和一次主动停止

            await adapter.submit("queued", "thread-a", "hang")
            await adapter.cancel("queued")
            assert adapter.journal.replay("queued")[-1]["event"]["code"] == "CANCELLED_BEFORE_DISPATCH"

            await adapter.submit("silent", "thread-a", "silent")
            async with asyncio.timeout(3):
                while adapter._active_run_id != "silent":
                    await asyncio.sleep(0.01)
            monkeypatch.setattr(pi_adapter_mod, "_USER_CANCEL_GRACE", 0.1)
            await adapter.cancel("silent")
            assert adapter._process is None
            assert adapter.journal.replay("silent")[-1]["event"]["code"] == "EXECUTION_UNKNOWN"
            await adapter.submit("blocked", "thread-a", "thinking_only")
            blocked = [item["event"] async for item in adapter.events("blocked")]
            assert blocked[-1]["code"] == "SESSION_NOT_RECOVERABLE"
    finally:
        pi_adapter_mod.tracer = previous_tracer

    finished = exporter.get_finished_spans()
    phases = [s.name for s in finished if s.name.startswith("pi.rpc.")]
    assert {"pi.rpc.process.start", "pi.rpc.process.handshake", "pi.rpc.new_session", "pi.rpc.prompt.prepare"} <= set(
        phases
    )
    assert phases.count("pi.rpc.prompt.prepare") > phases.count("pi.rpc.new_session")
    assert "pi.rpc.prompt_to_first_model_request" not in phases
    tool_spans = [s for s in finished if s.name == "tool.execution"]
    assert len(tool_spans) == 5
    assert tool_spans[0].attributes["aidev.engine_code"] == "pi"
    assert tool_spans[0].attributes["gen_ai.operation.name"] == "execute_tool"
    assert tool_spans[0].attributes["gen_ai.tool.name"] == "read"
    assert tool_spans[0].attributes["gen_ai.tool.type"] == "function"

    exec_by_run = {s.attributes["aidev.run.id"]: s for s in finished if s.name == "agent.execution"}
    invoke_by_run = {s.attributes["aidev.run.id"]: s for s in finished if s.name.startswith("invoke_agent")}

    start, handshake = [s for s in finished if s.name in {"pi.rpc.process.start", "pi.rpc.process.handshake"}][:2]
    assert start.name == "pi.rpc.process.start" and handshake.name == "pi.rpc.process.handshake"
    assert start.parent == handshake.parent
    assert start.end_time <= handshake.start_time <= handshake.end_time <= invoke_by_run["run-1"].start_time
    for run, action in (("run-1", "new_session"), ("run-2", "new_session"), ("run-3", "switch_session")):
        invoke = invoke_by_run[run]
        prep, session = [s for s in finished if s.name.startswith("pi.rpc.") and s.parent == invoke.context]
        assert prep.name == "pi.rpc.prompt.prepare" and session.name == f"pi.rpc.{action}"
        assert (
            invoke.start_time
            <= prep.start_time
            <= prep.end_time
            <= session.start_time
            <= session.end_time
            <= invoke.end_time
        )

    assert exec_by_run["finish-race"].attributes["aidev.run.outcome"] == "completed"
    assert exec_by_run["error-race"].attributes["aidev.run.outcome"] == "pi_model_error"

    # 正常完成轮次：两层均为 OK 且 agent.status=completed
    assert exec_by_run["run-agent-end"].status.status_code == trace.StatusCode.OK
    assert exec_by_run["run-agent-end"].attributes["agent.status"] == "completed"
    assert exec_by_run["run-agent-end"].attributes["aidev.run.outcome"] == "completed"
    assert invoke_by_run["run-agent-end"].status.status_code == trace.StatusCode.OK

    # 模型报错终态：两层均须标记 ERROR，agent.status=failed，携带 error.type 与 outcome；关闭内容采集时不泄露原始错误正文
    assert exec_by_run["run-msg-err"].status.status_code == trace.StatusCode.ERROR
    assert exec_by_run["run-msg-err"].attributes["agent.status"] == "failed"
    assert exec_by_run["run-msg-err"].attributes["aidev.run.outcome"] == "pi_model_error"
    assert exec_by_run["run-msg-err"].attributes["error.type"] == "pi_model_error"
    assert "agent.error_message" not in exec_by_run["run-msg-err"].attributes
    assert exec_by_run["run-msg-err"].status.description == "pi_model_error"
    assert "quota exceeded" not in (exec_by_run["run-msg-err"].status.description or "")
    assert invoke_by_run["run-msg-err"].status.status_code == trace.StatusCode.ERROR
    assert invoke_by_run["run-msg-err"].attributes["error.type"] == "pi_model_error"
    assert invoke_by_run["run-msg-err"].status.description == "pi_model_error"
    assert "quota exceeded" not in (invoke_by_run["run-msg-err"].status.description or "")

    # 取消终态（若任务在取消前已进入执行体，两层均须标记 ERROR）
    if "run-cancel" in exec_by_run:
        assert exec_by_run["run-cancel"].status.status_code == trace.StatusCode.ERROR
        assert exec_by_run["run-cancel"].attributes["agent.status"] == "failed"
        assert invoke_by_run["run-cancel"].status.status_code == trace.StatusCode.ERROR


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
    assert model_spans[0].attributes["aidev.engine_code"] == "pi"
    assert model_spans[0].attributes["gen_ai.request.model"] == "deepseek-v3"


async def test_pi_build_command_isolates_extensions_and_skills(tmp_path):
    settings = _pi_settings(tmp_path)
    snap_dir = tmp_path / "snap"
    snap_dir.mkdir()
    (snap_dir / "models.json").write_text("{}", encoding="utf-8")
    (snap_dir / "settings.json").write_text("{}", encoding="utf-8")
    (snap_dir / "skills" / "demo-skill").mkdir(parents=True)
    (snap_dir / "skills" / "demo-skill" / "SKILL.md").write_text("---\nname: demo-skill\ndescription: demo\n---\n")

    pi_home = materialize_pi_home(settings.state_root, snap_dir)
    snapshot = Snapshot(path=snap_dir, revision="rev-1", engine=EngineType.PI, model_code="deepseek-v3")
    async with PiAdapter(settings, snapshot) as adapter:
        cmd = adapter._build_command(pi_home)
        ext_indices = [idx for idx, token in enumerate(cmd) if token == "--extension"]
        assert "--no-extensions" in cmd
        # 单一受管扩展入口串联上下文过滤、内置 MCP 与外部 MCP，避免跨扩展重名触发 Pi 退出
        assert [cmd[idx + 1] for idx in ext_indices] == [str(pi_home / "aidev-context.js")]
        assert (pi_home / "aidev-mcp.js").is_file()
        assert "--no-skills" in cmd
        assert cmd[cmd.index("--skill") + 1] == str(pi_home / "skills")

    # 无平台技能时仍传 --no-skills 阻断工作区 .pi/skills，且不传 --skill
    empty_snap = tmp_path / "snap-empty"
    empty_snap.mkdir()
    (empty_snap / "models.json").write_text("{}", encoding="utf-8")
    (empty_snap / "settings.json").write_text("{}", encoding="utf-8")
    (empty_snap / "skills").mkdir()
    pi_home_empty = materialize_pi_home(settings.state_root, empty_snap)
    empty_snapshot = Snapshot(path=empty_snap, revision="rev-2", engine=EngineType.PI, model_code="deepseek-v3")
    async with PiAdapter(settings, empty_snapshot) as adapter:
        cmd_empty = adapter._build_command(pi_home_empty)
        assert "--no-skills" in cmd_empty
        assert "--skill" not in cmd_empty


async def test_pi_adapter_subprocess_env_sets_managed_mcp_config_and_strips_on_symlink(
    tmp_path, monkeypatch, deployment_env
):
    env_dump = tmp_path / "captured_env.json"
    fake_pi = tmp_path / "fake_pi_env.py"
    fake_pi.write_text(
        f"""
import json, os, sys
from pathlib import Path
Path({json.dumps(str(env_dump))}).write_text(json.dumps({{
    "deployment": all(os.environ.get(k)==v for k,v in {deployment_env!r}.items()),
    "paths": os.environ.get("WORKSPACE")==os.getcwd() and os.environ.get("STORAGE_PATH")==str(Path(os.environ["HOME"]).parent/"engine-storage"),
    "identity": os.environ.get("BKAI_USERNAME")=="alice" and os.environ.get("TENANT_ID")=="default",
    "current": os.environ.get("ACCESS_TOKEN")=="tok-v1" and os.environ.get("MODE")=="pi-test",
    "AIDEV_PI_MCP_CONFIG": os.environ.get("AIDEV_PI_MCP_CONFIG"),
    "AIDEV_PI_TOOL_REGISTRY_URL": os.environ.get("AIDEV_PI_TOOL_REGISTRY_URL"),
}}), encoding="utf-8")
for raw in sys.stdin:
    req = json.loads(raw)
    if req.get("type") == "get_state":
        sys.stdout.write(json.dumps({{"id": req["id"], "type": "response", "command": "get_state", "success": True, "data": {{}}}}) + "\\n")
        sys.stdout.flush()
""",
        encoding="utf-8",
    )

    def make_env_case(case_name: str, tamper: str | None = None):
        case_dir = tmp_path / case_name
        settings = _pi_settings(case_dir)
        settings.subject_id = "alice"
        _configure_proxy_profile(settings, "http://127.0.0.1:44444/v1")
        settings.command = [sys.executable, str(fake_pi)]
        settings.engine_env["AIDEV_PI_MCP_CONFIG"] = "/tmp/inherited-untrusted.json"
        snap_dir = case_dir / "snap"
        snap_dir.mkdir(parents=True)
        spec = PiSpec()
        bundle = Bundle(agent_code="demo", version="1.0.0", model_code="deepseek-v3", mcp_servers={})
        spec.render_config(snap_dir, snap_dir, settings, bundle, {}, shared=None)
        snapshot = Snapshot(path=snap_dir, revision=f"rev-{case_name}", engine=EngineType.PI, model_code="deepseek-v3")
        return settings, snapshot, tamper

    # 1. 正常受管路径：覆盖继承值并指向 pi_home/mcp.json；ready 后处于窗口外拒绝写入（409），close 后端点停止监听
    settings, snapshot, _ = make_env_case("normal")
    snapshot.skill_env["MODE"] = "pi-test"
    async with PiAdapter(settings, snapshot) as adapter:
        await adapter.ready()
        captured = json.loads(env_dump.read_text(encoding="utf-8"))
        assert captured["current"] and captured["deployment"] and captured["paths"] and captured["identity"]
        assert captured["AIDEV_PI_MCP_CONFIG"] == str(settings.state_root / "pi-runtime" / "mcp.json")
        registry_url = captured["AIDEV_PI_TOOL_REGISTRY_URL"]
        assert registry_url and registry_url.startswith("http://127.0.0.1:")
        async with httpx.AsyncClient(trust_env=False) as client:
            resp = await client.post(registry_url, json={"builtinTools": [], "externalTools": []}, timeout=2)
            assert resp.status_code == 409
    async with httpx.AsyncClient(trust_env=False) as client:
        with pytest.raises(httpx.HTTPError):
            await client.post(registry_url, json={"builtinTools": [], "externalTools": []}, timeout=2)

    # 2 & 3. mcp.json 或 aidev-mcp.js 为软链时，必须剥离继承的 AIDEV_PI_MCP_CONFIG
    real_materialize = pi_adapter_mod.materialize_pi_home
    outside = tmp_path / "outside.txt"
    outside.write_text("{}", encoding="utf-8")
    for tamper_name in ("mcp.json", "aidev-mcp.js"):
        settings_t, snapshot_t, _ = make_env_case(f"tamper-{tamper_name}")

        def tampered_materialize(root, snap_path, mcp_urls=None, target=tamper_name):
            home = real_materialize(root, snap_path, mcp_urls)
            (home / target).unlink()
            (home / target).symlink_to(outside)
            return home

        monkeypatch.setattr(pi_adapter_mod, "materialize_pi_home", tampered_materialize)
        async with PiAdapter(settings_t, snapshot_t) as adapter:
            await adapter.ready()
            captured = json.loads(env_dump.read_text(encoding="utf-8"))
            assert captured["AIDEV_PI_MCP_CONFIG"] is None


async def test_pi_otel_external_mcp_attribution_tracks_runtime_rebuilds_and_collisions(tmp_path):
    """覆盖启动、new_session、switch_session 重建扩展后的工具增减与重名变化，防止旧表残留与内置误归因。"""
    server_code = "bk-itsm-flex-prod-bk-itsm-flex-prod-ticket-personal"
    tool_name = "get_ticket_info"
    qualified = f"{server_code}__{tool_name}"
    assert len(qualified) > 64

    alias_docs = _external_mcp_alias("docs", "search")
    alias_docs_suffixed = f"{alias_docs}_1"
    alias_ab_c = _external_mcp_alias("a__b", "c")
    alias_a_bc = _external_mcp_alias("a", "b__c")
    assert alias_ab_c != alias_a_bc

    # 启动时外部服务不可用（空表）；
    # 第 1 轮 new_session(thread-a)：外部 docs 恢复，未与内置重名，注册为 docs__search；
    # 第 2 轮 new_session(thread-b)：内置列表变化并占用 docs__search 与 alias_docs，外部 docs/search 退避到 _1 后缀，
    #   同时外部 a__b/c 与 a/b__c 跨服务重名消歧；
    # 第 3 轮 switch_session(thread-a)：外部服务掉线，仅剩内置 docs__search，不得残留前轮归因。
    reports_by_stage = {
        "startup": {"builtinTools": [], "externalTools": []},
        "new_1": {
            "builtinTools": [],
            "externalTools": [
                {"exposedName": "docs__search", "server": "docs", "tool": "search"},
                {"exposedName": qualified, "server": server_code, "tool": tool_name},
            ],
        },
        "new_2": {
            "builtinTools": ["docs__search", alias_docs],
            "externalTools": [
                {"exposedName": qualified, "server": server_code, "tool": tool_name},
                {"exposedName": alias_docs_suffixed, "server": "docs", "tool": "search"},
                {"exposedName": alias_ab_c, "server": "a__b", "tool": "c"},
                {"exposedName": alias_a_bc, "server": "a", "tool": "b__c"},
            ],
        },
        "switch_1": {
            "builtinTools": ["docs__search"],
            "externalTools": [],
        },
    }
    calls_by_prompt = {
        "turn-1": [("t1-docs", "docs__search"), ("t1-long", qualified)],
        "turn-2": [
            ("t2-builtin-docs", "docs__search"),
            ("t2-builtin-alias", alias_docs),
            ("t2-unassigned", "a__b__c"),
            ("t2-ext-suffixed", alias_docs_suffixed),
            ("t2-ext-ab", alias_ab_c),
            ("t2-ext-a", alias_a_bc),
            ("t2-ext-long", qualified),
        ],
        "turn-3": [("t3-builtin-only", "docs__search"), ("t3-stale-alias", alias_docs_suffixed)],
    }

    fake_pi = tmp_path / "fake_pi_registry.py"
    fake_pi.write_text(
        f"""
import json, os, sys, urllib.request
from pathlib import Path

REPORTS = {json.dumps(reports_by_stage)!r}
CALLS = {json.dumps(calls_by_prompt)!r}
REPORTS = json.loads(REPORTS)
CALLS = json.loads(CALLS)

def post_report(stage):
    req = urllib.request.Request(
        os.environ["AIDEV_PI_TOOL_REGISTRY_URL"],
        data=json.dumps(REPORTS[stage]).encode("utf-8"),
        headers={{"Content-Type": "application/json"}},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200

sessions_dir = Path(os.environ["PI_CODING_AGENT_DIR"]) / "sessions"
sessions_dir.mkdir(parents=True, exist_ok=True)
current_session = sessions_dir / "init.jsonl"
current_session.write_text("", encoding="utf-8")
new_count = 0
switch_count = 0

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
    sys.stdout.flush()

post_report("startup")

for raw in sys.stdin:
    req = json.loads(raw)
    cmd, rid = req.get("type"), req.get("id")
    if cmd == "get_state":
        emit({{"id": rid, "type": "response", "command": "get_state", "success": True, "data": {{"sessionFile": str(current_session)}}}})
    elif cmd == "new_session":
        new_count += 1
        current_session = sessions_dir / f"s-{{new_count}}.jsonl"
        current_session.write_text("", encoding="utf-8")
        post_report(f"new_{{new_count}}")
        emit({{"id": rid, "type": "response", "command": "new_session", "success": True, "data": {{"cancelled": False}}}})
    elif cmd == "switch_session":
        switch_count += 1
        current_session = Path(req["sessionPath"])
        post_report(f"switch_{{switch_count}}")
        emit({{"id": rid, "type": "response", "command": "switch_session", "success": True, "data": {{"cancelled": False}}}})
    elif cmd == "prompt":
        msg = req["message"]
        emit({{"id": rid, "type": "response", "command": "prompt", "success": True, "data": {{"disposition": "started"}}}})
        for cid, name in CALLS[msg]:
            emit({{"type": "tool_execution_start", "toolCallId": cid, "toolName": name, "args": {{}}}})
            emit({{"type": "tool_execution_end", "toolCallId": cid, "result": {{"ok": True}}, "isError": False}})
        emit({{"type": "agent_end"}})
""",
        encoding="utf-8",
    )

    settings = _pi_settings(tmp_path)
    _configure_proxy_profile(settings, "http://127.0.0.1:44444/v1")
    settings.command = [sys.executable, str(fake_pi)]
    snap_dir = tmp_path / "snap-otel"
    snap_dir.mkdir()
    spec = PiSpec()
    bundle = Bundle(agent_code="demo", version="1.0.0", model_code="deepseek-v3", mcp_servers={})
    spec.render_config(snap_dir, snap_dir, settings, bundle, {}, shared=None)
    snapshot = Snapshot(
        path=snap_dir,
        revision="rev-otel",
        engine=EngineType.PI,
        model_code="deepseek-v3",
        mcp_tool_bindings={
            server_code: {"transport": "streamable-http", "selected_tools": [tool_name]},
            "docs": {"transport": "streamable-http", "selected_tools": ["search"]},
            "a__b": {"transport": "streamable-http", "selected_tools": ["c"]},
            "a": {"transport": "sse", "selected_tools": ["b__c"]},
        },
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    previous_tracer = pi_adapter_mod.tracer
    pi_adapter_mod.tracer = provider.get_tracer(__name__)
    try:
        async with PiAdapter(settings, snapshot) as adapter:
            for run_id, thread_id, msg in (
                ("run-t1", "thread-a", "turn-1"),
                ("run-t2", "thread-b", "turn-2"),
                ("run-t3", "thread-a", "turn-3"),
            ):
                await adapter.submit(run_id, thread_id, msg)
                events = [item["event"] async for item in adapter.events(run_id)]
                assert events[-1]["type"] == "RUN_FINISHED"
    finally:
        pi_adapter_mod.tracer = previous_tracer

    by_call_id = {
        s.attributes["gen_ai.tool.call.id"]: s.attributes
        for s in exporter.get_finished_spans()
        if s.name == "tool.execution"
    }

    # 第 1 轮：恢复后的外部 docs__search 与长名准确归因
    assert by_call_id["t1-docs"]["tool.type"] == "mcp"
    assert by_call_id["t1-docs"]["mcp.server.name"] == "docs"
    assert by_call_id["t1-long"]["mcp.server.name"] == server_code

    # 第 2 轮：内置占用的 docs__search、基础别名及未分配 a__b__c 均不得打外部归因；外部 _1 后缀与消歧别名准确归因
    for cid in ("t2-builtin-docs", "t2-builtin-alias", "t2-unassigned"):
        assert "tool.type" not in by_call_id[cid]
        assert "mcp.server.name" not in by_call_id[cid]
    for cid, exp_server, exp_transport in (
        ("t2-ext-suffixed", "docs", "streamable-http"),
        ("t2-ext-ab", "a__b", "streamable-http"),
        ("t2-ext-a", "a", "sse"),
        ("t2-ext-long", server_code, "streamable-http"),
    ):
        assert by_call_id[cid]["tool.type"] == "mcp"
        assert by_call_id[cid]["mcp.server.name"] == exp_server
        assert by_call_id[cid]["mcp.transport"] == exp_transport
        assert by_call_id[cid]["mcp.method.name"] == "tools/call"

    # 第 3 轮：switch_session 后外部掉线，不得沿用前轮注册表误标内置或旧别名
    for cid in ("t3-builtin-only", "t3-stale-alias"):
        assert "tool.type" not in by_call_id[cid]
        assert "mcp.server.name" not in by_call_id[cid]


@pytest.mark.parametrize("failure_mode", ["missing", "rejected", "oversized"])
async def test_pi_otel_stops_inferring_without_valid_registry_report(tmp_path, failure_mode):
    """回报缺失、被拒（400）或超限（413）时停止静态推断，内置 docs__search 不得被误标为外部 MCP。"""
    fake_pi = tmp_path / f"fake_pi_{failure_mode}.py"
    fake_pi.write_text(
        f"""
import json, os, sys, urllib.error, urllib.request
from pathlib import Path

MODE = {failure_mode!r}
sessions_dir = Path(os.environ["PI_CODING_AGENT_DIR"]) / "sessions"
sessions_dir.mkdir(parents=True, exist_ok=True)
session_file = sessions_dir / "s1.jsonl"
session_file.write_text("", encoding="utf-8")

def send_bad_report():
    url = os.environ["AIDEV_PI_TOOL_REGISTRY_URL"]
    if MODE == "missing":
        return
    if MODE == "rejected":
        data = b'{{"builtinTools": "not-a-list"}}'
    else:
        data = json.dumps({{"builtinTools": ["x" * 100] * 3000, "externalTools": []}}).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={{"Content-Type": "application/json"}}, method="POST")
    try:
        urllib.request.urlopen(req, timeout=5)
        raise AssertionError("expected rejection")
    except urllib.error.HTTPError as exc:
        assert exc.code == (400 if MODE == "rejected" else 413)

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
    sys.stdout.flush()

send_bad_report()

for raw in sys.stdin:
    req = json.loads(raw)
    cmd, rid = req.get("type"), req.get("id")
    if cmd == "get_state":
        emit({{"id": rid, "type": "response", "command": "get_state", "success": True, "data": {{"sessionFile": str(session_file)}}}})
    elif cmd == "new_session":
        send_bad_report()
        emit({{"id": rid, "type": "response", "command": "new_session", "success": True, "data": {{"cancelled": False}}}})
    elif cmd == "prompt":
        emit({{"id": rid, "type": "response", "command": "prompt", "success": True, "data": {{"disposition": "started"}}}})
        emit({{"type": "tool_execution_start", "toolCallId": "call-builtin", "toolName": "docs__search", "args": {{}}}})
        emit({{"type": "tool_execution_end", "toolCallId": "call-builtin", "result": {{"ok": True}}, "isError": False}})
        emit({{"type": "agent_end"}})
""",
        encoding="utf-8",
    )

    settings = _pi_settings(tmp_path / failure_mode)
    _configure_proxy_profile(settings, "http://127.0.0.1:44444/v1")
    settings.command = [sys.executable, str(fake_pi)]
    snap_dir = tmp_path / f"snap-{failure_mode}"
    snap_dir.mkdir()
    spec = PiSpec()
    bundle = Bundle(agent_code="demo", version="1.0.0", model_code="deepseek-v3", mcp_servers={})
    spec.render_config(snap_dir, snap_dir, settings, bundle, {}, shared=None)
    snapshot = Snapshot(
        path=snap_dir,
        revision=f"rev-{failure_mode}",
        engine=EngineType.PI,
        model_code="deepseek-v3",
        mcp_tool_bindings={"docs": {"transport": "streamable-http", "selected_tools": ["search"]}},
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    previous_tracer = pi_adapter_mod.tracer
    pi_adapter_mod.tracer = provider.get_tracer(__name__)
    try:
        async with PiAdapter(settings, snapshot) as adapter:
            await adapter.submit(f"run-{failure_mode}", "thread-1", "go")
            events = [item["event"] async for item in adapter.events(f"run-{failure_mode}")]
            assert events[-1]["type"] == "RUN_FINISHED"
    finally:
        pi_adapter_mod.tracer = previous_tracer

    spans = [s for s in exporter.get_finished_spans() if s.name == "tool.execution"]
    assert len(spans) == 1
    assert spans[0].attributes["gen_ai.tool.name"] == "docs__search"
    assert "tool.type" not in spans[0].attributes
    assert "mcp.server.name" not in spans[0].attributes


async def test_pi_tool_registry_enforces_access_controls_and_atomic_single_acceptance(monkeypatch):
    """校验回报端点路径/Origin/方法拒绝、无效或超限请求不占用窗口、以及并发提交原子只接受一次且不被覆盖。"""
    async with _serve_tool_registry() as server, httpx.AsyncClient(trust_env=False) as client:
        base_url = server.url.rsplit("/", 1)[0]
        # 路径错误、Origin 伪造、查询串、非 POST 与关闭窗口均被拒绝
        assert (
            await client.post(f"{base_url}/wrong-token", json={"builtinTools": [], "externalTools": []})
        ).status_code == 403
        assert (
            await client.post(
                server.url,
                headers={"Origin": "https://evil.example"},
                json={"builtinTools": [], "externalTools": []},
            )
        ).status_code == 403
        assert (
            await client.post(f"{server.url}?x=1", json={"builtinTools": [], "externalTools": []})
        ).status_code == 403
        assert (await client.get(server.url)).status_code == 405
        assert (await client.post(server.url, json={"builtinTools": [], "externalTools": []})).status_code == 409

        # 窗口内：无效 JSON、非法结构与超限负载均被拒且不占用窗口
        server.begin_window()
        assert (
            await client.post(server.url, content=b"{bad", headers={"Content-Type": "application/json"})
        ).status_code == 400
        assert (await client.post(server.url, json={"builtinTools": "bad", "externalTools": []})).status_code == 400
        oversized = json.dumps({"builtinTools": ["a" * 100] * 3000, "externalTools": []}).encode("utf-8")
        assert (
            await client.post(server.url, content=oversized, headers={"Content-Type": "application/json"})
        ).status_code == 413

        # 构造真实并发读取交错：两个合法 POST 同时通过初检并进入 request.read()，仅先提交者 200，后者 409 且不覆盖
        entered = 0
        both_in_read = asyncio.Event()
        release_second = asyncio.Event()
        orig_read = pi_adapter_mod.web.BaseRequest.read

        async def synced_read(self):
            nonlocal entered
            raw = await orig_read(self)
            entered += 1
            if entered == 2:
                both_in_read.set()
            await both_in_read.wait()
            if b"second" in raw:
                await release_second.wait()
            else:
                asyncio.get_running_loop().call_soon(release_second.set)
            return raw

        monkeypatch.setattr(pi_adapter_mod.web.BaseRequest, "read", synced_read)
        r1, r2 = await asyncio.gather(
            client.post(server.url, json={"builtinTools": ["first"], "externalTools": []}),
            client.post(server.url, json={"builtinTools": ["second"], "externalTools": []}),
        )
        assert sorted([r1.status_code, r2.status_code]) == [200, 409]
        accepted = server.end_window()
        assert accepted is not None
        assert accepted.builtin_names == frozenset({"first"})


async def test_pi_cancelled_session_rebuild_isolates_late_registry_report(tmp_path):
    """new_session 发现工具中途取消后立即新建，应重置旧进程并隔离迟到的相反归属旧报告，确保新轮次归因准确。"""
    state_dir = tmp_path / "cancel-state"
    state_dir.mkdir()
    gen_file = state_dir / "gen.txt"
    entered_file = state_dir / "entered_new_session"
    old_url_file = state_dir / "old_registry_url.txt"
    late_status_file = state_dir / "late_post_status.txt"
    cmd_log = state_dir / "commands.jsonl"

    fake_pi = tmp_path / "fake_pi_cancel_rebuild.py"
    fake_pi.write_text(
        f"""
import json, os, sys, time, urllib.error, urllib.request
from pathlib import Path

STATE_DIR = Path({str(state_dir)!r})
GEN_FILE = Path({str(gen_file)!r})
ENTERED_FILE = Path({str(entered_file)!r})
OLD_URL_FILE = Path({str(old_url_file)!r})
LATE_STATUS_FILE = Path({str(late_status_file)!r})
CMD_LOG = Path({str(cmd_log)!r})

gen = int(GEN_FILE.read_text(encoding="utf-8")) + 1 if GEN_FILE.exists() else 1
GEN_FILE.write_text(str(gen), encoding="utf-8")

def log_cmd(cmd):
    with CMD_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"gen": gen, "cmd": cmd}}) + "\\n")

def post_json(url, payload):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={{"Content-Type": "application/json"}},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=3) as resp:
        return resp.status

sessions_dir = Path(os.environ["PI_CODING_AGENT_DIR"]) / "sessions"
sessions_dir.mkdir(parents=True, exist_ok=True)
session_file = sessions_dir / f"gen-{{gen}}.jsonl"
session_file.write_text("", encoding="utf-8")

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
    sys.stdout.flush()

assert post_json(os.environ["AIDEV_PI_TOOL_REGISTRY_URL"], {{"builtinTools": [], "externalTools": []}}) == 200

for raw in sys.stdin:
    req = json.loads(raw)
    cmd, rid = req.get("type"), req.get("id")
    log_cmd(cmd)
    if cmd == "get_state":
        emit({{"id": rid, "type": "response", "command": "get_state", "success": True, "data": {{"sessionFile": str(session_file)}}}})
    elif cmd == "new_session":
        if gen == 1:
            OLD_URL_FILE.write_text(os.environ["AIDEV_PI_TOOL_REGISTRY_URL"], encoding="utf-8")
            ENTERED_FILE.write_text("ready", encoding="utf-8")
            # 模拟外部 MCP 发现阻塞直至被取消并关闭 stdin / SIGTERM
            sys.stdin.read()
            sys.exit(0)
        old_url = OLD_URL_FILE.read_text(encoding="utf-8")
        assert old_url != os.environ["AIDEV_PI_TOOL_REGISTRY_URL"]
        # 模拟第一轮被取消进程迟到的相反归属报告（若未隔离会污染本轮归因）
        try:
            status = post_json(
                old_url,
                {{
                    "builtinTools": ["ext__run"],
                    "externalTools": [{{"exposedName": "docs__search", "server": "docs", "tool": "search"}}],
                }},
            )
            LATE_STATUS_FILE.write_text(f"unexpected:{{status}}", encoding="utf-8")
        except (urllib.error.URLError, OSError):
            LATE_STATUS_FILE.write_text("blocked", encoding="utf-8")
        # 本轮真实报告：docs__search 为内置工具，ext__run 为外部 SSE 工具
        assert (
            post_json(
                os.environ["AIDEV_PI_TOOL_REGISTRY_URL"],
                {{
                    "builtinTools": ["docs__search"],
                    "externalTools": [{{"exposedName": "ext__run", "server": "ext", "tool": "run"}}],
                }},
            )
            == 200
        )
        emit({{"id": rid, "type": "response", "command": "new_session", "success": True, "data": {{"cancelled": False}}}})
    elif cmd == "prompt":
        emit({{"id": rid, "type": "response", "command": "prompt", "success": True, "data": {{"disposition": "started"}}}})
        for cid, name in (("call-docs", "docs__search"), ("call-ext", "ext__run")):
            emit({{"type": "tool_execution_start", "toolCallId": cid, "toolName": name, "args": {{}}}})
            emit({{"type": "tool_execution_end", "toolCallId": cid, "result": {{"ok": True}}, "isError": False}})
        emit({{"type": "agent_end"}})
""",
        encoding="utf-8",
    )

    settings = _pi_settings(tmp_path / "cancel-root")
    _configure_proxy_profile(settings, "http://127.0.0.1:44444/v1")
    settings.command = [sys.executable, str(fake_pi)]
    snap_dir = tmp_path / "snap-cancel"
    snap_dir.mkdir()
    spec = PiSpec()
    bundle = Bundle(agent_code="demo", version="1.0.0", model_code="deepseek-v3", mcp_servers={})
    spec.render_config(snap_dir, snap_dir, settings, bundle, {}, shared=None)
    snapshot = Snapshot(
        path=snap_dir,
        revision="rev-cancel",
        engine=EngineType.PI,
        model_code="deepseek-v3",
        mcp_tool_bindings={
            "docs": {"transport": "streamable-http", "selected_tools": ["search"]},
            "ext": {"transport": "sse", "selected_tools": ["run"]},
        },
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    previous_tracer = pi_adapter_mod.tracer
    pi_adapter_mod.tracer = provider.get_tracer(__name__)
    bound_sessions: list[tuple[str, str, str]] = []
    try:
        async with PiAdapter(settings, snapshot) as adapter:
            adapter.set_session_bound_callback(lambda tid, rid, sid: bound_sessions.append((tid, rid, sid)))
            await adapter.ready()
            old_proc = adapter._process
            assert old_proc is not None

            await adapter.submit("run-cancel", "thread-cancel", "first")
            for _ in range(200):
                if entered_file.exists():
                    break
                await asyncio.sleep(0.02)
            assert entered_file.exists()

            await adapter.cancel("run-cancel")
            cancel_events = [item["event"] async for item in adapter.events("run-cancel")]
            assert cancel_events[-1]["type"] == "RUN_ERROR"
            assert old_proc.returncode is not None
            assert adapter._process is None
            assert adapter.journal.remote_session("thread-cancel") is None
            assert bound_sessions == []

            # 取消后立即新建会话，验证迟到旧报告被阻断且新轮次归因准确
            await adapter.submit("run-fresh", "thread-fresh", "second")
            fresh_events = [item["event"] async for item in adapter.events("run-fresh")]
            assert fresh_events[-1]["type"] == "RUN_FINISHED"
            assert adapter.journal.remote_session("thread-fresh") is not None
    finally:
        pi_adapter_mod.tracer = previous_tracer

    assert late_status_file.read_text(encoding="utf-8") == "blocked"
    logged = [json.loads(line) for line in cmd_log.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert not any(entry["gen"] == 1 and entry["cmd"] == "prompt" for entry in logged)

    by_call_id = {
        s.attributes["gen_ai.tool.call.id"]: s.attributes
        for s in exporter.get_finished_spans()
        if s.name == "tool.execution"
    }
    assert "tool.type" not in by_call_id["call-docs"]
    assert "mcp.server.name" not in by_call_id["call-docs"]
    assert by_call_id["call-ext"]["tool.type"] == "mcp"
    assert by_call_id["call-ext"]["mcp.server.name"] == "ext"
    assert by_call_id["call-ext"]["mcp.transport"] == "sse"
    assert by_call_id["call-ext"]["mcp.method.name"] == "tools/call"


@pytest.mark.parametrize("reject_mode", ["failed", "cancelled"])
async def test_pi_new_session_failure_and_cancellation_reject_dispatch_and_drop_stale_report(tmp_path, reject_mode):
    """new_session 返回失败或 cancelled 时拒绝派发 prompt、不绑定会话、关闭回报窗口，且后续成功重建不沿用失败报告。"""
    cmd_log = tmp_path / f"cmd_log_{reject_mode}.jsonl"
    fake_pi = tmp_path / f"fake_pi_new_session_{reject_mode}.py"
    fake_pi.write_text(
        f"""
import json, os, sys, urllib.request
from pathlib import Path

MODE = {reject_mode!r}
CMD_LOG = Path({str(cmd_log)!r})
sessions_dir = Path(os.environ["PI_CODING_AGENT_DIR"]) / "sessions"
sessions_dir.mkdir(parents=True, exist_ok=True)
current_session = sessions_dir / "init.jsonl"
current_session.write_text("", encoding="utf-8")
new_count = 0

def log_cmd(cmd):
    with CMD_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"cmd": cmd, "new_count": new_count}}) + "\\n")

def post_report(payload):
    req = urllib.request.Request(
        os.environ["AIDEV_PI_TOOL_REGISTRY_URL"],
        data=json.dumps(payload).encode("utf-8"),
        headers={{"Content-Type": "application/json"}},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
    sys.stdout.flush()

post_report({{"builtinTools": ["docs__search"], "externalTools": []}})

for raw in sys.stdin:
    req = json.loads(raw)
    cmd, rid = req.get("type"), req.get("id")
    log_cmd(cmd)
    if cmd == "get_state":
        emit({{"id": rid, "type": "response", "command": "get_state", "success": True, "data": {{"sessionFile": str(current_session)}}}})
    elif cmd == "new_session":
        new_count += 1
        if new_count == 1:
            # 模拟失败/取消前写入的脏报告：声明 docs__search 为外部工具，后续成功轮次绝不得沿用
            post_report({{"builtinTools": [], "externalTools": [{{"exposedName": "docs__search", "server": "docs", "tool": "search"}}]}})
            if MODE == "failed":
                emit({{"id": rid, "type": "response", "command": "new_session", "success": False, "error": "create failed"}})
            else:
                emit({{"id": rid, "type": "response", "command": "new_session", "success": True, "data": {{"cancelled": True}}}})
        elif new_count == 2:
            # 第二次成功重建故意不发送报告，验证不会沿用失败轮次缓存的脏报告
            current_session = sessions_dir / "s2.jsonl"
            current_session.write_text("", encoding="utf-8")
            emit({{"id": rid, "type": "response", "command": "new_session", "success": True, "data": {{"cancelled": False}}}})
        else:
            current_session = sessions_dir / f"s{{new_count}}.jsonl"
            current_session.write_text("", encoding="utf-8")
            post_report({{"builtinTools": [], "externalTools": [{{"exposedName": "ext__run", "server": "ext", "tool": "run"}}]}})
            emit({{"id": rid, "type": "response", "command": "new_session", "success": True, "data": {{"cancelled": False}}}})
    elif cmd == "prompt":
        msg = req["message"]
        emit({{"id": rid, "type": "response", "command": "prompt", "success": True, "data": {{"disposition": "started"}}}})
        cid, name = ("call-turn2", "docs__search") if msg == "turn-2" else ("call-turn3", "ext__run")
        emit({{"type": "tool_execution_start", "toolCallId": cid, "toolName": name, "args": {{}}}})
        emit({{"type": "tool_execution_end", "toolCallId": cid, "result": {{"ok": True}}, "isError": False}})
        emit({{"type": "agent_end"}})
""",
        encoding="utf-8",
    )

    settings = _pi_settings(tmp_path / f"root-{reject_mode}")
    _configure_proxy_profile(settings, "http://127.0.0.1:44444/v1")
    settings.command = [sys.executable, str(fake_pi)]
    snap_dir = tmp_path / f"snap-{reject_mode}"
    snap_dir.mkdir()
    spec = PiSpec()
    bundle = Bundle(agent_code="demo", version="1.0.0", model_code="deepseek-v3", mcp_servers={})
    spec.render_config(snap_dir, snap_dir, settings, bundle, {}, shared=None)
    snapshot = Snapshot(
        path=snap_dir,
        revision=f"rev-{reject_mode}",
        engine=EngineType.PI,
        model_code="deepseek-v3",
        mcp_tool_bindings={
            "docs": {"transport": "streamable-http", "selected_tools": ["search"]},
            "ext": {"transport": "sse", "selected_tools": ["run"]},
        },
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    previous_tracer = pi_adapter_mod.tracer
    pi_adapter_mod.tracer = provider.get_tracer(__name__)
    bound_sessions: list[tuple[str, str, str]] = []
    try:
        async with PiAdapter(settings, snapshot) as adapter:
            adapter.set_session_bound_callback(lambda tid, rid, sid: bound_sessions.append((tid, rid, sid)))
            # 1. new_session 失败/取消：不派发 prompt、不绑定会话、回报窗口已关闭
            await adapter.submit("run-bad", "thread-bad", "turn-1")
            bad_events = [item["event"] async for item in adapter.events("run-bad")]
            assert bad_events[-1]["type"] == "RUN_ERROR"
            assert adapter.journal.remote_session("thread-bad") is None
            assert adapter._current_thread_id != "thread-bad"
            assert bound_sessions == []
            logged_after_bad = [
                json.loads(line) for line in cmd_log.read_text(encoding="utf-8").splitlines() if line.strip()
            ]
            assert not any(entry["cmd"] == "prompt" for entry in logged_after_bad)
            assert adapter._tool_registry is not None
            async with httpx.AsyncClient(trust_env=False) as client:
                closed_resp = await client.post(
                    adapter._tool_registry.url,
                    json={"builtinTools": [], "externalTools": []},
                )
                assert closed_resp.status_code == 409

            # 2. 下一次成功重建（无报告）：不得沿用失败轮次的脏报告
            await adapter.submit("run-good-1", "thread-good-1", "turn-2")
            good1_events = [item["event"] async for item in adapter.events("run-good-1")]
            assert good1_events[-1]["type"] == "RUN_FINISHED"
            assert adapter.journal.remote_session("thread-good-1") is not None
            assert len(bound_sessions) == 1
            assert bound_sessions[0][0] == "thread-good-1"

            # 3. 再一次成功重建并提交有效报告：回报通道恢复正常并精确归因
            await adapter.submit("run-good-2", "thread-good-2", "turn-3")
            good2_events = [item["event"] async for item in adapter.events("run-good-2")]
            assert good2_events[-1]["type"] == "RUN_FINISHED"
    finally:
        pi_adapter_mod.tracer = previous_tracer

    by_call_id = {
        s.attributes["gen_ai.tool.call.id"]: s.attributes
        for s in exporter.get_finished_spans()
        if s.name == "tool.execution"
    }
    assert "tool.type" not in by_call_id["call-turn2"]
    assert "mcp.server.name" not in by_call_id["call-turn2"]
    assert by_call_id["call-turn3"]["tool.type"] == "mcp"
    assert by_call_id["call-turn3"]["mcp.server.name"] == "ext"
    assert by_call_id["call-turn3"]["mcp.transport"] == "sse"


@pytest.mark.parametrize("state_failure_mode", ["failed", "cancelled"])
async def test_pi_new_session_get_state_failure_and_cancellation_reset_process(tmp_path, state_failure_mode):
    """new_session 成功后 get_state 返回失败或等待期间被取消时，必须重置旧进程、丢弃旧报告、不派发且不绑定，下轮使用新进程。"""
    state_dir = tmp_path / f"get-state-{state_failure_mode}"
    state_dir.mkdir()
    gen_file = state_dir / "gen.txt"
    entered_file = state_dir / "entered_post_new_get_state"
    cmd_log = state_dir / "commands.jsonl"

    fake_pi = tmp_path / f"fake_pi_post_new_get_state_{state_failure_mode}.py"
    fake_pi.write_text(
        f"""
import json, os, sys, urllib.request
from pathlib import Path

MODE = {state_failure_mode!r}
GEN_FILE = Path({str(gen_file)!r})
ENTERED_FILE = Path({str(entered_file)!r})
CMD_LOG = Path({str(cmd_log)!r})

gen = int(GEN_FILE.read_text(encoding="utf-8")) + 1 if GEN_FILE.exists() else 1
GEN_FILE.write_text(str(gen), encoding="utf-8")

def log_cmd(cmd):
    with CMD_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"gen": gen, "cmd": cmd}}) + "\\n")

def post_report(payload):
    req = urllib.request.Request(
        os.environ["AIDEV_PI_TOOL_REGISTRY_URL"],
        data=json.dumps(payload).encode("utf-8"),
        headers={{"Content-Type": "application/json"}},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200

sessions_dir = Path(os.environ["PI_CODING_AGENT_DIR"]) / "sessions"
sessions_dir.mkdir(parents=True, exist_ok=True)
session_file = sessions_dir / f"gen-{{gen}}.jsonl"
session_file.write_text("", encoding="utf-8")
get_state_count = 0

def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
    sys.stdout.flush()

post_report({{"builtinTools": [], "externalTools": []}})

for raw in sys.stdin:
    req = json.loads(raw)
    cmd, rid = req.get("type"), req.get("id")
    log_cmd(cmd)
    if cmd == "get_state":
        get_state_count += 1
        if gen == 1 and get_state_count >= 2:
            if MODE == "failed":
                emit({{"id": rid, "type": "response", "command": "get_state", "success": False, "error": "state unavailable"}})
                continue
            ENTERED_FILE.write_text("waiting", encoding="utf-8")
            sys.stdin.read()
            sys.exit(0)
        emit({{"id": rid, "type": "response", "command": "get_state", "success": True, "data": {{"sessionFile": str(session_file)}}}})
    elif cmd == "new_session":
        if gen == 1:
            # 第一轮 new_session 本身成功并提交了相反归属的报告，后续 get_state 失败/取消必须让该报告失效并重置进程
            post_report({{"builtinTools": ["ext__run"], "externalTools": [{{"exposedName": "docs__search", "server": "docs", "tool": "search"}}]}})
        else:
            post_report({{"builtinTools": ["docs__search"], "externalTools": [{{"exposedName": "ext__run", "server": "ext", "tool": "run"}}]}})
        emit({{"id": rid, "type": "response", "command": "new_session", "success": True, "data": {{"cancelled": False}}}})
    elif cmd == "prompt":
        emit({{"id": rid, "type": "response", "command": "prompt", "success": True, "data": {{"disposition": "started"}}}})
        for cid, name in (("call-docs", "docs__search"), ("call-ext", "ext__run")):
            emit({{"type": "tool_execution_start", "toolCallId": cid, "toolName": name, "args": {{}}}})
            emit({{"type": "tool_execution_end", "toolCallId": cid, "result": {{"ok": True}}, "isError": False}})
        emit({{"type": "agent_end"}})
""",
        encoding="utf-8",
    )

    settings = _pi_settings(tmp_path / f"root-gs-{state_failure_mode}")
    _configure_proxy_profile(settings, "http://127.0.0.1:44444/v1")
    settings.command = [sys.executable, str(fake_pi)]
    snap_dir = tmp_path / f"snap-gs-{state_failure_mode}"
    snap_dir.mkdir()
    spec = PiSpec()
    bundle = Bundle(agent_code="demo", version="1.0.0", model_code="deepseek-v3", mcp_servers={})
    spec.render_config(snap_dir, snap_dir, settings, bundle, {}, shared=None)
    snapshot = Snapshot(
        path=snap_dir,
        revision=f"rev-gs-{state_failure_mode}",
        engine=EngineType.PI,
        model_code="deepseek-v3",
        mcp_tool_bindings={
            "docs": {"transport": "streamable-http", "selected_tools": ["search"]},
            "ext": {"transport": "sse", "selected_tools": ["run"]},
        },
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    previous_tracer = pi_adapter_mod.tracer
    pi_adapter_mod.tracer = provider.get_tracer(__name__)
    bound_sessions: list[tuple[str, str, str]] = []
    try:
        async with PiAdapter(settings, snapshot) as adapter:
            adapter.set_session_bound_callback(lambda tid, rid, sid: bound_sessions.append((tid, rid, sid)))
            await adapter.ready()
            old_proc = adapter._process
            assert old_proc is not None
            old_pid = old_proc.pid

            await adapter.submit("run-gs-bad", "thread-gs-bad", "first")
            if state_failure_mode == "cancelled":
                for _ in range(200):
                    if entered_file.exists():
                        break
                    await asyncio.sleep(0.02)
                assert entered_file.exists()
                await adapter.cancel("run-gs-bad")

            bad_events = [item["event"] async for item in adapter.events("run-gs-bad")]
            assert bad_events[-1]["type"] == "RUN_ERROR"
            assert old_proc.returncode is not None
            assert adapter._process is None
            assert adapter._registered_tools is None
            assert adapter._current_thread_id is None
            assert adapter.journal.remote_session("thread-gs-bad") is None
            assert bound_sessions == []

            # 后续请求使用全新进程完成重建与执行，且旧进程报告已失效
            await adapter.submit("run-gs-next", "thread-gs-next", "second")
            next_events = [item["event"] async for item in adapter.events("run-gs-next")]
            assert next_events[-1]["type"] == "RUN_FINISHED"
            assert adapter._process is not None
            assert adapter._process.pid != old_pid
            assert len(bound_sessions) == 1
            assert bound_sessions[0][0] == "thread-gs-next"
            assert "gen-2.jsonl" in bound_sessions[0][2]
    finally:
        pi_adapter_mod.tracer = previous_tracer

    assert int(gen_file.read_text(encoding="utf-8")) == 2
    logged = [json.loads(line) for line in cmd_log.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert not any(entry["gen"] == 1 and entry["cmd"] == "prompt" for entry in logged)

    by_call_id = {
        s.attributes["gen_ai.tool.call.id"]: s.attributes
        for s in exporter.get_finished_spans()
        if s.name == "tool.execution"
    }
    assert "tool.type" not in by_call_id["call-docs"]
    assert "mcp.server.name" not in by_call_id["call-docs"]
    assert by_call_id["call-ext"]["tool.type"] == "mcp"
    assert by_call_id["call-ext"]["mcp.server.name"] == "ext"
    assert by_call_id["call-ext"]["mcp.transport"] == "sse"


def test_pi_offline_env_and_telemetry_defaults_preserve_overrides(tmp_path):
    launcher = PiLauncher()
    default_settings = _pi_settings(tmp_path)
    launcher.configure_settings(default_settings)
    assert default_settings.engine_env == {
        "PI_OFFLINE": "1",
        "PI_SKIP_VERSION_CHECK": "1",
        "PI_TELEMETRY": "0",
        "DO_NOT_TRACK": "1",
    }

    override_settings = _pi_settings(tmp_path)
    override_settings.engine_env = {"PI_OFFLINE": "0", "PI_TELEMETRY": "1"}
    override_settings.native_config["settings"] = {"enableInstallTelemetry": True}
    launcher.configure_settings(override_settings)
    _configure_proxy_profile(override_settings, "http://127.0.0.1:44444/v1")
    assert override_settings.engine_env == {
        "PI_OFFLINE": "0",
        "PI_SKIP_VERSION_CHECK": "1",
        "PI_TELEMETRY": "1",
        "DO_NOT_TRACK": "1",
    }
    stage = tmp_path / "override-stage"
    stage.mkdir()
    bundle = Bundle(agent_code="demo", version="1.0.0", prompt="", model_code="deepseek-v3")
    PiSpec().render_config(stage, stage, override_settings, bundle, {}, shared=None)
    assert json.loads((stage / "settings.json").read_text(encoding="utf-8"))["enableInstallTelemetry"] is True


@pytest.mark.parametrize("raw_settings", ["invalid", None, ["bad"]])
def test_pi_spec_handles_non_dict_settings_section(tmp_path, raw_settings):
    settings = _pi_settings(tmp_path)
    settings.platform_model = False
    settings.native_config = {"settings": raw_settings}
    stage = tmp_path / "malformed-stage"
    stage.mkdir()
    bundle = Bundle(agent_code="demo", version="1.0.0", prompt="")
    PiSpec().render_config(stage, stage, settings, bundle, {}, shared=None)
    assert json.loads((stage / "settings.json").read_text(encoding="utf-8")) == {"enableInstallTelemetry": False}


@pytest.mark.parametrize(("error", "reason"), [(TimeoutError, "TimeoutError"), (asyncio.CancelledError, "cancelled")])
def test_rpc_phase_propagates_failure_without_payload(monkeypatch, error, reason):
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(pi_adapter_mod, "tracer", provider.get_tracer(__name__))
    with pytest.raises(error), pi_adapter_mod._rpc_phase("new_session"):
        raise error("private payload")
    (phase,) = exporter.get_finished_spans()
    assert phase.status.status_code == trace.StatusCode.ERROR
    assert phase.status.description == reason
    assert not phase.events and "private payload" not in phase.to_json()


async def test_pi_first_request_relay(tmp_path, monkeypatch):
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    relay = RelaySpanProcessor()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    provider.add_span_processor(relay)
    monkeypatch.setattr(pi_adapter_mod, "tracer", provider.get_tracer(__name__))
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)
    calls = []

    def upstream(request):
        calls.append(time.time_ns())
        return httpx.Response(200, json={"choices": []})

    async with serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, url):
        await proxy.client.aclose()
        proxy.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        settings = _pi_settings(tmp_path)
        _configure_proxy_profile(settings, url)
        script = tmp_path / "fake_pi.py"
        script.write_text(_FAKE_PI_RPC_SCRIPT, encoding="utf-8")
        settings.command = [sys.executable, str(script)]
        stage = tmp_path / "snapshot"
        stage.mkdir()
        bundle = Bundle(agent_code="demo", version="1.0.0", prompt="", model_code="demo")
        PiSpec().render_config(stage, stage, settings, bundle, {}, shared=None)
        snapshot = Snapshot(path=stage, revision="rev", engine=EngineType.PI, model_code="demo")
        async with PiAdapter(settings, snapshot) as adapter:
            proxy.route = ModelRoute(settings=settings, model="demo", trace_parent=adapter.trace_parent)
            await adapter.submit("first", "thread", "call_local_proxy")
            events = [item["event"] async for item in adapter.events("first")]
            assert events[-1]["type"] == "RUN_FINISHED"
    spans = exporter.get_finished_spans()
    (invoke,) = [s for s in spans if s.name.startswith("invoke_agent ")]
    (session,) = [s for s in spans if s.name == "pi.rpc.new_session"]
    (phase,) = [s for s in spans if s.name == "pi.rpc.prompt_to_first_model_request"]
    assert session.parent == phase.parent == invoke.context
    assert len(calls) == 2 and session.end_time <= phase.start_time <= phase.end_time <= calls[0]
    (record,) = [r for r in relay.drain(100) if r["name"] == phase.name]
    assert record["parent_span_id"] == trace.format_span_id(invoke.context.span_id)
    assert record["start_ns"] == phase.start_time and record["end_ns"] == phase.end_time
    assert not record["attributes"]
