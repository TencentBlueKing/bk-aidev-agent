"""四类核心 Span 对齐、SSE 下游断连恢复与多 OTEL 并发上报专项测试。"""

from __future__ import annotations

import asyncio
import base64
import json
import threading
from contextlib import suppress
from unittest.mock import Mock

import httpx
import pytest
from acp.schema import ToolCallProgress, ToolCallStart
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.protocols.models import Settings
from aidev_agent_adapter.services.config_sync import Snapshot
from aidev_agent_adapter.services.proxies import ModelRoute, model_proxy, serve_model_proxy
from aidev_agent_adapter.services.proxies.chat_telemetry import _MAX_CHOICE_INDEX_TRACKING, ChatResponseObserver
from aidev_agent_adapter.telemetry import otel
from aidev_agent_adapter.telemetry.genai_contract import DEFAULT_MAX_OUTPUT_LENGTH, MODEL_PROXY_SCOPE_NAME
from aidev_agent_adapter.telemetry.hermes_tools import HermesToolSpans
from aidev_agent_adapter.telemetry.platform_otlp import (
    PlatformTraceTarget,
    parse_platform_trace_targets,
)
from aidev_agent_adapter.telemetry.turn_context import (
    TurnTelemetryState,
    build_trusted_tools_from_snapshot,
)
from aidev_agent_adapter.telemetry.turn_spans import open_turn_spans
from aiohttp import web
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


def _make_settings(tmp_path) -> Settings:
    return Settings(
        endpoint="https://platform.example",
        agent_code="ai-benny-313-01",
        agent_app_code="ai-benny-313-01",
        tenant_id="system",
        access_token="tok",
        version="0.1.0",
        engine=EngineType.HERMES,
        root=tmp_path,
        platform_model=True,
    )


def _make_snapshot(tmp_path) -> Snapshot:
    return Snapshot(
        path=tmp_path,
        revision="a" * 64,
        engine="hermes",
        model_code="deepseek-v3",
        agent_id="99",
        agent_name="Benny Agent",
        agent_type="third_party",
        service_catalogue="ops/demo",
        updated_by="alice",
        agent_description="demo agent",
        mcp_tool_bindings={
            "job": {
                "transport": "streamable_http",
                "selected_tools": ["query_status"],
            }
        },
    )


def test_parse_platform_trace_targets_supports_single_and_multi_target_payloads():
    single = base64.b64encode(
        json.dumps({"otel_url": "https://plat-1.example:4317", "otel_token": "tok-1"}).encode()
    ).decode()
    assert parse_platform_trace_targets(single) == (
        PlatformTraceTarget("https://plat-1.example:4317", "tok-1", "grpc", capture_content=False),
    )

    multi = base64.b64encode(
        json.dumps(
            {
                "otel_url": "https://plat-1.example:4317",
                "otel_token": "tok-1",
                "targets": [
                    {"endpoint": "https://plat-1.example:4317/", "token": "tok-1", "protocol": "grpc"},
                    {
                        "endpoint": "https://plat-2.example:4318",
                        "token": "tok-2",
                        "protocol": "http",
                        "capture_content": True,
                    },
                ],
            }
        ).encode()
    ).decode()
    assert parse_platform_trace_targets(multi) == (
        PlatformTraceTarget("https://plat-1.example:4317", "tok-1", "grpc", capture_content=False),
        PlatformTraceTarget("https://plat-2.example:4318", "tok-2", "http", capture_content=True),
    )


async def test_four_core_spans_alignment_and_sse_downstream_close_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("AIDEV_OTEL_CAPTURE_CONTENT", "true")
    monkeypatch.setenv(
        "AIDEV_TRACE_IDENTITY",
        json.dumps(
            {
                "aidev.agent.code": "ai-benny-313-01",
                "aidev.username": "alice",
                "aidev.engine.code": "hermes",
                "aidev.engine.version": "0.1.0",
                "aidev.sandbox.id": 43,
            }
        ),
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(model_proxy, "_TRACER", provider.get_tracer(MODEL_PROXY_SCOPE_NAME))
    monkeypatch.setattr("aidev_agent_adapter.telemetry.hermes_tools.trace.get_tracer", provider.get_tracer)

    settings = _make_settings(tmp_path)
    snapshot = _make_snapshot(tmp_path)

    sse_payload = (
        b'data: {"id":"cmpl-1","model":"deepseek-v3-served","choices":[{"index":0,"delta":{"role":"assistant",'
        b'"tool_calls":[{"index":0,"id":"call_abc123","type":"function",'
        b'"function":{"name":"job__query_status","arguments":"{\\"id\\":1}"}}]}}]}\n\n'
        b'data: {"id":"cmpl-1","model":"deepseek-v3-served","choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}],'
        b'"usage":{"prompt_tokens":120,"completion_tokens":45,"total_tokens":165}}\n\n'
        b"data: [DONE]\n\n"
    )

    def upstream(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=sse_payload, headers={"Content-Type": "text/event-stream"})

    # Simulate Hermes closing its local socket right as write_eof runs after [DONE].
    original_write_eof = web.StreamResponse.write_eof

    async def reset_on_eof(self, data: bytes = b"") -> None:
        await original_write_eof(self, data)
        raise ConnectionResetError("Cannot write to closing transport")

    monkeypatch.setattr(web.StreamResponse, "write_eof", reset_on_eof)

    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, base_url),
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as upstream_client,
        httpx.AsyncClient() as caller,
    ):
        proxy.client = upstream_client
        with open_turn_spans(
            tracer=tracer,
            engine_code="hermes",
            run_id="run-1",
            thread_id="sess-1",
            user_input="查一下作业状态",
            settings=settings,
            snapshot=snapshot,
            trusted_tools=build_trusted_tools_from_snapshot(snapshot),
        ) as turn_handle:
            parent_ctx = otel_context.get_current()
            proxy.route = ModelRoute(
                settings=settings,
                model="deepseek-v3",
                trace_parent=lambda _s: parent_ctx,
                agent_id=snapshot.agent_id,
                agent_name=snapshot.agent_name,
            )
            resp = await caller.post(
                f"{base_url}/chat/completions",
                json={
                    "model": "deepseek-v3",
                    "stream": True,
                    "messages": [{"role": "user", "content": "查一下作业状态"}],
                },
            )
            assert resp.status_code == 200

            tools = HermesToolSpans(parent_ctx, turn_state=turn_handle.turn_telemetry)
            tools.observe(
                ToolCallStart(
                    session_update="tool_call",
                    tool_call_id="call_abc123",
                    title="query",
                    kind="execute",
                    status="in_progress",
                )
            )
            tools.observe(
                ToolCallProgress(
                    session_update="tool_call_update",
                    tool_call_id="call_abc123",
                    status="completed",
                    raw_output={"ok": True},
                )
            )
            turn_handle.turn_telemetry.append_assistant_text("作业运行正常")
            turn_handle.mark_completed(outcome="completed")

    spans = {s.name: s for s in exporter.get_finished_spans()}
    assert set(spans) == {
        "agent.execution",
        "invoke_agent ai-benny-313-01",
        "chat_model.generate",
        "tool.execution",
    }

    exec_span = spans["agent.execution"]
    invoke_span = spans["invoke_agent ai-benny-313-01"]
    chat_span = spans["chat_model.generate"]
    tool_span = spans["tool.execution"]
    invoke_span_id_hex = format(invoke_span.context.span_id, "016x")

    # 1. agent.execution
    assert exec_span.kind == trace.SpanKind.SERVER
    assert exec_span.status.status_code == trace.StatusCode.OK
    assert exec_span.attributes["agent.info.id"] == "99"
    assert exec_span.attributes["agent.info.code"] == "ai-benny-313-01"
    assert exec_span.attributes["agent.info.name"] == "Benny Agent"
    assert exec_span.attributes["agent.info.type"] == "third_party"
    assert exec_span.attributes["agent.info.service_catalogue"] == "ops/demo"
    assert exec_span.attributes["agent.info.updated_by"] == "alice"
    assert exec_span.attributes["agent.session.session_code"] == "sess-1"
    assert exec_span.attributes["agent.session.executor"] == "alice"
    assert exec_span.attributes["agent.session.input"] == "查一下作业状态"
    assert exec_span.attributes["agent.session.total_input_tokens"] == 120
    assert exec_span.attributes["agent.session.total_output_tokens"] == 45
    assert exec_span.attributes["agent.session.total_tokens"] == 165
    assert exec_span.attributes["agent.status"] == "completed"
    assert exec_span.attributes["gen_ai.conversation.id"] == "sess-1"
    assert type(exec_span.attributes["agent.session.start_time_unix_nano"]) is int
    assert type(exec_span.attributes["agent.end_time_unix_nano"]) is int

    # 2. invoke_agent ai-benny-313-01
    assert invoke_span.kind == trace.SpanKind.INTERNAL
    assert invoke_span.parent.span_id == exec_span.context.span_id
    assert invoke_span.status.status_code == trace.StatusCode.OK
    assert invoke_span.attributes["gen_ai.operation.name"] == "invoke_agent"
    assert invoke_span.attributes["gen_ai.agent.id"] == "99"
    assert invoke_span.attributes["gen_ai.agent.name"] == "Benny Agent"
    assert invoke_span.attributes["gen_ai.agent.description"] == "demo agent"
    assert invoke_span.attributes["chain.type"] == "workflow"
    assert invoke_span.attributes["chain.is_top_level"] is True
    assert invoke_span.attributes["entity.path"] == ""
    assert "agent.conversation_root_span_id" not in invoke_span.attributes
    assert "查一下作业状态" in invoke_span.attributes["gen_ai.input.messages"]
    assert "作业运行正常" in invoke_span.attributes["gen_ai.output.messages"]

    # 3. chat_model.generate (recovered from downstream EOF reset)
    assert chat_span.kind == trace.SpanKind.CLIENT
    assert chat_span.parent.span_id == invoke_span.context.span_id
    assert chat_span.status.status_code == trace.StatusCode.OK
    assert chat_span.attributes["agent.conversation_root_span_id"] == invoke_span_id_hex
    assert chat_span.attributes["gen_ai.agent.id"] == "99"
    assert chat_span.attributes["gen_ai.request.reasoning.level"] == ""
    assert chat_span.attributes["gen_ai.response.status"] == "completed"
    assert "error.type" not in chat_span.attributes

    # 4. tool.execution (restored gen_ai.tool.name, tool.name, and mcp.*)
    assert tool_span.kind == trace.SpanKind.INTERNAL
    assert tool_span.parent.span_id == invoke_span.context.span_id
    assert tool_span.status.status_code == trace.StatusCode.OK
    assert tool_span.attributes["agent.conversation_root_span_id"] == invoke_span_id_hex
    assert tool_span.attributes["gen_ai.agent.id"] == "99"
    assert tool_span.attributes["gen_ai.tool.call.id"] == "call_abc123"
    assert tool_span.attributes["aidev.tool.call_id.source"] == "model_matched"
    assert tool_span.attributes["gen_ai.tool.name"] == "job__query_status"
    assert tool_span.attributes["tool.name"] == "job__query_status"
    assert tool_span.attributes["tool.type"] == "mcp"
    assert tool_span.attributes["mcp.server.name"] == "job"
    assert tool_span.attributes["mcp.method.name"] == "tools/call"
    assert tool_span.attributes["mcp.transport"] == "streamable_http"


async def test_multi_otel_simultaneous_fanout_with_fault_isolation_and_per_target_content(tmp_path, monkeypatch):
    monkeypatch.delenv("AIDEV_OTEL_CAPTURE_CONTENT", raising=False)
    provider = TracerProvider()
    relay = otel.RelaySpanProcessor()
    provider.add_span_processor(relay)
    monkeypatch.setattr(otel, "_relay", relay)

    plat_primary_spans = []
    plat_secondary_spans = []
    app_apm_spans = []

    plat_primary = PlatformTraceTarget("https://plat-1.invalid:4317", "tok-p1", "grpc", capture_content=False)
    plat_secondary_failing = PlatformTraceTarget("https://plat-2.invalid:4317", "tok-p2", "grpc", capture_content=False)
    app_apm = PlatformTraceTarget("https://app-apm.invalid:4317", "tok-app", "grpc", capture_content=True)
    app_dup_of_plat = PlatformTraceTarget("https://plat-1.invalid:4317/", "tok-p1", "grpc", capture_content=True)

    exp_p1 = Mock()
    exp_p1.export.side_effect = lambda spans: (plat_primary_spans.extend(spans), SpanExportResult.SUCCESS)[1]
    exp_p2 = Mock()
    exp_p2.export.side_effect = RuntimeError("collector unreachable")
    exp_app = Mock()
    exp_app.export.side_effect = lambda spans: (app_apm_spans.extend(spans), SpanExportResult.SUCCESS)[1]

    def fake_create(target: PlatformTraceTarget, *, public_apm: bool):
        if target == plat_primary:
            return exp_p1
        if target == plat_secondary_failing:
            return exp_p2
        if target == app_apm:
            return exp_app
        if target == app_dup_of_plat:
            return Mock(export=lambda spans: (plat_secondary_spans.extend(spans), SpanExportResult.SUCCESS)[1])
        raise AssertionError(f"unexpected target {target}")

    monkeypatch.setattr(otel, "create_platform_exporter", fake_create)
    tracer = provider.get_tracer(__name__)
    settings = _make_settings(tmp_path)
    snapshot = _make_snapshot(tmp_path)

    async with (
        otel.platform_engine_export((plat_primary, plat_secondary_failing)),
        otel.extra_otel_export((app_apm, app_dup_of_plat)),
    ):
        with open_turn_spans(
            tracer=tracer,
            engine_code="hermes",
            run_id="run-m",
            thread_id="sess-m",
            user_input="Bearer secret-token-123456789 hello",
            settings=settings,
            snapshot=snapshot,
        ) as handle:
            with tracer.start_as_current_span(
                "chat_model.generate",
                kind=trace.SpanKind.CLIENT,
                attributes={
                    "aidev.engine.code": "hermes",
                    "gen_ai.operation.name": "chat",
                    "gen_ai.input.messages": '[{"role":"user","parts":[{"type":"text","content":"hi"}]}]',
                },
            ):
                pass
            with tracer.start_as_current_span(
                "tool.execution",
                kind=trace.SpanKind.INTERNAL,
                attributes={
                    "aidev.engine.code": "hermes",
                    "gen_ai.operation.name": "execute_tool",
                    "gen_ai.tool.name": "bash",
                },
            ):
                pass
            handle.turn_telemetry.append_assistant_text("done")
            handle.mark_completed()

    expected_names = {
        "agent.execution",
        "invoke_agent ai-benny-313-01",
        "chat_model.generate",
        "tool.execution",
    }
    assert {s.name for s in plat_primary_spans} == expected_names
    assert {s.name for s in app_apm_spans} == expected_names
    # Duplicate target (same endpoint/protocol/token as plat_primary) must not get double-sent.
    assert plat_secondary_spans == []
    # Failing secondary exporter must have been attempted without blocking healthy targets.
    assert exp_p2.export.called

    # Per-target capture_content isolation:
    p1_exec = next(s for s in plat_primary_spans if s.name == "agent.execution")
    app_exec = next(s for s in app_apm_spans if s.name == "agent.execution")
    assert "agent.session.input" not in p1_exec.attributes
    assert "agent.session.input" in app_exec.attributes
    assert "secret-token-123456789" not in app_exec.attributes["agent.session.input"]
    assert "[REDACTED]" in app_exec.attributes["agent.session.input"]

    p1_invoke = next(s for s in plat_primary_spans if s.name == "invoke_agent ai-benny-313-01")
    app_invoke = next(s for s in app_apm_spans if s.name == "invoke_agent ai-benny-313-01")
    assert "gen_ai.input.messages" not in p1_invoke.attributes
    assert "gen_ai.output.messages" not in p1_invoke.attributes
    assert "gen_ai.input.messages" in app_invoke.attributes
    assert "gen_ai.output.messages" in app_invoke.attributes


async def test_midstream_downstream_disconnect_still_marks_chat_failed(tmp_path, monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(model_proxy, "_TRACER", provider.get_tracer(MODEL_PROXY_SCOPE_NAME))
    settings = _make_settings(tmp_path)

    class MidStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"id":"c1","choices":[{"index":0,"delta":{"content":"partial"}}]}\n\n'
            yield b'data: {"id":"c1","choices":[{"index":0,"delta":{"content":"more"}}]}\n\n'

    def upstream(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=MidStream(), headers={"Content-Type": "text/event-stream"})

    writes = {"count": 0}
    original_write = web.StreamResponse.write

    async def fail_on_second_write(self, data: bytes) -> None:
        writes["count"] += 1
        if writes["count"] >= 2:
            raise ConnectionResetError("client aborted mid-stream")
        await original_write(self, data)

    monkeypatch.setattr(web.StreamResponse, "write", fail_on_second_write)

    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, base_url),
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as upstream_client,
        httpx.AsyncClient() as caller,
    ):
        proxy.client = upstream_client
        with provider.get_tracer("test").start_as_current_span(
            "agent.execution", attributes={"aidev.engine.code": "hermes"}
        ):
            parent_ctx = otel_context.get_current()
            proxy.route = ModelRoute(settings=settings, model="deepseek-v3", trace_parent=lambda _s: parent_ctx)
            with suppress(httpx.RemoteProtocolError, httpx.ReadError):
                await caller.post(
                    f"{base_url}/chat/completions",
                    json={"model": "deepseek-v3", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
                )

    (chat_span,) = [s for s in exporter.get_finished_spans() if s.name == "chat_model.generate"]
    assert chat_span.status.status_code == trace.StatusCode.ERROR
    assert chat_span.attributes["gen_ai.response.status"] == "failed"
    assert chat_span.attributes["error.type"] == "ConnectionResetError"


async def test_saturated_platform_queue_never_falls_through_to_duplicate_extra_with_content(monkeypatch):
    """Finding 1: 平台队列饱和时，同身份但 capture_content=True 的附加目标绝不得绕过平台内容限制。"""
    monkeypatch.delenv("AIDEV_OTEL_CAPTURE_CONTENT", raising=False)
    provider = TracerProvider()
    relay = otel.RelaySpanProcessor()
    provider.add_span_processor(relay)
    monkeypatch.setattr(otel, "_relay", relay)

    unblock_platform = threading.Event()
    platform_received: list = []
    extra_dup_received: list = []

    platform_exporter = Mock()

    def slow_platform_export(spans):
        unblock_platform.wait(3)
        platform_received.extend(spans)
        return SpanExportResult.SUCCESS

    platform_exporter.export.side_effect = slow_platform_export

    extra_dup_exporter = Mock()
    extra_dup_exporter.export.side_effect = lambda spans: (
        extra_dup_received.extend(spans),
        SpanExportResult.SUCCESS,
    )[1]

    shared_key = ("https://plat-shared.invalid:4317", "grpc", "tok-shared")
    platform_proc = otel._PlatformEngineProcessor(
        platform_exporter,
        relay.mirror_engine_spans,
        capacity=1,
        target_key=shared_key,
        capture_content=False,
    )
    extra_dup_proc = otel._ExtraOtelProcessor(
        extra_dup_exporter,
        target_key=shared_key,
        capacity=8,
        capture_content=True,
    )
    relay.set_platform(platform_proc)
    relay.set_extra_processors((extra_dup_proc,))
    tracer = provider.get_tracer(__name__)

    with tracer.start_as_current_span(
        "agent.execution",
        kind=trace.SpanKind.SERVER,
        attributes={"aidev.engine.code": "hermes", "agent.session.input": "secret-user-prompt"},
    ):
        with tracer.start_as_current_span(
            "chat_model.generate",
            kind=trace.SpanKind.CLIENT,
            attributes={
                "aidev.engine.code": "hermes",
                "gen_ai.operation.name": "chat",
                "gen_ai.input.messages": '[{"role":"user","parts":[{"type":"text","content":"secret-msg"}]}]',
            },
        ) as chat1:
            chat1_id = format(chat1.get_span_context().span_id, "016x")
        with tracer.start_as_current_span(
            "chat_model.generate",
            kind=trace.SpanKind.CLIENT,
            attributes={
                "aidev.engine.code": "hermes",
                "gen_ai.operation.name": "chat",
                "gen_ai.input.messages": '[{"role":"user","parts":[{"type":"text","content":"overflow-secret"}]}]',
            },
        ) as chat2:
            chat2_id = format(chat2.get_span_context().span_id, "016x")

    relay.set_platform(None)
    relay.set_extra_processors(())
    unblock_platform.set()
    await asyncio.to_thread(platform_proc.shutdown)
    await asyncio.to_thread(extra_dup_proc.shutdown)

    # 重复身份且 capture_content=True 的附加目标必须 0 投递
    assert extra_dup_received == []
    # 平台处理器无内容字段
    assert all("gen_ai.input.messages" not in sp.attributes for sp in platform_received)
    assert all("agent.session.input" not in sp.attributes for sp in platform_received)
    # Channel 镜像记录包含两条 chat（第一条直报、第二条 fallback），均无内容字段且每 ID 恰好出现一次
    relayed = relay.drain(20)
    relayed_chats = [item for item in relayed if item["name"] == "chat_model.generate"]
    assert {item["span_id"]: item["attributes"]["aidev.otel.export.status"] for item in relayed_chats} == {
        chat1_id: "direct_transport_ok",
        chat2_id: "fallback",
    }
    assert all("gen_ai.input.messages" not in item["attributes"] for item in relayed_chats)


async def test_platform_exporter_init_failure_reserves_identity_and_keeps_healthy_targets(tmp_path, monkeypatch):
    """Round-2 Finding 1: 平台主/次目标导出器构造失败时仍锁定身份，阻止同身份应用目标以 True 绕过。"""
    monkeypatch.delenv("AIDEV_OTEL_CAPTURE_CONTENT", raising=False)
    provider = TracerProvider()
    relay = otel.RelaySpanProcessor()
    provider.add_span_processor(relay)
    monkeypatch.setattr(otel, "_relay", relay)

    plat_primary_init_fail = PlatformTraceTarget("https://plat-1.invalid:4317", "tok-p1", "grpc", capture_content=False)
    plat_secondary_init_fail = PlatformTraceTarget(
        "https://plat-2.invalid:4317", "tok-p2", "grpc", capture_content=False
    )
    app_dup_p1 = PlatformTraceTarget("https://plat-1.invalid:4317/", "tok-p1", "grpc", capture_content=True)
    app_dup_p2 = PlatformTraceTarget("https://plat-2.invalid:4317/", "tok-p2", "grpc", capture_content=True)
    app_healthy = PlatformTraceTarget("https://app-ok.invalid:4317", "tok-ok", "grpc", capture_content=True)

    dup_p1_spans: list = []
    dup_p2_spans: list = []
    healthy_spans: list = []

    def fake_create(target: PlatformTraceTarget, *, public_apm: bool):
        if target in {plat_primary_init_fail, plat_secondary_init_fail}:
            raise RuntimeError("exporter init failed")
        if target == app_dup_p1:
            return Mock(export=lambda spans: (dup_p1_spans.extend(spans), SpanExportResult.SUCCESS)[1])
        if target == app_dup_p2:
            return Mock(export=lambda spans: (dup_p2_spans.extend(spans), SpanExportResult.SUCCESS)[1])
        if target == app_healthy:
            return Mock(export=lambda spans: (healthy_spans.extend(spans), SpanExportResult.SUCCESS)[1])
        raise AssertionError(f"unexpected target {target}")

    monkeypatch.setattr(otel, "create_platform_exporter", fake_create)
    tracer = provider.get_tracer(__name__)
    settings = _make_settings(tmp_path)
    snapshot = _make_snapshot(tmp_path)

    async with (
        otel.extra_otel_export((app_dup_p1, app_dup_p2, app_healthy)),
        otel.platform_engine_export((plat_primary_init_fail, plat_secondary_init_fail)),
    ):
        with open_turn_spans(
            tracer=tracer,
            engine_code="hermes",
            run_id="run-init-fail",
            thread_id="sess-init-fail",
            user_input="sensitive-init-input",
            settings=settings,
            snapshot=snapshot,
        ) as handle:
            with tracer.start_as_current_span(
                "chat_model.generate",
                kind=trace.SpanKind.CLIENT,
                attributes={"aidev.engine.code": "hermes", "gen_ai.operation.name": "chat"},
            ):
                pass
            with tracer.start_as_current_span(
                "tool.execution",
                kind=trace.SpanKind.INTERNAL,
                attributes={"aidev.engine.code": "hermes", "gen_ai.operation.name": "execute_tool"},
            ):
                pass
            handle.mark_completed()

    expected_names = {"agent.execution", "invoke_agent ai-benny-313-01", "chat_model.generate", "tool.execution"}
    assert dup_p1_spans == []
    assert dup_p2_spans == []
    assert {s.name for s in healthy_spans} == expected_names
    assert next(s for s in healthy_spans if s.name == "agent.execution").attributes["agent.session.input"] == (
        "sensitive-init-input"
    )
    relayed = relay.drain(20)
    assert {item["name"] for item in relayed} == expected_names
    assert all("agent.session.input" not in item["attributes"] for item in relayed)


async def test_multi_otel_concurrent_export_not_blocked_by_slow_target(tmp_path, monkeypatch):
    """Round-2 Finding 4: 先证明慢主平台目标已阻塞在 export 内，再验证次平台与独立应用目标并发收齐四类 Span。"""
    monkeypatch.delenv("AIDEV_OTEL_CAPTURE_CONTENT", raising=False)
    provider = TracerProvider()
    relay = otel.RelaySpanProcessor()
    provider.add_span_processor(relay)
    monkeypatch.setattr(otel, "_relay", relay)

    slow_entered = threading.Event()
    unblock_slow = threading.Event()
    sec_done = threading.Event()
    app_done = threading.Event()
    slow_spans: list = []
    sec_spans: list = []
    app_spans: list = []

    slow_primary = PlatformTraceTarget("https://slow-p1.invalid:4317", "tok-p1", "grpc", capture_content=False)
    fast_secondary = PlatformTraceTarget("https://fast-p2.invalid:4317", "tok-p2", "grpc", capture_content=False)
    fast_app = PlatformTraceTarget("https://fast-app.invalid:4317", "tok-app", "grpc", capture_content=True)

    slow_exp = Mock()

    def slow_export(spans):
        slow_entered.set()
        unblock_slow.wait(5)
        slow_spans.extend(spans)
        return SpanExportResult.SUCCESS

    slow_exp.export.side_effect = slow_export

    sec_exp = Mock()

    def sec_export(spans):
        sec_spans.extend(spans)
        if len({s.name for s in sec_spans}) >= 4:
            sec_done.set()
        return SpanExportResult.SUCCESS

    sec_exp.export.side_effect = sec_export

    app_exp = Mock()

    def app_export(spans):
        app_spans.extend(spans)
        if len({s.name for s in app_spans}) >= 4:
            app_done.set()
        return SpanExportResult.SUCCESS

    app_exp.export.side_effect = app_export

    def fake_create(target: PlatformTraceTarget, *, public_apm: bool):
        if target == slow_primary:
            return slow_exp
        if target == fast_secondary:
            return sec_exp
        if target == fast_app:
            return app_exp
        raise AssertionError(f"unexpected target {target}")

    monkeypatch.setattr(otel, "create_platform_exporter", fake_create)
    tracer = provider.get_tracer(__name__)
    settings = _make_settings(tmp_path)
    snapshot = _make_snapshot(tmp_path)

    try:
        async with (
            otel.platform_engine_export((slow_primary, fast_secondary)),
            otel.extra_otel_export((fast_app,)),
        ):
            with open_turn_spans(
                tracer=tracer,
                engine_code="hermes",
                run_id="run-conc",
                thread_id="sess-conc",
                user_input="ping",
                settings=settings,
                snapshot=snapshot,
            ) as handle:
                # 先提交首条 Span 并显式等待慢主目标进入阻塞态，排除串行假通过
                with tracer.start_as_current_span(
                    "chat_model.generate",
                    kind=trace.SpanKind.CLIENT,
                    attributes={"aidev.engine.code": "hermes", "gen_ai.operation.name": "chat"},
                ):
                    pass
                assert await asyncio.to_thread(slow_entered.wait, 5) is True
                with tracer.start_as_current_span(
                    "tool.execution",
                    kind=trace.SpanKind.INTERNAL,
                    attributes={"aidev.engine.code": "hermes", "gen_ai.operation.name": "execute_tool"},
                ):
                    pass
                handle.mark_completed()
            # 慢目标仍阻塞期间，次平台与独立应用目标均须并发收齐全部 4 类 Span
            assert await asyncio.to_thread(sec_done.wait, 5) is True
            assert await asyncio.to_thread(app_done.wait, 5) is True
            assert slow_spans == []
            unblock_slow.set()
    finally:
        unblock_slow.set()

    expected_names = {"agent.execution", "invoke_agent ai-benny-313-01", "chat_model.generate", "tool.execution"}
    for collected in (slow_spans, sec_spans, app_spans):
        assert {s.name for s in collected} == expected_names
        ids = [s.context.span_id for s in collected]
        assert len(ids) == 4 and len(set(ids)) == 4
    assert {s.context.span_id for s in slow_spans} == {s.context.span_id for s in sec_spans}
    assert {s.context.span_id for s in slow_spans} == {s.context.span_id for s in app_spans}


@pytest.mark.parametrize(
    ("request_n", "sse_chunks", "expect_ok"),
    [
        # 仅 [DONE] 无 finish_reason：视为正常结束
        (1, [b'data: {"id":"c1","choices":[{"index":0,"delta":{"content":"ok"}}]}\n\n', b"data: [DONE]\n\n"], True),
        # 单 choice 仅 finish_reason 无 [DONE]：视为正常结束
        (
            1,
            [b'data: {"id":"c1","choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'],
            True,
        ),
        # 多 choice (n=2) 仅 choice 0 结束、choice 1 未结束即断连：必须判 failed
        (
            2,
            [
                b'data: {"id":"c1","choices":[{"index":0,"delta":{"content":"a"},"finish_reason":"stop"}]}\n\n',
                b'data: {"id":"c1","choices":[{"index":1,"delta":{"content":"b"}}]}\n\n',
            ],
            False,
        ),
        # 多 choice (n=2) 两个 choice 均已给 finish_reason（无 [DONE]）：视为正常结束
        (
            2,
            [
                b'data: {"id":"c1","choices":[{"index":0,"delta":{"content":"a"},"finish_reason":"stop"}]}\n\n',
                b'data: {"id":"c1","choices":[{"index":1,"delta":{"content":"b"},"finish_reason":"stop"}]}\n\n',
            ],
            True,
        ),
        # 超过缓存上限 n=17 且仅收到前 16 个 choice 结束、无 [DONE]：不能证明全部完成，必须判 failed
        (
            17,
            [
                f'data: {{"id":"c1","choices":[{{"index":{idx},"delta":{{"content":"x"}},"finish_reason":"stop"}}]}}\n\n'.encode()
                for idx in range(16)
            ],
            False,
        ),
        # 超过缓存上限 n=17 且 17 个 choice 全部收到 finish_reason、无 [DONE]：完成索引独立跟踪，应判 ok
        (
            17,
            [
                f'data: {{"id":"c1","choices":[{{"index":{idx},"delta":{{"content":"x"}},"finish_reason":"stop"}}]}}\n\n'.encode()
                for idx in range(17)
            ],
            True,
        ),
    ],
)
async def test_sse_downstream_disconnect_completion_matrix(tmp_path, monkeypatch, request_n, sse_chunks, expect_ok):
    """Finding 3: 覆盖单 [DONE]、单 finish_reason、多 choice 部分结束断连与全结束场景。"""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(model_proxy, "_TRACER", provider.get_tracer(MODEL_PROXY_SCOPE_NAME))
    settings = _make_settings(tmp_path)

    class ChunkedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for chunk in sse_chunks:
                yield chunk

    def upstream(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=ChunkedStream(), headers={"Content-Type": "text/event-stream"})

    original_write_eof = web.StreamResponse.write_eof

    async def reset_on_eof(self, data: bytes = b"") -> None:
        await original_write_eof(self, data)
        raise ConnectionResetError("downstream closed")

    monkeypatch.setattr(web.StreamResponse, "write_eof", reset_on_eof)

    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, base_url),
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as upstream_client,
        httpx.AsyncClient() as caller,
    ):
        proxy.client = upstream_client
        with provider.get_tracer("test").start_as_current_span(
            "agent.execution", attributes={"aidev.engine.code": "hermes"}
        ):
            parent_ctx = otel_context.get_current()
            proxy.route = ModelRoute(settings=settings, model="deepseek-v3", trace_parent=lambda _s: parent_ctx)
            with suppress(httpx.RemoteProtocolError, httpx.ReadError):
                await caller.post(
                    f"{base_url}/chat/completions",
                    json={
                        "model": "deepseek-v3",
                        "stream": True,
                        "n": request_n,
                        "messages": [{"role": "user", "content": "hi"}],
                    },
                )

    (chat_span,) = [s for s in exporter.get_finished_spans() if s.name == "chat_model.generate"]
    if expect_ok:
        assert chat_span.status.status_code == trace.StatusCode.OK
        assert chat_span.attributes["gen_ai.response.status"] == "completed"
    else:
        assert chat_span.status.status_code == trace.StatusCode.ERROR
        assert chat_span.attributes["gen_ai.response.status"] == "failed"


async def test_failed_partial_tool_call_stream_does_not_pollute_same_turn_retry(tmp_path, monkeypatch):
    """Finding 4: 失败流中半截 tool_calls 不注册到 turn_state，同轮重试复用相同 ID 不碰撞。"""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(model_proxy, "_TRACER", provider.get_tracer(MODEL_PROXY_SCOPE_NAME))
    monkeypatch.setattr("aidev_agent_adapter.telemetry.hermes_tools.trace.get_tracer", provider.get_tracer)

    settings = _make_settings(tmp_path)
    snapshot = _make_snapshot(tmp_path)
    attempt = {"count": 0}

    class PartialThenFailStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            # 同一失败流内两个工具索引报同一 ID，且索引 1 中途改 ID，触发临时碰撞与失效；随后流中断
            yield (
                b'data: {"id":"c-fail","choices":[{"index":0,"delta":{"role":"assistant",'
                b'"tool_calls":['
                b'{"index":0,"id":"call_retry_1","type":"function","function":{"name":"job__que","arguments":"{"}},'
                b'{"index":1,"id":"call_retry_1","type":"function","function":{"name":"job__dup","arguments":"{"}}'
                b"]}}]}\n\n"
            )
            yield (
                b'data: {"id":"c-fail","choices":[{"index":0,"delta":{'
                b'"tool_calls":[{"index":0,"id":"call_retry_mutated","type":"function","function":{"name":"x"}}]}}]}\n\n'
            )
            raise httpx.ReadTimeout("upstream stalled mid-tool-call")

    ok_sse = (
        b'data: {"id":"c-ok","choices":[{"index":0,"delta":{"role":"assistant",'
        b'"tool_calls":[{"index":0,"id":"call_retry_1","type":"function",'
        b'"function":{"name":"job__query_status","arguments":"{\\"id\\":1}"}}]}}]}\n\n'
        b'data: {"id":"c-ok","choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\n'
        b"data: [DONE]\n\n"
    )
    conflict_ok_sse = (
        b'data: {"id":"c-ok2","choices":[{"index":0,"delta":{"role":"assistant",'
        b'"tool_calls":[{"index":0,"id":"call_retry_1","type":"function",'
        b'"function":{"name":"other_tool","arguments":"{}"}}]}}]}\n\n'
        b'data: {"id":"c-ok2","choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\n'
        b"data: [DONE]\n\n"
    )

    def upstream(_request: httpx.Request) -> httpx.Response:
        attempt["count"] += 1
        if attempt["count"] == 1:
            return httpx.Response(200, stream=PartialThenFailStream(), headers={"Content-Type": "text/event-stream"})
        if attempt["count"] == 2:
            return httpx.Response(200, content=ok_sse, headers={"Content-Type": "text/event-stream"})
        return httpx.Response(200, content=conflict_ok_sse, headers={"Content-Type": "text/event-stream"})

    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, base_url),
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as upstream_client,
        httpx.AsyncClient() as caller,
    ):
        proxy.client = upstream_client
        with open_turn_spans(
            tracer=tracer,
            engine_code="hermes",
            run_id="run-retry",
            thread_id="sess-retry",
            user_input="retry test",
            settings=settings,
            snapshot=snapshot,
            trusted_tools=build_trusted_tools_from_snapshot(snapshot),
        ) as turn_handle:
            parent_ctx = otel_context.get_current()
            proxy.route = ModelRoute(settings=settings, model="deepseek-v3", trace_parent=lambda _s: parent_ctx)

            # 第 1 次尝试中途超时（含重复 ID 与改 ID 临时碰撞）：不得污染 turn_state
            with suppress(httpx.RemoteProtocolError, httpx.ReadError):
                await caller.post(
                    f"{base_url}/chat/completions",
                    json={"model": "deepseek-v3", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
                )
            assert turn_handle.turn_telemetry.resolve_tool_call("call_retry_1").id_source == "execution_only"

            # 第 2 次同轮重试成功并复用相同 call_id：精确匹配且无碰撞，MCP 元信息完整
            resp2 = await caller.post(
                f"{base_url}/chat/completions",
                json={"model": "deepseek-v3", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
            )
            assert resp2.status_code == 200
            tools = HermesToolSpans(parent_ctx, turn_state=turn_handle.turn_telemetry)
            tools.observe(
                ToolCallStart(
                    session_update="tool_call",
                    tool_call_id="call_retry_1",
                    title="query",
                    kind="execute",
                    status="completed",
                )
            )

            # 第 3 次成功响应再次复用相同 call_id 但不同工具名：属于真实歧义碰撞，必须退化为 execution_only
            resp3 = await caller.post(
                f"{base_url}/chat/completions",
                json={"model": "deepseek-v3", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
            )
            assert resp3.status_code == 200
            assert turn_handle.turn_telemetry.resolve_tool_call("call_retry_1").id_source == "execution_only"
            turn_handle.mark_completed()

    chats = [s for s in exporter.get_finished_spans() if s.name == "chat_model.generate"]
    (tool_span,) = [s for s in exporter.get_finished_spans() if s.name == "tool.execution"]
    assert [c.status.status_code for c in chats] == [trace.StatusCode.ERROR, trace.StatusCode.OK, trace.StatusCode.OK]
    assert tool_span.attributes["aidev.tool.call_id.source"] == "model_matched"
    assert tool_span.attributes["gen_ai.tool.name"] == "job__query_status"
    assert tool_span.attributes["tool.type"] == "mcp"
    assert tool_span.attributes["mcp.server.name"] == "job"


def test_invoke_output_preserves_tail_and_full_encoded_length(tmp_path, monkeypatch):
    """长回复超过尾部缓存阈值时，保留跨分片末尾哨兵并记录完整编码长度与截断标记。"""
    monkeypatch.setenv("AIDEV_OTEL_CAPTURE_CONTENT", "1")
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)
    settings = _make_settings(tmp_path)
    snapshot = _make_snapshot(tmp_path)

    chunks = [f'line-{i:04d} "quoted"\n' + ("A" * 5000) for i in range(12)]
    chunks.append("TAIL_PART_1_")
    chunks.append("CONCLUSION_SENTINEL_2026")
    full_reply = "".join(chunks)
    expected_full_len = len(
        json.dumps([{"role": "assistant", "parts": [{"type": "text", "content": full_reply}]}], ensure_ascii=False)
    )
    assert expected_full_len > DEFAULT_MAX_OUTPUT_LENGTH * 2

    with open_turn_spans(
        tracer=tracer,
        engine_code="hermes",
        run_id="run-long-tail",
        thread_id="sess-long-tail",
        user_input="summarize",
        settings=settings,
        snapshot=snapshot,
    ) as handle:
        for delta in chunks:
            handle.turn_telemetry.append_assistant_text(delta)
        handle.mark_completed()

    (invoke_span,) = [s for s in exporter.get_finished_spans() if s.name == "invoke_agent ai-benny-313-01"]
    encoded = invoke_span.attributes["gen_ai.output.messages"]
    assert len(encoded) <= DEFAULT_MAX_OUTPUT_LENGTH
    decoded = json.loads(encoded)
    assert decoded[0]["role"] == "assistant"
    assert decoded[0]["parts"][0]["content"].endswith("TAIL_PART_1_CONCLUSION_SENTINEL_2026")
    assert invoke_span.attributes["gen_ai.output.messages_original_length"] == expected_full_len
    assert invoke_span.attributes["gen_ai.output.messages_truncated"] is True


async def test_error_message_echoing_user_prompt_isolated_when_capture_content_false(tmp_path, monkeypatch):
    """关闭内容采集时，直报与中转两条路径均不得通过 agent.error_message 或 status.description 泄露回显的用户正文。"""
    monkeypatch.delenv("AIDEV_OTEL_CAPTURE_CONTENT", raising=False)
    relay = otel.RelaySpanProcessor()
    monkeypatch.setattr(otel, "_relay", relay)
    provider = TracerProvider()
    provider.add_span_processor(relay)
    tracer = provider.get_tracer(__name__)
    settings = _make_settings(tmp_path)
    snapshot = _make_snapshot(tmp_path)

    exported_by_target: dict[str, list] = {"platform": [], "app": []}

    def make_exporter(target: PlatformTraceTarget, *, public_apm: bool):
        key = "platform" if "platform-otel" in target.endpoint else "app"
        exp = Mock()

        def _export(spans):
            exported_by_target[key].extend(spans)
            return SpanExportResult.SUCCESS

        exp.export.side_effect = _export
        return exp

    monkeypatch.setattr(otel, "create_platform_exporter", make_exporter)
    platform_target = PlatformTraceTarget(
        endpoint="https://platform-otel.example/v1/traces",
        protocol="http/protobuf",
        token="tok-platform",
        capture_content=False,
    )
    app_target = PlatformTraceTarget(
        endpoint="https://app-otel.example/v1/traces",
        protocol="http/protobuf",
        token="tok-app",
        capture_content=True,
    )
    echoed_secret = "SECRET_USER_PROMPT_ECHO_9876"

    async with (
        otel.extra_otel_export((app_target,)),
        otel.platform_engine_export((platform_target,)),
    ):
        with open_turn_spans(
            tracer=tracer,
            engine_code="pi",
            run_id="run-err-leak",
            thread_id="sess-err-leak",
            user_input=f"Please process {echoed_secret}",
            settings=settings,
            snapshot=snapshot,
        ) as handle:
            handle.mark_failed(
                outcome="pi_model_error",
                error_type="pi_model_error",
                error_message=f'Model rejected user prompt "{echoed_secret}" Bearer sk-live-secret-123456',
            )

    # 1) 直报平台目标（capture_content=False）：属性与状态描述均不得包含回显正文
    platform_spans = {s.name: s for s in exported_by_target["platform"]}
    assert set(platform_spans) == {"agent.execution", "invoke_agent ai-benny-313-01"}
    for span in platform_spans.values():
        assert span.status.status_code == trace.StatusCode.ERROR
        assert span.attributes["error.type"] == "pi_model_error"
        assert "agent.error_message" not in span.attributes
        assert echoed_secret not in (span.status.description or "")
        assert span.status.description == "pi_model_error"
        assert all(echoed_secret not in str(v) for v in span.attributes.values())

    # 2) Channel 中转缓冲（默认关闭内容采集）：属性与 status_message 同样不得包含回显正文
    relayed = {item["name"]: item for item in relay.drain(20)}
    assert set(relayed) == {"agent.execution", "invoke_agent ai-benny-313-01"}
    for record in relayed.values():
        assert record["status"] == "ERROR"
        assert record["attributes"]["error.type"] == "pi_model_error"
        assert "agent.error_message" not in record["attributes"]
        assert echoed_secret not in record["status_message"]
        assert record["status_message"] == "pi_model_error"
        assert all(echoed_secret not in str(v) for v in record["attributes"].values())

    # 3) 应用侧显式开启采集目标（capture_content=True）：保留脱敏后的 agent.error_message
    app_spans = {s.name: s for s in exported_by_target["app"]}
    assert echoed_secret in app_spans["agent.execution"].attributes["agent.error_message"]
    assert "sk-live-secret-123456" not in app_spans["agent.execution"].attributes["agent.error_message"]
    assert "[REDACTED]" in app_spans["agent.execution"].attributes["agent.error_message"]


def test_concurrent_sse_streams_reusing_call_id_isolate_commit_discard_and_ambiguity(tmp_path, monkeypatch):
    """同轮并发 SSE 流重用同一 tool_call_id 时：已提交与活跃并存须拒绝匹配，B 失败撤销后恢复 A，双成功保留持久歧义。"""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr("aidev_agent_adapter.telemetry.hermes_tools.trace.get_tracer", provider.get_tracer)
    snapshot = _make_snapshot(tmp_path)
    trusted = build_trusted_tools_from_snapshot(snapshot)

    def feed_call(obs: ChatResponseObserver, call_id: str, name: str) -> None:
        chunk = json.dumps(
            {
                "id": f"c-{obs.stream_key}",
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": call_id,
                                    "type": "function",
                                    "function": {"name": name, "arguments": "{}"},
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
            }
        )
        obs.feed(f"data: {chunk}\n\n".encode())

    # 场景 1：A、B 并发观测同一 ID；A 先提交而 B 仍活跃时必须拒绝匹配，B 失败撤销后恢复 A
    state1 = TurnTelemetryState(engine="hermes", trusted_tools=trusted)
    obs_a = ChatResponseObserver(stream_requested=True, engine="hermes", turn_state=state1)
    obs_b = ChatResponseObserver(stream_requested=True, engine="hermes", turn_state=state1)
    obs_a.on_headers(200, "text/event-stream")
    obs_b.on_headers(200, "text/event-stream")
    feed_call(obs_a, "call_conc_1", "job__query_status")
    feed_call(obs_b, "call_conc_1", "other_tool")
    assert state1.resolve_tool_call("call_conc_1").id_source == "execution_only"

    obs_a.finish()
    state1.commit_stream(obs_a.stream_key, obs_a.build_model_tool_call_refs())
    # B 仍活跃：绝不可误将 B 的工具事件关联到已提交的 A（含 MCP 元信息）
    assert state1.resolve_tool_call("call_conc_1").id_source == "execution_only"
    with provider.get_tracer("test").start_as_current_span("invoke_agent ai-benny-313-01"):
        tools = HermesToolSpans(otel_context.get_current(), turn_state=state1)
        tools.observe(
            ToolCallStart(
                session_update="tool_call",
                tool_call_id="call_conc_1",
                title="ambiguous_exec",
                kind="execute",
                status="completed",
            )
        )
    (ambiguous_span,) = [s for s in exporter.get_finished_spans() if s.name == "tool.execution"]
    assert ambiguous_span.attributes["aidev.tool.call_id.source"] == "execution_only"
    assert "gen_ai.tool.name" not in ambiguous_span.attributes
    assert "mcp.server.name" not in ambiguous_span.attributes

    # B 失败并撤销后，唯一已提交的 A 恢复精确匹配
    state1.discard_stream(obs_b.stream_key)
    recovered = state1.resolve_tool_call("call_conc_1")
    assert recovered.id_source == "model_matched"
    assert recovered.model_name == "job__query_status"

    # 场景 2：A、B 并发观测同一 ID 且两者都成功提交（即便工具名相同）也必须保留持久歧义
    state2 = TurnTelemetryState(engine="hermes", trusted_tools=trusted)
    obs_a2 = ChatResponseObserver(stream_requested=True, engine="hermes", turn_state=state2)
    obs_b2 = ChatResponseObserver(stream_requested=True, engine="hermes", turn_state=state2)
    obs_a2.on_headers(200, "text/event-stream")
    obs_b2.on_headers(200, "text/event-stream")
    feed_call(obs_a2, "call_conc_2", "job__query_status")
    feed_call(obs_b2, "call_conc_2", "job__query_status")
    obs_a2.finish()
    state2.commit_stream(obs_a2.stream_key, obs_a2.build_model_tool_call_refs())
    assert state2.resolve_tool_call("call_conc_2").id_source == "execution_only"
    obs_b2.finish()
    state2.commit_stream(obs_b2.stream_key, obs_b2.build_model_tool_call_refs())
    assert state2.resolve_tool_call("call_conc_2").id_source == "execution_only"
    assert "call_conc_2" in state2._model_call_collisions


def test_sse_choice_index_tracking_overflow_bound_and_done_precedence():
    """超过 4096 个 choice 索引时：无 [DONE] 必须拒绝隐式成功，有 [DONE] 优先判完成，且内部集合始终有界。"""
    obs_no_done = ChatResponseObserver(stream_requested=True, expected_choices=1)
    obs_no_done.on_headers(200, "text/event-stream")
    overflow_count = _MAX_CHOICE_INDEX_TRACKING + 5
    for idx in range(overflow_count):
        obs_no_done.feed(
            f'data: {{"id":"c1","choices":[{{"index":{idx},"delta":{{}},"finish_reason":"stop"}}]}}\n\n'.encode()
        )
    obs_no_done.finish()
    assert obs_no_done._choice_tracking_overflow is True
    assert len(obs_no_done._seen_choice_indices) == _MAX_CHOICE_INDEX_TRACKING
    assert len(obs_no_done._finished_choice_indices) == _MAX_CHOICE_INDEX_TRACKING
    assert len(obs_no_done._choices) == 16
    assert obs_no_done.completed_normally is False

    obs_with_done = ChatResponseObserver(stream_requested=True, expected_choices=overflow_count)
    obs_with_done.on_headers(200, "text/event-stream")
    for idx in range(overflow_count):
        obs_with_done.feed(
            f'data: {{"id":"c2","choices":[{{"index":{idx},"delta":{{}},"finish_reason":"stop"}}]}}\n\n'.encode()
        )
    obs_with_done.feed(b"data: [DONE]\n\n")
    obs_with_done.finish()
    assert obs_with_done._choice_tracking_overflow is True
    assert len(obs_with_done._seen_choice_indices) == _MAX_CHOICE_INDEX_TRACKING
    assert len(obs_with_done._finished_choice_indices) == _MAX_CHOICE_INDEX_TRACKING
    assert len(obs_with_done._choices) == 16
    assert obs_with_done.completed_normally is True


def test_openclaw_concurrent_alias_conflict_discard_and_ambiguity(tmp_path):
    """OpenClaw 无连字符回填别名：覆盖双流先观测、提交后新流观测、不同连字符拼写歧义的拒绝/撤销恢复/双提交持久拒绝。"""
    snapshot = _make_snapshot(tmp_path)
    trusted = build_trusted_tools_from_snapshot(snapshot)

    def feed_call(obs: ChatResponseObserver, call_id: str, name: str) -> None:
        chunk = json.dumps(
            {
                "id": f"oc-{obs.stream_key}",
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": call_id,
                                    "type": "function",
                                    "function": {"name": name, "arguments": "{}"},
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
            }
        )
        obs.feed(f"data: {chunk}\n\n".encode())

    # 顺序 1：两流先并发观测同一带连字符 ID，A 提交而 B 活跃 -> 拒绝；B 撤销恢复 A；另一对双提交后持续拒绝
    state1 = TurnTelemetryState(engine="openclaw", trusted_tools=trusted)
    state1.register_feedback_tool_ids({"dup1234"})
    obs_a = ChatResponseObserver(stream_requested=True, engine="openclaw", turn_state=state1)
    obs_b = ChatResponseObserver(stream_requested=True, engine="openclaw", turn_state=state1)
    obs_a.on_headers(200, "text/event-stream")
    obs_b.on_headers(200, "text/event-stream")
    feed_call(obs_a, "dup-12-34", "job__query_status")
    feed_call(obs_b, "dup-12-34", "other_tool")
    obs_a.finish()
    state1.commit_stream(obs_a.stream_key, obs_a.build_model_tool_call_refs())
    # B 仍活跃（alias_active=True）：不能继承 A 的工具名与 MCP 元信息
    during_active = state1.resolve_tool_call("dup1234")
    assert during_active.id_source == "execution_only"
    assert during_active.model_name is None
    assert state1.lookup_trusted_tool(during_active.model_name) is None
    # B 失败撤销后恢复别名匹配
    state1.discard_stream(obs_b.stream_key)
    recovered = state1.resolve_tool_call("dup1234")
    assert recovered.id_source == "model_alias_matched"
    assert recovered.call_id == "dup-12-34"
    assert recovered.model_name == "job__query_status"
    assert state1.lookup_trusted_tool(recovered.model_name).mcp_server_name == "job"

    # 顺序 2：A 先提交后，B 才观测同一带连字符 ID（alias_collided=True）-> B 活跃期拒绝；B 撤销恢复 A；若 C 再提交则持久拒绝
    obs_late = ChatResponseObserver(stream_requested=True, engine="openclaw", turn_state=state1)
    obs_late.on_headers(200, "text/event-stream")
    feed_call(obs_late, "dup-12-34", "late_tool")
    during_late = state1.resolve_tool_call("dup1234")
    assert during_late.id_source == "execution_only"
    assert during_late.model_name is None
    state1.discard_stream(obs_late.stream_key)
    assert state1.resolve_tool_call("dup1234").id_source == "model_alias_matched"

    obs_dual = ChatResponseObserver(stream_requested=True, engine="openclaw", turn_state=state1)
    obs_dual.on_headers(200, "text/event-stream")
    feed_call(obs_dual, "dup-12-34", "job__query_status")
    obs_dual.finish()
    state1.commit_stream(obs_dual.stream_key, obs_dual.build_model_tool_call_refs())
    assert state1.resolve_tool_call("dup1234").id_source == "execution_only"
    assert state1.resolve_tool_call("dup1234").model_name is None

    # 顺序 3：不同连字符拼写 A=dup-12-34、B=dup-1-234 共享同一无连字符别名 dup1234
    state2 = TurnTelemetryState(engine="openclaw", trusted_tools=trusted)
    state2.register_feedback_tool_ids({"dup1234"})
    obs_s1 = ChatResponseObserver(stream_requested=True, engine="openclaw", turn_state=state2)
    obs_s2 = ChatResponseObserver(stream_requested=True, engine="openclaw", turn_state=state2)
    obs_s1.on_headers(200, "text/event-stream")
    obs_s2.on_headers(200, "text/event-stream")
    feed_call(obs_s1, "dup-12-34", "job__query_status")
    feed_call(obs_s2, "dup-1-234", "other_tool")
    obs_s1.finish()
    state2.commit_stream(obs_s1.stream_key, obs_s1.build_model_tool_call_refs())
    # B 提交前活跃期间同样不得误匹配 A
    assert state2.resolve_tool_call("dup1234").id_source == "execution_only"
    assert state2.resolve_tool_call("dup1234").model_name is None
    # B 提交后别名映射置 None，持续拒绝
    obs_s2.finish()
    state2.commit_stream(obs_s2.stream_key, obs_s2.build_model_tool_call_refs())
    assert state2.resolve_tool_call("dup1234").id_source == "execution_only"
    assert state2.resolve_tool_call("dup1234").model_name is None

    # 若不同拼写 B 失败撤销，则恢复 A 的别名匹配
    state3 = TurnTelemetryState(engine="openclaw", trusted_tools=trusted)
    state3.register_feedback_tool_ids({"dup1234"})
    obs_r1 = ChatResponseObserver(stream_requested=True, engine="openclaw", turn_state=state3)
    obs_r2 = ChatResponseObserver(stream_requested=True, engine="openclaw", turn_state=state3)
    obs_r1.on_headers(200, "text/event-stream")
    obs_r2.on_headers(200, "text/event-stream")
    feed_call(obs_r1, "dup-12-34", "job__query_status")
    feed_call(obs_r2, "dup-1-234", "other_tool")
    obs_r1.finish()
    state3.commit_stream(obs_r1.stream_key, obs_r1.build_model_tool_call_refs())
    assert state3.resolve_tool_call("dup1234").id_source == "execution_only"
    state3.discard_stream(obs_r2.stream_key)
    recovered3 = state3.resolve_tool_call("dup1234")
    assert recovered3.id_source == "model_alias_matched"
    assert recovered3.call_id == "dup-12-34"
    assert recovered3.model_name == "job__query_status"
