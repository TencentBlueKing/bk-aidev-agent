"""第三方四框架 OTEL 协议对齐：合成契约、回归与真实 OTLP 接收端验证套件。"""

from __future__ import annotations

import asyncio
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import grpc
import httpx
import pytest
from acp.schema import ContentToolCallContent, TextContentBlock, ToolCallProgress, ToolCallStart
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.protocols.models import Bundle, GenerationOptions, Settings
from aidev_agent_adapter.runtimes.hermes.runner import _configure_proxy_profile as _configure_hermes_proxy_profile
from aidev_agent_adapter.runtimes.openclaw.gateway_client import OpenClawGatewayClient, _PendingTurn
from aidev_agent_adapter.runtimes.opencode.acp import OpenCodeACP
from aidev_agent_adapter.runtimes.pi.adapter import PiAdapter, _PiEventTranslator
from aidev_agent_adapter.runtimes.pi.runner import _configure_proxy_profile as _configure_pi_proxy_profile
from aidev_agent_adapter.services.adapter import Adapter
from aidev_agent_adapter.services.config_sync import ConfigSynchronizer
from aidev_agent_adapter.services.journal import Journal
from aidev_agent_adapter.services.proxies import model_proxy as proxy_mod
from aidev_agent_adapter.services.proxies.chat_telemetry import (
    _MAX_SSE_EVENT_CHARS,
    _MAX_SSE_EVENT_LINES,
    _MAX_SSE_LINE_CHARS,
    _MAX_TOOL_NAME_CHARS,
    ChatResponseObserver,
    extract_usage_attributes,
)
from aidev_agent_adapter.services.proxies.model_proxy import DEFAULT_SESSION_HEADER, ModelRoute, serve_model_proxy
from aidev_agent_adapter.telemetry import otel
from aidev_agent_adapter.telemetry.engine_relay import engine_records
from aidev_agent_adapter.telemetry.genai_contract import (
    MODEL_PROXY_SCOPE_NAME,
    build_subject_attributes,
    encode_structured_json,
    encode_tool_payload,
    redact_sensitive_text,
)
from aidev_agent_adapter.telemetry.hermes_tools import HermesToolSpans, ToolExecutionSpans
from aidev_agent_adapter.telemetry.platform_otlp import PlatformTraceTarget
from aidev_agent_adapter.telemetry.turn_context import (
    ModelToolCallRef,
    TrustedToolMeta,
    TurnTelemetryState,
    attach_turn_telemetry,
    build_trusted_tools_from_snapshot,
)
from aiohttp import web
from opentelemetry import trace
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2_grpc import (
    TraceServiceServicer,
    add_TraceServiceServicer_to_server,
)
from opentelemetry.proto.trace.v1.trace_pb2 import Status as ProtoStatus
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


def _engine_settings(tmp_path, engine: EngineType) -> Settings:
    return Settings(
        endpoint="https://platform.example",
        agent_code="demo-agent-code",
        agent_app_code="demo-app-code",
        tenant_id="default",
        access_token="secret-token",
        version="draft",
        engine=engine,
        root=tmp_path,
        platform_model=(engine != EngineType.OPENCLAW),
        openclaw_model_provider="bkaidev" if engine == EngineType.OPENCLAW else None,
        native_config={"model": {"base_url": "https://llm.example/v1"}},
    )


def _decode_proto_attributes(proto_span) -> dict[str, object]:
    result: dict[str, object] = {}
    for kv in proto_span.attributes:
        kind = kv.value.WhichOneof("value")
        if kind == "string_value":
            result[kv.key] = kv.value.string_value
        elif kind == "int_value":
            result[kv.key] = kv.value.int_value
        elif kind == "double_value":
            result[kv.key] = kv.value.double_value
        elif kind == "bool_value":
            result[kv.key] = kv.value.bool_value
        elif kind == "array_value":
            result[kv.key] = [item.string_value for item in kv.value.array_value.values]
    return result


class _MemoryCollector(TraceServiceServicer):
    def __init__(self) -> None:
        self.requests: list[ExportTraceServiceRequest] = []

    def Export(self, request, context):
        self.requests.append(request)
        return ExportTraceServiceResponse()


def test_subject_attributes_never_substitute_agent_code_or_engine_session(monkeypatch):
    monkeypatch.setenv(
        "AIDEV_TRACE_IDENTITY",
        json.dumps({"aidev.agent.code": "demo-code", "aidev.username": "alice", "aidev.engine.version": "0.0.5"}),
    )
    attrs = build_subject_attributes(engine="pi", agent_code="demo-code", conversation_id="plat-conv-1")
    assert attrs["agent.info.code"] == "demo-code"
    assert attrs["gen_ai.conversation.id"] == "plat-conv-1"
    assert attrs["user.id"] == "alice" and attrs["user.name"] == "alice"
    assert "gen_ai.agent.id" not in attrs
    assert "gen_ai.agent.name" not in attrs

    with_db_id = build_subject_attributes(
        engine="pi",
        agent_code="demo-code",
        agent_id="42",
        agent_name="Demo Bot",
        conversation_id="plat-conv-1",
    )
    assert with_db_id["gen_ai.agent.id"] == "42"
    assert with_db_id["gen_ai.agent.name"] == "Demo Bot"


@pytest.mark.parametrize(
    ("raw_usage", "expected"),
    [
        ({}, {}),
        (
            {
                "prompt_tokens": 100,
                "completion_tokens": 40,
                "total_tokens": 140,
                "prompt_tokens_details": {"cached_tokens": 30},
                "completion_tokens_details": {"reasoning_tokens": 12},
            },
            {
                "gen_ai.usage.input_tokens": 100,
                "gen_ai.usage.output_tokens": 40,
                "gen_ai.usage.total_tokens": 140,
                "gen_ai.usage.cache_read.input_tokens": 30,
                "gen_ai.usage.cache_write.input_tokens": 0,
                "gen_ai.usage.reasoning.output_tokens": 12,
            },
        ),
        (
            {
                "input_tokens": 50,
                "output_tokens": 20,
                "cache_read_input_tokens": 15,
                "cache_creation_input_tokens": 5,
            },
            {
                "gen_ai.usage.input_tokens": 70,
                "gen_ai.usage.output_tokens": 20,
                "gen_ai.usage.total_tokens": 90,
                "gen_ai.usage.cache_read.input_tokens": 15,
                "gen_ai.usage.cache_write.input_tokens": 5,
            },
        ),
    ],
)
def test_usage_extraction_matches_sdk_semantics(raw_usage, expected):
    assert extract_usage_attributes(raw_usage) == expected


def test_sse_observer_handles_split_utf8_multiline_heartbeat_tail_usage_and_malformed():
    observer = ChatResponseObserver(stream_requested=True, started_monotonic=100.0, capture_content=True)
    observer.on_headers(200, "text/event-stream")
    # 心跳注释不得触发 TTFC
    observer.feed(b": keep-alive\n\n")
    assert observer.ttfc_seconds is None

    # 跨块 UTF-8 中文 + 多行 data + 畸形帧容错 + 尾帧 usage + [DONE]
    part1 = 'data: {"id":"resp-1","model":"served-v1","choices":[{"index":0,"delta":{"role":"assistant","content":"你'
    part2 = '好"},"finish_reason":null}]}\n\n'
    raw = (part1 + part2).encode("utf-8")
    split_at = len(part1.encode("utf-8")) - 1
    observer.feed(raw[:split_at])
    observer.feed(raw[split_at:])
    observer.feed(b"data: {bad-json\n\n")
    observer.feed(
        b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"tc_1","function":{"name":"bash","arguments":"{\\"cmd\\":\\""}}]}}]}\n'
        b"data: \n\n"
    )
    observer.feed(
        b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"echo A\\"}"}}]},"finish_reason":"tool_calls"}]}\n\n'
    )
    # 尾帧 choices=[] 带 usage 且无末尾双换行
    observer.feed(b'data: {"choices":[],"usage":{"prompt_tokens":80,"completion_tokens":15,"total_tokens":95}}')

    attrs = observer.build_response_attributes()
    assert attrs["gen_ai.request.stream"] is True
    assert isinstance(attrs["gen_ai.response.time_to_first_chunk"], float)
    assert attrs["gen_ai.response.id"] == "resp-1"
    assert attrs["gen_ai.response.model"] == "served-v1"
    assert attrs["gen_ai.response.finish_reasons"] == ("tool_calls",)
    assert attrs["gen_ai.usage.input_tokens"] == 80
    assert attrs["gen_ai.usage.output_tokens"] == 15
    assert attrs["gen_ai.response.status"] == "completed"
    parsed_out = json.loads(attrs["gen_ai.output.messages"])
    assert parsed_out[0]["parts"][0] == {"type": "text", "content": "你好"}
    assert parsed_out[0]["parts"][1]["id"] == "tc_1"
    assert observer.build_model_tool_call_refs()[0].call_id == "tc_1"


async def test_model_proxy_json_sse_embedded_error_and_primary_fallback_contract(tmp_path, monkeypatch):
    settings = _engine_settings(tmp_path, EngineType.PI)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(proxy_mod, "_TRACER", provider.get_tracer(__name__))
    parent_tracer = provider.get_tracer("test.parent")
    calls: list[str] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "backup-m", "property": {"support_tools": True}}]})
        body = json.loads(request.content)
        model = body["model"]
        calls.append(model)
        if body.get("metadata_mode") == "json_ok":
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-1",
                    "model": "served-primary",
                    "choices": [
                        {"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
                },
            )
        if body.get("metadata_mode") == "embedded_200_error":
            return httpx.Response(200, json={"error": {"type": "rate_limit_error", "message": "raw secret"}})
        if model == "primary-m":
            return httpx.Response(503, json={"error": {"message": "overloaded"}})
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=(
                b'data: {"id":"chatcmpl-fb","model":"served-backup","choices":[{"index":0,"delta":{"content":"hi"},"finish_reason":"stop"}]}\n\n'
                b'data: {"choices":[],"usage":{"prompt_tokens":30,"completion_tokens":5,"total_tokens":35}}\n\n'
                b"data: [DONE]\n\n"
            ),
        )

    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, base_url),
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client,
        httpx.AsyncClient() as caller,
    ):
        proxy.client = client
        with parent_tracer.start_as_current_span("agent.run"):
            turn_state = TurnTelemetryState(
                engine="pi",
                run_id="r1",
                thread_id="conv-1",
                subject_attrs=build_subject_attributes(
                    engine="pi", agent_code="demo-agent-code", conversation_id="conv-1"
                ),
            )
            parent_ctx = attach_turn_telemetry(turn_state)
            proxy.route = ModelRoute(
                settings=settings,
                model="primary-m",
                fallback_model="backup-m",
                trace_parent=lambda _s: parent_ctx,
                generation_options=GenerationOptions(temperature=0.3, max_tokens=512),
            )
            r_json = await caller.post(
                f"{base_url}/chat/completions",
                json={
                    "model": "primary-m",
                    "stream": False,
                    "metadata_mode": "json_ok",
                    "reasoning_effort": "high",
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
            assert r_json.status_code == 200 and r_json.json()["id"] == "chatcmpl-1"

            r_err = await caller.post(
                f"{base_url}/chat/completions",
                json={
                    "model": "primary-m",
                    "metadata_mode": "embedded_200_error",
                    "messages": [{"role": "user", "content": "e"}],
                },
            )
            assert r_err.status_code == 200 and r_err.json()["error"]["type"] == "rate_limit_error"

            r_fb = await caller.post(
                f"{base_url}/chat/completions",
                json={"model": "primary-m", "stream": True, "messages": [{"role": "user", "content": "fb"}]},
            )
            assert r_fb.status_code == 200 and b"[DONE]" in r_fb.content

    chats = [s for s in exporter.get_finished_spans() if s.name == "chat_model.generate"]
    assert len(chats) == 3
    # 1. 非流式 JSON 对齐 SDK 契约
    assert chats[0].kind == trace.SpanKind.CLIENT
    assert chats[0].attributes["gen_ai.operation.name"] == "chat"
    assert chats[0].attributes["gen_ai.provider.name"] == "bkaidev"
    assert chats[0].attributes["gen_ai.request.model"] == "primary-m"
    assert chats[0].attributes["gen_ai.request.temperature"] == 0.3
    assert chats[0].attributes["gen_ai.request.max_tokens"] == 512
    assert chats[0].attributes["gen_ai.request.reasoning.level"] == "high"
    assert chats[0].attributes["gen_ai.response.time_to_first_chunk"] == ""
    assert chats[0].attributes["gen_ai.response.finish_reasons"] == ("stop",)
    assert chats[0].attributes["gen_ai.usage.input_tokens"] == 11
    assert chats[0].attributes["gen_ai.response.status"] == "completed"
    assert "gen_ai.input.messages" not in chats[0].attributes
    # 2. HTTP 200 内嵌 error 正确标 failed + ERROR
    assert chats[1].attributes["gen_ai.response.status"] == "failed"
    assert chats[1].attributes["error.type"] == "rate_limit_error"
    assert chats[1].status.status_code == trace.StatusCode.ERROR
    # 3. 主失败备成功：仅 1 个逻辑 chat，入口模型保留 primary-m，响应模型与 usage 归属 backup-m
    assert chats[2].attributes["gen_ai.request.model"] == "primary-m"
    assert chats[2].attributes["gen_ai.response.model"] == "served-backup"
    assert chats[2].attributes["gen_ai.response.status"] == "completed"
    assert chats[2].attributes["gen_ai.usage.input_tokens"] == 30
    assert isinstance(chats[2].attributes["gen_ai.response.time_to_first_chunk"], float)
    assert chats[2].status.status_code == trace.StatusCode.OK


def test_pi_translator_parallel_same_name_synthetic_id_empty_args_and_missing_terminal(tmp_path, monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr("aidev_agent_adapter.runtimes.pi.adapter.tracer", provider.get_tracer(__name__))
    journal = Journal(tmp_path / "journal", "pi-id")
    journal.claim("run-pi", "conv-pi", {"text": "test"})
    with provider.get_tracer("test").start_as_current_span("agent.run"):
        turn_state = TurnTelemetryState(
            engine="pi",
            run_id="run-pi",
            thread_id="conv-pi",
            subject_attrs=build_subject_attributes(engine="pi", agent_code="demo", conversation_id="conv-pi"),
            trusted_tools={"mcp_ping": TrustedToolMeta(tool_type="mcp", mcp_server_name="net", mcp_transport="http")},
        )
        turn_state.register_tool_definitions({"exec": "Run shell command"})
        turn_state.register_model_tool_calls(
            [
                ModelToolCallRef(call_id="call_a", name="exec", description="Run shell command"),
                ModelToolCallRef(call_id="call_b", name="exec", description="Run shell command"),
            ]
        )
        translator = _PiEventTranslator(
            journal, "run-pi", "conv-pi", attach_turn_telemetry(turn_state), turn_state=turn_state
        )
        translator.handle_record(
            {"type": "tool_execution_start", "toolCallId": "call_a", "toolName": "exec", "args": {}}
        )
        translator.handle_record({"type": "tool_execution_start", "toolCallId": "call_b", "toolName": "exec"})
        translator.handle_record({"type": "tool_execution_update", "toolCallId": "call_a", "partialResult": "partial"})
        translator.handle_record(
            {"type": "tool_execution_end", "toolCallId": "call_b", "result": "B", "isError": False}
        )
        # 重复终态应幂等忽略
        translator.handle_record(
            {"type": "tool_execution_end", "toolCallId": "call_b", "result": "B2", "isError": True}
        )
        translator.handle_record(
            {"type": "tool_execution_end", "toolCallId": "call_a", "result": "A", "isError": False}
        )
        # 缺 ID 走 synthetic 且未终态 -> finish 时标 ERROR 收口
        translator.handle_record({"type": "tool_execution_start", "toolName": "mcp_ping"})
        translator.finish(error="timeout", error_message="timed out")
    journal.close()

    spans = [s for s in exporter.get_finished_spans() if s.name == "tool.execution"]
    assert len(spans) == 3
    by_call_id = {s.attributes["gen_ai.tool.call.id"]: s for s in spans}
    assert by_call_id["call_a"].attributes["aidev.tool.call_id.source"] == "model_matched"
    assert "gen_ai.tool.description" not in by_call_id["call_a"].attributes
    assert by_call_id["call_a"].attributes["aidev.tool.call_id.ui"] == "run-pi:tool:1"
    assert by_call_id["call_b"].attributes["aidev.tool.call_id.source"] == "model_matched"
    assert by_call_id["call_b"].status.status_code == trace.StatusCode.OK
    assert {by_call_id["call_a"].attributes["tool.call_index"], by_call_id["call_b"].attributes["tool.call_index"]} == {
        1,
        2,
    }
    # 缺失 toolCallId 的工具为 synthetic 且因缺终态标记 ERROR
    synthetic = by_call_id[""]
    assert synthetic.attributes["aidev.tool.call_id.source"] == "synthetic"
    assert synthetic.attributes["tool.type"] == "mcp"
    assert synthetic.attributes["mcp.server.name"] == "net"
    assert synthetic.status.status_code == trace.StatusCode.ERROR
    assert synthetic.attributes["error.type"] == "TimeoutError"


def test_opencode_reverse_parallel_and_ambiguous_concurrency_isolation(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr("aidev_agent_adapter.telemetry.hermes_tools.trace.get_tracer", provider.get_tracer)

    runtime = OpenCodeACP()
    tracer = provider.get_tracer("test")
    with tracer.start_as_current_span("agent.run") as run_a:
        state_a = TurnTelemetryState(engine="opencode", run_id="ra", thread_id="ta")
        state_a.register_model_tool_calls(
            [ModelToolCallRef(call_id="oc_1", name="bash"), ModelToolCallRef(call_id="oc_2", name="bash")]
        )
        token_a = trace.context_api.attach(attach_turn_telemetry(state_a))
        try:
            with runtime.turn("sess-a"):
                runtime.observe_update(
                    "sess-a",
                    ToolCallStart(
                        session_update="tool_call",
                        tool_call_id="oc_1",
                        title="cmd A",
                        kind="execute",
                        status="in_progress",
                    ),
                )
                runtime.observe_update(
                    "sess-a",
                    ToolCallStart(
                        session_update="tool_call",
                        tool_call_id="oc_2",
                        title="cmd B",
                        kind="execute",
                        status="in_progress",
                    ),
                )
                # 逆序完成：先 B 后 A
                runtime.observe_update(
                    "sess-a",
                    ToolCallProgress(
                        session_update="tool_call_update",
                        tool_call_id="oc_2",
                        status="completed",
                        content=[
                            ContentToolCallContent(type="content", content=TextContentBlock(type="text", text="out-B"))
                        ],
                    ),
                )
                runtime.observe_update(
                    "sess-a",
                    ToolCallProgress(
                        session_update="tool_call_update",
                        tool_call_id="oc_1",
                        status="completed",
                        content=[
                            ContentToolCallContent(type="content", content=TextContentBlock(type="text", text="out-A"))
                        ],
                    ),
                )
                # 并发第二会话（独立 trace）下缺 traceparent 匹配时不得错归属到 sess-a
                with (
                    tracer.start_as_current_span("agent.run", context=trace.context_api.Context()),
                    runtime.turn("sess-b"),
                ):
                    assert runtime.trace_parent("") is None
                    ambiguous = runtime.model_parent(0)
                    assert ambiguous is not None
                    assert not trace.get_current_span(ambiguous).get_span_context().is_valid
                    matched = runtime.model_parent(run_a.get_span_context().trace_id)
                    assert (
                        trace.get_current_span(matched).get_span_context().trace_id == run_a.get_span_context().trace_id
                    )
        finally:
            trace.context_api.detach(token_a)

    spans = [s for s in exporter.get_finished_spans() if s.name == "tool.execution"]
    assert [s.attributes["gen_ai.tool.call.id"] for s in spans] == ["oc_2", "oc_1"]
    assert all(s.attributes["aidev.tool.call_id.source"] == "model_matched" for s in spans)
    assert all(s.attributes["gen_ai.tool.name"] == "bash" for s in spans)
    assert all(s.attributes["aidev.tool.result.partial"] is True for s in spans)


async def test_openclaw_preserves_name_alias_collision_and_suppresses_duplicate_relay(tmp_path, monkeypatch):
    updates = []

    async def on_update(_sid, update):
        updates.append(update)

    client = OpenClawGatewayClient(url="ws://127.0.0.1:18789", token="t", on_update=on_update)
    loop = asyncio.get_running_loop()
    client._pending_turns["s1"] = _PendingTurn("s1", "sk1", "r1", loop.create_future())
    await client._handle_agent_event(
        {
            "stream": "tool",
            "sessionKey": "sk1",
            "runId": "r1",
            "data": {"phase": "start", "toolCallId": "call-ab-cd", "name": "exec", "args": {"cmd": "printf A"}},
        }
    )
    assert updates[0].field_meta == {"toolName": "exec"}

    # OpenClaw 去连字符唯一别名匹配必须依赖回填链路证据，拒绝无反馈、不同连字符位置及碰撞
    settings = _engine_settings(tmp_path, EngineType.OPENCLAW)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(proxy_mod, "_TRACER", provider.get_tracer(MODEL_PROXY_SCOPE_NAME))
    turn_state = TurnTelemetryState(engine="openclaw", run_id="r1", thread_id="t1")
    turn_calls = 0

    def upstream(request: httpx.Request) -> httpx.Response:
        nonlocal turn_calls
        turn_calls += 1
        if turn_calls == 1:
            return httpx.Response(
                200,
                json={
                    "id": "oc-m1",
                    "model": "hy4-flash",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "tool_calls": [
                                    {
                                        "id": "call-1234-5678",
                                        "type": "function",
                                        "function": {"name": "exec", "arguments": "{}"},
                                    },
                                    {
                                        "id": "ab-c",
                                        "type": "function",
                                        "function": {"name": "exec", "arguments": "{}"},
                                    },
                                    {
                                        "id": "dup-12-34",
                                        "type": "function",
                                        "function": {"name": "exec", "arguments": "{}"},
                                    },
                                    {
                                        "id": "dup-1-234",
                                        "type": "function",
                                        "function": {"name": "exec", "arguments": "{}"},
                                    },
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "id": "oc-m2",
                "model": "hy4-flash",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "done"}, "finish_reason": "stop"}],
            },
        )

    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, base_url),
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http_client,
        httpx.AsyncClient() as caller,
    ):
        proxy.client = http_client
        with provider.get_tracer("test").start_as_current_span("agent.run"):
            parent_ctx = attach_turn_telemetry(turn_state)
            proxy.route = ModelRoute(settings=settings, model="hy4-flash", trace_parent=lambda _s: parent_ctx)
            # 第 1 次模型响应登记带连字符的模型输出 ID
            r1 = await caller.post(
                f"{base_url}/chat/completions",
                json={"model": "hy4-flash", "messages": [{"role": "user", "content": "run"}]},
            )
            assert r1.status_code == 200
            # 反例 1：尚无回填反馈证据前，去连字符 ID 拒绝匹配
            no_feedback = turn_state.resolve_tool_call("call12345678")
            assert no_feedback.call_id == "call12345678" and no_feedback.id_source == "execution_only"

            # 第 2 次模型请求携带回填的 assistant/tool 无连字符 ID
            r2 = await caller.post(
                f"{base_url}/chat/completions",
                json={
                    "model": "hy4-flash",
                    "messages": [
                        {"role": "user", "content": "run"},
                        {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": "call12345678",
                                    "type": "function",
                                    "function": {"name": "exec", "arguments": "{}"},
                                },
                                {
                                    "id": "a-bc",
                                    "type": "function",
                                    "function": {"name": "exec", "arguments": "{}"},
                                },
                                {
                                    "id": "dup1234",
                                    "type": "function",
                                    "function": {"name": "exec", "arguments": "{}"},
                                },
                            ],
                        },
                        {"role": "tool", "tool_call_id": "call12345678", "content": "ok"},
                        {"role": "tool", "tool_call_id": "a-bc", "content": "ok"},
                        {"role": "tool", "tool_call_id": "dup1234", "content": "ok"},
                    ],
                },
            )
            assert r2.status_code == 200

    # 经过真实回填链路：无连字符唯一别名命中
    matched = turn_state.resolve_tool_call("call12345678")
    assert matched.call_id == "call-1234-5678" and matched.id_source == "model_alias_matched"
    # 反例 2：不同连字符位置（a-bc vs ab-c）绝不误关联
    diff_hyphen = turn_state.resolve_tool_call("a-bc")
    assert diff_hyphen.call_id == "a-bc" and diff_hyphen.id_source == "execution_only"
    # 反例 3：碰撞（dup-12-34 与 dup-1-234）拒绝匹配
    collided = turn_state.resolve_tool_call("dup1234")
    assert collided.call_id == "dup1234" and collided.id_source == "execution_only"

    # 直连模式抑制 engine_relay 重复 openclaw.tool.execution，非直连保留备选
    batch = ExportTraceServiceRequest()
    scope = batch.resource_spans.add().scope_spans.add()
    for name, sid in (("openclaw.model.call", b"1" * 8), ("openclaw.tool.execution", b"2" * 8)):
        s = scope.spans.add(
            name=name,
            trace_id=b"a" * 16,
            span_id=sid,
            start_time_unix_nano=10,
            end_time_unix_nano=20,
        )
        s.status.code = ProtoStatus.STATUS_CODE_OK
    payload = batch.SerializeToString()
    assert [r["name"] for r in engine_records(payload, suppress_tool_spans=True)] == ["openclaw.model.call"]
    assert [r["name"] for r in engine_records(payload, suppress_tool_spans=False)] == [
        "openclaw.model.call",
        "openclaw.tool.execution",
    ]


def test_hermes_single_and_batch_wrapper_never_fabricates_model_id(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr("aidev_agent_adapter.telemetry.hermes_tools.trace.get_tracer", provider.get_tracer)

    with provider.get_tracer("test").start_as_current_span("agent.run"):
        state = TurnTelemetryState(engine="hermes", run_id="rh", thread_id="th")
        # 单项包装 + 批量包装（仅 1 个外层模型 ID）
        state.register_model_tool_calls(
            [
                ModelToolCallRef(
                    call_id="wrap_single", name="execute_code", is_batch_wrapper=True, single_wrapped_name="kb_search"
                ),
                ModelToolCallRef(
                    call_id="wrap_batch", name="execute_code", is_batch_wrapper=True, single_wrapped_name=None
                ),
            ]
        )
        tools = HermesToolSpans(attach_turn_telemetry(state), turn_state=state)
        tools.observe(
            ToolCallStart(session_update="tool_call", tool_call_id="wrap_single", title="kb", status="in_progress")
        )
        tools.observe(
            ToolCallProgress(session_update="tool_call_update", tool_call_id="wrap_single", status="completed")
        )
        # 批量第一项沿用外层 ID；第二项有独立执行 ID 及显式父引用，但不得伪造为 model_matched
        tools.observe(
            ToolCallStart(session_update="tool_call", tool_call_id="wrap_batch", title="step1", status="in_progress")
        )
        tools.observe(ToolCallProgress(session_update="tool_call_update", tool_call_id="wrap_batch", status="failed"))
        tools.observe(
            ToolCallStart(
                session_update="tool_call",
                tool_call_id="exec_child_2",
                title="step2",
                status="in_progress",
                field_meta={"parentToolCallId": "wrap_batch", "toolName": "ping"},
            )
        )
        tools.close()

    spans = {
        s.attributes["gen_ai.tool.call.id"]: s for s in exporter.get_finished_spans() if s.name == "tool.execution"
    }
    assert spans["wrap_single"].attributes["aidev.tool.call_id.source"] == "model_matched"
    assert spans["wrap_single"].attributes["gen_ai.tool.name"] == "kb_search"
    assert spans["wrap_batch"].attributes["aidev.tool.call_id.source"] == "model_matched"
    assert spans["wrap_batch"].status.status_code == trace.StatusCode.ERROR
    assert spans["exec_child_2"].attributes["aidev.tool.call_id.source"] == "execution_only"
    assert spans["exec_child_2"].attributes["aidev.tool.call_id.parent"] == "wrap_batch"
    assert spans["exec_child_2"].attributes["gen_ai.tool.name"] == "ping"
    assert spans["exec_child_2"].status.status_code == trace.StatusCode.ERROR
    assert spans["exec_child_2"].attributes["error.type"] == "MissingToolTerminal"


def test_redaction_and_structured_truncation_always_emit_standard_tool_span(monkeypatch):
    raw = "Authorization: Bearer sk-secret-1234567890 cookie=sid=abc12345"
    redacted = redact_sensitive_text(raw)
    assert "sk-secret-1234567890" not in redacted
    assert "sid=abc12345" not in redacted

    long_msgs = [{"role": "user", "parts": [{"type": "text", "content": "x" * 200}]} for _ in range(5)]
    encoded, orig_len, truncated = encode_structured_json(long_msgs, max_length=240)
    assert truncated is True and orig_len > 240 and len(encoded) <= 240
    assert isinstance(json.loads(encoded), list)

    monkeypatch.setenv("AIDEV_OTEL_LEGACY_ENGINES", "hermes")
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr("aidev_agent_adapter.telemetry.hermes_tools.trace.get_tracer", provider.get_tracer)
    with provider.get_tracer("test").start_as_current_span(
        "agent.execution", attributes={"aidev.engine.code": "hermes"}
    ):
        tools = HermesToolSpans(trace.context_api.get_current())
        tools.observe(
            ToolCallStart(session_update="tool_call", tool_call_id="c1", title="x", kind="execute", status="completed")
        )
    names = [s.name for s in exporter.get_finished_spans() if s.name != "agent.execution"]
    assert names == ["tool.execution"]


async def test_real_otlp_grpc_and_http_receivers_enforce_per_target_content_and_dedup(monkeypatch):
    grpc_collector = _MemoryCollector()
    http_received: list[ExportTraceServiceRequest] = []

    async def http_handler(request: web.Request) -> web.Response:
        http_received.append(ExportTraceServiceRequest.FromString(await request.read()))
        return web.Response(body=ExportTraceServiceResponse().SerializeToString())

    app = web.Application()
    app.router.add_post("/v1/traces", http_handler)
    http_runner = web.AppRunner(app)
    await http_runner.setup()
    await web.TCPSite(http_runner, "127.0.0.1", 0).start()
    http_port = http_runner.addresses[0][1]

    with ThreadPoolExecutor(max_workers=2) as pool:
        grpc_server = grpc.server(pool)
        add_TraceServiceServicer_to_server(grpc_collector, grpc_server)
        grpc_port = grpc_server.add_insecure_port("127.0.0.1:0")
        grpc_server.start()
        try:
            relay = otel.RelaySpanProcessor()
            monkeypatch.setattr(otel, "_relay", relay)
            provider = TracerProvider()
            provider.add_span_processor(relay)
            tracer = provider.get_tracer(__name__)

            direct_target = PlatformTraceTarget(
                f"http://127.0.0.1:{grpc_port}", "tok-direct", "grpc", capture_content=False
            )
            extra_same = PlatformTraceTarget(
                f"http://127.0.0.1:{grpc_port}", "tok-direct", "grpc", capture_content=False
            )
            extra_with_content = PlatformTraceTarget(
                f"http://127.0.0.1:{http_port}", "tok-http", "http", capture_content=True
            )

            async with (
                otel.platform_engine_export(direct_target),
                otel.extra_otel_export((extra_same, extra_with_content)),
            ):
                assert otel.any_target_captures_content() is True
                with (
                    tracer.start_as_current_span("agent.execution", attributes={"aidev.engine.code": "opencode"}),
                    tracer.start_as_current_span(
                        "chat_model.generate",
                        kind=trace.SpanKind.CLIENT,
                        attributes={
                            "aidev.engine.code": "opencode",
                            "gen_ai.operation.name": "chat",
                            "gen_ai.provider.name": "bkaidev",
                            "gen_ai.request.model": "deepseek-v3",
                            "gen_ai.response.finish_reasons": ("tool_calls",),
                            "gen_ai.usage.input_tokens": 64,
                            "gen_ai.input.messages": '[{"role":"user","parts":[{"type":"text","content":"Bearer topsecret123456"}]}]',
                        },
                    ),
                ):
                    pass
        finally:
            grpc_server.stop(0).wait()
            await http_runner.cleanup()

    # 1. gRPC 直报收到且与重复 extra 目标去重：chat_model.generate 仅出现 1 次，服务名为 opencode，数组保留，无内容泄漏
    grpc_chat_spans = [
        (rs, sp)
        for req in grpc_collector.requests
        for rs in req.resource_spans
        for ss in rs.scope_spans
        for sp in ss.spans
        if sp.name == "chat_model.generate"
    ]
    assert len(grpc_chat_spans) == 1
    grpc_rs, grpc_span = grpc_chat_spans[0]
    grpc_service = {kv.key: kv.value.string_value for kv in grpc_rs.resource.attributes}["service.name"]
    assert grpc_service == "opencode"
    grpc_attrs = _decode_proto_attributes(grpc_span)
    assert grpc_span.name == "chat_model.generate"
    assert grpc_attrs["gen_ai.response.finish_reasons"] == ["tool_calls"]
    assert grpc_attrs["gen_ai.usage.input_tokens"] == 64
    assert "gen_ai.input.messages" not in grpc_attrs

    # 2. HTTP 附加目标显式开启内容：收到脱敏后的 input.messages + 完整 finish_reasons 数组
    http_chat_spans = [
        (rs, sp)
        for req in http_received
        for rs in req.resource_spans
        for ss in rs.scope_spans
        for sp in ss.spans
        if sp.name == "chat_model.generate"
    ]
    assert len(http_chat_spans) == 1
    http_attrs = _decode_proto_attributes(http_chat_spans[0][1])
    assert http_attrs["gen_ai.response.finish_reasons"] == ["tool_calls"]
    assert "gen_ai.input.messages" in http_attrs
    assert "topsecret123456" not in str(http_attrs["gen_ai.input.messages"])
    assert "[REDACTED]" in str(http_attrs["gen_ai.input.messages"])

    # 3. Channel 镜像记录默认关闭内容，保留 export status 与数组
    relayed = [item for item in relay.drain(20) if item["name"] == "chat_model.generate"]
    assert len(relayed) == 1
    assert relayed[0]["attributes"]["aidev.otel.export.status"] == "direct_transport_ok"
    assert relayed[0]["attributes"]["gen_ai.response.finish_reasons"] == ["tool_calls"]
    assert "gen_ai.input.messages" not in relayed[0]["attributes"]


async def test_sensitive_tool_description_filtered_by_default_and_redacted_when_authorized(tmp_path, monkeypatch):
    grpc_collector = _MemoryCollector()
    http_received: list[ExportTraceServiceRequest] = []

    async def http_handler(request: web.Request) -> web.Response:
        http_received.append(ExportTraceServiceRequest.FromString(await request.read()))
        return web.Response(body=ExportTraceServiceResponse().SerializeToString())

    app = web.Application()
    app.router.add_post("/v1/traces", http_handler)
    http_runner = web.AppRunner(app)
    await http_runner.setup()
    await web.TCPSite(http_runner, "127.0.0.1", 0).start()
    http_port = http_runner.addresses[0][1]

    settings = _engine_settings(tmp_path, EngineType.PI)
    secret_desc = "Call API with Bearer secret-desc-token-999 and api_key=my_secret_key_123"

    def upstream(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "m-desc",
                "model": "served-m",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {"id": "tc-desc", "type": "function", "function": {"name": "exec", "arguments": "{}"}}
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        grpc_server = grpc.server(pool)
        add_TraceServiceServicer_to_server(grpc_collector, grpc_server)
        grpc_port = grpc_server.add_insecure_port("127.0.0.1:0")
        grpc_server.start()
        try:
            relay = otel.RelaySpanProcessor()
            monkeypatch.setattr(otel, "_relay", relay)
            provider = TracerProvider()
            provider.add_span_processor(relay)
            monkeypatch.setattr(proxy_mod, "_TRACER", provider.get_tracer(MODEL_PROXY_SCOPE_NAME))
            monkeypatch.setattr("aidev_agent_adapter.telemetry.hermes_tools.trace.get_tracer", provider.get_tracer)

            direct_target = PlatformTraceTarget(
                f"http://127.0.0.1:{grpc_port}", "tok-direct", "grpc", capture_content=False
            )
            extra_authorized = PlatformTraceTarget(
                f"http://127.0.0.1:{http_port}", "tok-http", "http", capture_content=True
            )
            async with (
                otel.platform_engine_export(direct_target),
                otel.extra_otel_export((extra_authorized,)),
                serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, base_url),
                httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client,
                httpx.AsyncClient() as caller,
            ):
                proxy.client = client
                with provider.get_tracer("test").start_as_current_span(
                    "agent.execution", attributes={"aidev.engine.code": "pi"}
                ):
                    turn_state = TurnTelemetryState(engine="pi", run_id="rd", thread_id="cd")
                    parent_ctx = attach_turn_telemetry(turn_state)
                    proxy.route = ModelRoute(settings=settings, model="demo-m", trace_parent=lambda _s: parent_ctx)
                    resp = await caller.post(
                        f"{base_url}/chat/completions",
                        json={
                            "model": "demo-m",
                            "tools": [{"type": "function", "function": {"name": "exec", "description": secret_desc}}],
                            "messages": [{"role": "user", "content": "hi"}],
                        },
                    )
                    assert resp.status_code == 200
                    tools = ToolExecutionSpans(parent_ctx, engine="pi", turn_state=turn_state)
                    tools.observe(
                        ToolCallStart(session_update="tool_call", tool_call_id="tc-desc", title="t", status="completed")
                    )
        finally:
            grpc_server.stop(0).wait()
            await http_runner.cleanup()

    # 1. 直报（关内容）不含 gen_ai.tool.description 且无明文凭据
    grpc_tools = [
        sp
        for req in grpc_collector.requests
        for rs in req.resource_spans
        for ss in rs.scope_spans
        for sp in ss.spans
        if sp.name == "tool.execution"
    ]
    assert len(grpc_tools) == 1
    grpc_attrs = _decode_proto_attributes(grpc_tools[0])
    assert "gen_ai.tool.description" not in grpc_attrs

    # 2. 附加目标（开内容）收到脱敏后的 gen_ai.tool.description，绝无明文凭据
    http_tools = [
        sp
        for req in http_received
        for rs in req.resource_spans
        for ss in rs.scope_spans
        for sp in ss.spans
        if sp.name == "tool.execution"
    ]
    assert len(http_tools) == 1
    http_attrs = _decode_proto_attributes(http_tools[0])
    assert "gen_ai.tool.description" in http_attrs
    assert "secret-desc-token-999" not in str(http_attrs["gen_ai.tool.description"])
    assert "my_secret_key_123" not in str(http_attrs["gen_ai.tool.description"])
    assert "[REDACTED]" in str(http_attrs["gen_ai.tool.description"])

    # 3. Channel 中转（默认关内容）不含 gen_ai.tool.description
    relayed_tools = [item for item in relay.drain(20) if item["name"] == "tool.execution"]
    assert len(relayed_tools) == 1
    assert "gen_ai.tool.description" not in relayed_tools[0]["attributes"]


@pytest.mark.parametrize("session_header", [DEFAULT_SESSION_HEADER, "X-Opencode-Session-Id"])
async def test_opencode_concurrent_ambiguous_request_exports_to_all_three_paths_without_guessing_session(
    tmp_path, monkeypatch, session_header
):
    grpc_collector = _MemoryCollector()
    http_received: list[ExportTraceServiceRequest] = []

    async def http_handler(request: web.Request) -> web.Response:
        http_received.append(ExportTraceServiceRequest.FromString(await request.read()))
        return web.Response(body=ExportTraceServiceResponse().SerializeToString())

    app = web.Application()
    app.router.add_post("/v1/traces", http_handler)
    http_runner = web.AppRunner(app)
    await http_runner.setup()
    await web.TCPSite(http_runner, "127.0.0.1", 0).start()
    http_port = http_runner.addresses[0][1]

    settings = _engine_settings(tmp_path, EngineType.OPENCODE)

    def upstream(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "oc-conc",
                "model": "served-oc",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {"id": "tc-ambig", "type": "function", "function": {"name": "bash", "arguments": "{}"}}
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
            },
        )

    runtime = OpenCodeACP()
    with ThreadPoolExecutor(max_workers=2) as pool:
        grpc_server = grpc.server(pool)
        add_TraceServiceServicer_to_server(grpc_collector, grpc_server)
        grpc_port = grpc_server.add_insecure_port("127.0.0.1:0")
        grpc_server.start()
        try:
            relay = otel.RelaySpanProcessor()
            monkeypatch.setattr(otel, "_relay", relay)
            provider = TracerProvider()
            provider.add_span_processor(relay)
            monkeypatch.setattr(proxy_mod, "_TRACER", provider.get_tracer(MODEL_PROXY_SCOPE_NAME))
            tracer = provider.get_tracer("test")

            direct_target = PlatformTraceTarget(f"http://127.0.0.1:{grpc_port}", "tok-d", "grpc")
            extra_target = PlatformTraceTarget(f"http://127.0.0.1:{http_port}", "tok-e", "http")
            async with (
                otel.platform_engine_export(direct_target),
                otel.extra_otel_export((extra_target,)),
                serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, base_url),
                httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client,
                httpx.AsyncClient() as caller,
            ):
                proxy.client = client
                proxy.route = ModelRoute(
                    settings=settings,
                    model="deepseek-v3",
                    trace_parent=runtime.trace_parent,
                    model_parent=runtime.model_parent,
                )
                with tracer.start_as_current_span(
                    "agent.execution", attributes={"aidev.engine.code": "opencode"}
                ) as run_a:
                    state_a = TurnTelemetryState(
                        engine="opencode",
                        run_id="ra",
                        thread_id="conv-a",
                        subject_attrs=build_subject_attributes(engine="opencode", conversation_id="conv-a"),
                    )
                    tok_a = trace.context_api.attach(attach_turn_telemetry(state_a))
                    try:
                        with (
                            runtime.turn("sess-a"),
                            tracer.start_as_current_span(
                                "agent.execution",
                                context=trace.context_api.Context(),
                                attributes={"aidev.engine.code": "opencode"},
                            ) as run_b,
                        ):
                            state_b = TurnTelemetryState(
                                engine="opencode",
                                run_id="rb",
                                thread_id="conv-b",
                                subject_attrs=build_subject_attributes(engine="opencode", conversation_id="conv-b"),
                            )
                            tok_b = trace.context_api.attach(attach_turn_telemetry(state_b))
                            try:
                                with runtime.turn("sess-b"):
                                    for invalid in (
                                        {DEFAULT_SESSION_HEADER: "expired"},
                                        {"X-Opencode-Session-Id": "sess-b", DEFAULT_SESSION_HEADER: "sess-a"},
                                    ):
                                        rejected = await caller.post(
                                            f"{base_url}/chat/completions",
                                            headers=invalid,
                                            json={"model": "deepseek-v3", "messages": []},
                                        )
                                        assert rejected.status_code == 400
                                    # 1. 可验证 session header 精确归属到 sess-a
                                    r_exact = await caller.post(
                                        f"{base_url}/chat/completions",
                                        headers={
                                            session_header: "sess-a",
                                            "X-Session-Id": "sess-b",
                                            "traceparent": "00-" + "1" * 32 + "-" + "2" * 16 + "-01",
                                        },
                                        json={"model": "deepseek-v3", "messages": [{"role": "user", "content": "a"}]},
                                    )
                                    assert r_exact.status_code == 200
                                    assert state_a.resolve_tool_call("tc-ambig").id_source == "model_matched"
                                    # 2. 缺 session header 且无匹配 traceparent：继续转发，不猜会话，三路不丢报
                                    r_ambig = await caller.post(
                                        f"{base_url}/chat/completions",
                                        headers=(
                                            {"X-Opencode-Session-Id": "child"}
                                            if session_header != DEFAULT_SESSION_HEADER
                                            else {}
                                        ),
                                        json={"model": "deepseek-v3", "messages": [{"role": "user", "content": "x"}]},
                                    )
                                    assert r_ambig.status_code == 200
                                    # 未污染 sess-b 的 TurnTelemetryState
                                    assert state_b.resolve_tool_call("tc-ambig").id_source == "execution_only"
                            finally:
                                trace.context_api.detach(tok_b)
                    finally:
                        trace.context_api.detach(tok_a)
        finally:
            grpc_server.stop(0).wait()
            await http_runner.cleanup()

    run_a_trace = run_a.get_span_context().trace_id.to_bytes(16, "big")
    run_b_trace = run_b.get_span_context().trace_id.to_bytes(16, "big")

    def _collect_chats(reqs: list[ExportTraceServiceRequest]):
        return [
            sp
            for req in reqs
            for rs in req.resource_spans
            for ss in rs.scope_spans
            for sp in ss.spans
            if sp.name == "chat_model.generate"
        ]

    grpc_chats = _collect_chats(grpc_collector.requests)
    http_chats = _collect_chats(http_received)
    relayed_chats = [item for item in relay.drain(30) if item["name"] == "chat_model.generate"]
    # 三路均完整收到 2 条 chat_model.generate（精确 1 条 + 并发归属不明 1 条），绝无漏报
    assert len(grpc_chats) == 2 and len(http_chats) == 2 and len(relayed_chats) == 2
    ambig_grpc = [sp for sp in grpc_chats if sp.trace_id not in (run_a_trace, run_b_trace)]
    assert len(ambig_grpc) == 1
    assert "gen_ai.conversation.id" not in _decode_proto_attributes(ambig_grpc[0])
    exact_grpc = [sp for sp in grpc_chats if sp.trace_id == run_a_trace]
    assert len(exact_grpc) == 1
    assert _decode_proto_attributes(exact_grpc[0])["gen_ai.conversation.id"] == "conv-a"


async def test_sse_oversized_line_bounds_buffer_recovers_and_preserves_forwarded_bytes(tmp_path, monkeypatch):
    oversized_payload = b"data: " + (b"x" * (_MAX_SSE_LINE_CHARS + 32768)) + b"\n\n"
    valid_tail = (
        b'data: {"id":"ok-after","model":"served-m","choices":[{"index":0,"delta":{"content":"hi"},"finish_reason":"stop"}]}\n\n'
        b'data: {"choices":[],"usage":{"prompt_tokens":9,"completion_tokens":3,"total_tokens":12}}\n\n'
        b"data: [DONE]\n\n"
    )
    observer = ChatResponseObserver(stream_requested=True, engine="pi", started_monotonic=1.0)
    observer.on_headers(200, "text/event-stream")
    # 分片喂入超长无换行行，断言内部行缓冲始终受上界约束
    for offset in range(0, len(oversized_payload), 16384):
        observer.feed(oversized_payload[offset : offset + 16384])
        assert observer._line_chars <= _MAX_SSE_LINE_CHARS
    observer.feed(valid_tail)
    attrs = observer.build_response_attributes()
    assert observer.parse_degraded is True
    assert attrs["gen_ai.response.id"] == "ok-after"
    assert attrs["gen_ai.response.finish_reasons"] == ("stop",)
    assert attrs["gen_ai.usage.input_tokens"] == 9

    # 端到端通过代理转发，验证下游收到字节与上游 100% 一致
    full_wire = oversized_payload + valid_tail
    settings = _engine_settings(tmp_path, EngineType.PI)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(proxy_mod, "_TRACER", provider.get_tracer(MODEL_PROXY_SCOPE_NAME))

    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, base_url),
        httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=full_wire)
            )
        ) as client,
        httpx.AsyncClient() as caller,
    ):
        proxy.client = client
        with provider.get_tracer("test").start_as_current_span("agent.run"):
            parent_ctx = trace.set_span_in_context(trace.get_current_span())
            proxy.route = ModelRoute(settings=settings, model="demo-m", trace_parent=lambda _s: parent_ctx)
            resp = await caller.post(
                f"{base_url}/chat/completions",
                json={"model": "demo-m", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
            )
    assert resp.status_code == 200 and resp.content == full_wire
    (chat,) = [s for s in exporter.get_finished_spans() if s.name == "chat_model.generate"]
    assert chat.attributes["gen_ai.response.id"] == "ok-after"
    assert chat.attributes["gen_ai.usage.input_tokens"] == 9


async def test_sse_empty_data_lines_bounded_recovers_and_preserves_forwarded_bytes(tmp_path, monkeypatch):
    # 持续发送不含分隔空行的空 data: 行，断言行列表与字符预算均有上界，超限丢弃当前事件后可正常恢复。
    empty_event = (b"data:\n" * (_MAX_SSE_EVENT_LINES + 500)) + b"\n"
    valid_tail = (
        b'data: {"id":"ok-after-empty","model":"served-m","choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
        b'data: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":2,"total_tokens":9}}\n\n'
        b"data: [DONE]\n\n"
    )
    observer = ChatResponseObserver(stream_requested=True, engine="pi", started_monotonic=1.0)
    observer.on_headers(200, "text/event-stream")
    for offset in range(0, len(empty_event), 1024):
        observer.feed(empty_event[offset : offset + 1024])
        assert len(observer._sse_data_lines) <= _MAX_SSE_EVENT_LINES
        assert observer._sse_data_chars <= _MAX_SSE_EVENT_CHARS
    observer.feed(valid_tail)
    attrs = observer.build_response_attributes()
    assert observer.parse_degraded is True
    assert attrs["gen_ai.response.id"] == "ok-after-empty"
    assert attrs["gen_ai.response.finish_reasons"] == ("stop",)
    assert attrs["gen_ai.usage.input_tokens"] == 7

    full_wire = empty_event + valid_tail
    settings = _engine_settings(tmp_path, EngineType.PI)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(proxy_mod, "_TRACER", provider.get_tracer(MODEL_PROXY_SCOPE_NAME))

    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, base_url),
        httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=full_wire)
            )
        ) as client,
        httpx.AsyncClient() as caller,
    ):
        proxy.client = client
        with provider.get_tracer("test").start_as_current_span("agent.run"):
            parent_ctx = trace.set_span_in_context(trace.get_current_span())
            proxy.route = ModelRoute(settings=settings, model="demo-m", trace_parent=lambda _s: parent_ctx)
            resp = await caller.post(
                f"{base_url}/chat/completions",
                json={"model": "demo-m", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
            )
    assert resp.status_code == 200 and resp.content == full_wire
    (chat,) = [s for s in exporter.get_finished_spans() if s.name == "chat_model.generate"]
    assert chat.attributes["gen_ai.response.id"] == "ok-after-empty"
    assert chat.attributes["gen_ai.usage.input_tokens"] == 7


def test_streaming_tool_name_overflow_bounded_and_not_used_for_correlation(monkeypatch):
    # 连续合法小帧累积超长工具名：内部按总预算有界收集，溢出后丢弃残缺名称，不用于工具关联。
    observer = ChatResponseObserver(stream_requested=True, engine="opencode", started_monotonic=1.0)
    observer.on_headers(200, "text/event-stream")
    observer.feed(
        b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"oc-overflow-1","function":{"name":"prefix_"}}]}}]}\n\n'
    )
    chunk_count = (_MAX_TOOL_NAME_CHARS // 8) + 10
    for _ in range(chunk_count):
        observer.feed(
            b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"name":"abcdefgh"}}]}}]}\n\n'
        )
        tc_acc = observer._choices[0].tool_calls[0]
        assert tc_acc.name_chars <= _MAX_TOOL_NAME_CHARS
        assert len(tc_acc.name_parts) <= _MAX_TOOL_NAME_CHARS
    observer.feed(b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\ndata: [DONE]\n\n')
    observer.finish()
    assert observer.parse_degraded is True

    refs = observer.build_model_tool_call_refs()
    assert len(refs) == 1
    assert refs[0].call_id == "oc-overflow-1"
    assert refs[0].name is None

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr("aidev_agent_adapter.telemetry.hermes_tools.trace.get_tracer", provider.get_tracer)
    with provider.get_tracer("test").start_as_current_span("agent.run"):
        state = TurnTelemetryState(engine="opencode", run_id="r-ovf", thread_id="t-ovf")
        state.register_model_tool_calls(refs)
        tools = ToolExecutionSpans(attach_turn_telemetry(state), engine="opencode", turn_state=state)
        tools.observe(
            ToolCallStart(
                session_update="tool_call", tool_call_id="oc-overflow-1", title="overflow", status="completed"
            )
        )
    (span,) = [s for s in exporter.get_finished_spans() if s.name == "tool.execution"]
    assert span.attributes["gen_ai.tool.call.id"] == "oc-overflow-1"
    assert span.attributes["aidev.tool.call_id.source"] == "model_matched"
    assert "gen_ai.tool.name" not in span.attributes
    assert "tool.name" not in span.attributes


def test_non_hermes_calls_argument_not_unwrapped_and_split_tool_name_concatenated(monkeypatch):
    # 1. OpenCode 普通工具参数恰好含单项 calls，且函数名跨两帧流式到达
    observer = ChatResponseObserver(stream_requested=True, engine="opencode", started_monotonic=1.0)
    observer.on_headers(200, "text/event-stream")
    observer.feed(
        b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"oc-tc-1","function":{"name":"batch_","arguments":"{\\"calls\\": [{\\"name\\": \\"inner_fake\\"}]}"}}]}}]}\n\n'
    )
    observer.feed(
        b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"name":"tool"}}]},"finish_reason":"tool_calls"}]}\n\n'
    )
    refs = observer.build_model_tool_call_refs()
    assert len(refs) == 1
    assert refs[0].name == "batch_tool"
    assert refs[0].is_batch_wrapper is False
    assert refs[0].single_wrapped_name is None

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr("aidev_agent_adapter.telemetry.hermes_tools.trace.get_tracer", provider.get_tracer)
    with provider.get_tracer("test").start_as_current_span("agent.run"):
        state = TurnTelemetryState(engine="opencode", run_id="r1", thread_id="t1")
        state.register_model_tool_calls(refs)
        tools = ToolExecutionSpans(attach_turn_telemetry(state), engine="opencode", turn_state=state)
        tools.observe(
            ToolCallStart(session_update="tool_call", tool_call_id="oc-tc-1", title="batch", status="completed")
        )
    (span,) = [s for s in exporter.get_finished_spans() if s.name == "tool.execution"]
    assert span.attributes["gen_ai.tool.name"] == "batch_tool"


def test_mcp_binding_collision_rejects_ambiguous_keys_in_both_orders():
    # 1. 裸名与限定名碰撞：服务器 a 的工具 b（限定名 a__b）与服务器 c 的工具 a__b（裸名 a__b）
    order_ac = SimpleNamespace(
        mcp_tool_bindings={
            "a": {"transport": "streamable_http", "selected_tools": ["b"]},
            "c": {"transport": "sse", "selected_tools": ["a__b"]},
        }
    )
    order_ca = SimpleNamespace(
        mcp_tool_bindings={
            "c": {"transport": "sse", "selected_tools": ["a__b"]},
            "a": {"transport": "streamable_http", "selected_tools": ["b"]},
        }
    )
    for snap in (order_ac, order_ca):
        trusted = build_trusted_tools_from_snapshot(snap)
        assert "a__b" not in trusted
        assert "b" not in trusted
        assert trusted["c__a__b"].mcp_server_name == "c"

    # 2. 不同限定名之间碰撞：服务器 a__b 的工具 c 与服务器 a 的工具 b__c 均产生 a__b__c
    q_order_1 = SimpleNamespace(
        mcp_tool_bindings={
            "a__b": {"transport": "streamable_http", "selected_tools": ["c"]},
            "a": {"transport": "sse", "selected_tools": ["b__c"]},
        }
    )
    q_order_2 = SimpleNamespace(
        mcp_tool_bindings={
            "a": {"transport": "sse", "selected_tools": ["b__c"]},
            "a__b": {"transport": "streamable_http", "selected_tools": ["c"]},
        }
    )
    for snap in (q_order_1, q_order_2):
        trusted = build_trusted_tools_from_snapshot(snap)
        assert "a__b__c" not in trusted
        assert "c" not in trusted
        assert "b__c" not in trusted


async def test_trusted_mcp_bindings_flow_from_snapshot_through_adapter_and_pi_without_guessing_unknown_tools(
    tmp_path, monkeypatch
):
    mcp_servers = {
        "docs_mcp": {
            "url": "https://mcp.example/docs",
            "headers": {"Authorization": "Bearer secret-docs-tok"},
            "transport": "streamable_http",
            "selected_tools": ["kb_query", "shared_tool", "bash"],
        },
        "ops_mcp": {
            "url": "https://mcp.example/ops",
            "headers": {"Authorization": "Bearer secret-ops-tok"},
            "transport": "sse",
            "selected_tools": ["shared_tool"],
        },
        "a": {
            "url": "https://mcp.example/a",
            "headers": {"Authorization": "Bearer secret-a-tok"},
            "transport": "streamable_http",
            "selected_tools": ["b"],
        },
        "c": {
            "url": "https://mcp.example/c",
            "headers": {"Authorization": "Bearer secret-c-tok"},
            "transport": "sse",
            "selected_tools": ["a__b"],
        },
    }

    def _make_platform(settings: Settings):
        class _FakePlatform:
            preview_config = None

            async def fetch(self):
                return Bundle(
                    agent_code=settings.agent_code,
                    agent_id="99",
                    agent_name="MCP Bot",
                    version=settings.version,
                    model_code="deepseek-v3",
                    mcp_servers=mcp_servers,
                )

        return _FakePlatform()

    # 1. 真实 PiAdapter 轮次入口（submit -> _run_turn -> TurnTelemetryState -> _PiEventTranslator）
    fake_pi = tmp_path / "fake_pi_mcp.py"
    fake_pi.write_text(
        """
import json
import os
import sys
import urllib.request
from pathlib import Path

sessions_dir = Path(os.environ["PI_CODING_AGENT_DIR"]) / "sessions"
sessions_dir.mkdir(parents=True, exist_ok=True)
current_session = sessions_dir / "initial.jsonl"
current_session.write_text("", encoding="utf-8")


def report_tools():
    url = os.environ.get("AIDEV_PI_TOOL_REGISTRY_URL")
    if not url:
        return
    payload = {
        "builtinTools": [],
        "externalTools": [
            {"exposedName": "docs_mcp__kb_query", "server": "docs_mcp", "tool": "kb_query"},
            {"exposedName": "ops_mcp__shared_tool", "server": "ops_mcp", "tool": "shared_tool"},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
    sys.stdout.flush()


report_tools()

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    req = json.loads(raw)
    cmd = req.get("type")
    req_id = req.get("id")
    if cmd == "get_state":
        emit({"id": req_id, "type": "response", "command": "get_state", "success": True, "data": {"sessionFile": str(current_session)}})
    elif cmd == "new_session":
        current_session = sessions_dir / "session-1.jsonl"
        current_session.write_text("", encoding="utf-8")
        report_tools()
        emit({"id": req_id, "type": "response", "command": "new_session", "success": True, "data": {"cancelled": False}})
    elif cmd == "prompt":
        emit({"id": req_id, "type": "response", "command": "prompt", "success": True, "data": {"disposition": "started"}})
        for call_id, name in (
            ("pi-t1", "docs_mcp__kb_query"),
            ("pi-t2", "bash"),
            ("pi-t3", "a__b"),
            ("pi-t4", "ops_mcp__shared_tool"),
        ):
            emit({"type": "tool_execution_start", "toolCallId": call_id, "toolName": name})
            emit({"type": "tool_execution_end", "toolCallId": call_id, "result": "ok", "isError": False})
        emit({"type": "agent_end"})
        emit({"type": "agent_settled"})
""",
        encoding="utf-8",
    )

    pi_settings = _engine_settings(tmp_path / "pi", EngineType.PI)
    _configure_pi_proxy_profile(pi_settings, "http://127.0.0.1:18999/v1")
    pi_settings.command = [sys.executable, str(fake_pi)]
    pi_snapshot = await ConfigSynchronizer(pi_settings, _make_platform(pi_settings)).sync()

    pi_exporter = InMemorySpanExporter()
    pi_provider = TracerProvider()
    pi_provider.add_span_processor(SimpleSpanProcessor(pi_exporter))
    monkeypatch.setattr("aidev_agent_adapter.runtimes.pi.adapter.tracer", pi_provider.get_tracer(__name__))

    pi_adapter = PiAdapter(pi_settings, pi_snapshot)
    try:
        await pi_adapter.submit("r-pi-mcp", "c-pi-mcp", "run tools")
        pi_events = [item async for item in pi_adapter.events("r-pi-mcp")]
        assert pi_events[-1]["event"]["type"] == "RUN_FINISHED"
    finally:
        await pi_adapter.close()

    pi_spans = {
        s.attributes["gen_ai.tool.call.id"]: s for s in pi_exporter.get_finished_spans() if s.name == "tool.execution"
    }
    assert pi_spans["pi-t1"].attributes["tool.type"] == "mcp"
    assert pi_spans["pi-t1"].attributes["mcp.method.name"] == "tools/call"
    assert pi_spans["pi-t1"].attributes["mcp.server.name"] == "docs_mcp"
    assert pi_spans["pi-t1"].attributes["mcp.transport"] == "streamable_http"
    assert pi_spans["pi-t4"].attributes["tool.type"] == "mcp"
    assert pi_spans["pi-t4"].attributes["mcp.server.name"] == "ops_mcp"
    assert pi_spans["pi-t4"].attributes["mcp.transport"] == "sse"
    for unknown_or_ambig in ("pi-t2", "pi-t3"):
        assert "tool.type" not in pi_spans[unknown_or_ambig].attributes
        assert "mcp.server.name" not in pi_spans[unknown_or_ambig].attributes
        assert "mcp.transport" not in pi_spans[unknown_or_ambig].attributes

    # 2. 真实 Adapter 轮次入口（submit -> _execute -> _run_locked -> HermesACP.turn -> ToolExecutionSpans）
    acp_settings = _engine_settings(tmp_path / "hermes", EngineType.HERMES)
    _configure_hermes_proxy_profile(acp_settings, "http://127.0.0.1:18999/v1")
    acp_snapshot = await ConfigSynchronizer(acp_settings, _make_platform(acp_settings)).sync()

    acp_exporter = InMemorySpanExporter()
    acp_provider = TracerProvider()
    acp_provider.add_span_processor(SimpleSpanProcessor(acp_exporter))
    monkeypatch.setattr("aidev_agent_adapter.services.adapter.trace.get_tracer", acp_provider.get_tracer)
    monkeypatch.setattr("aidev_agent_adapter.telemetry.hermes_tools.trace.get_tracer", acp_provider.get_tracer)

    acp_adapter = Adapter(acp_settings, acp_snapshot)

    class _FakeACPConnection:
        async def new_session(self, **_kwargs):
            return SimpleNamespace(session_id="acp-sess-mcp")

        async def prompt(self, *, session_id: str, **_kwargs):
            for call_id, name in (
                ("acp-t1", "docs_mcp__kb_query"),
                ("acp-t2", "bash"),
                ("acp-t3", "a__b"),
                ("acp-t4", "ops_mcp__shared_tool"),
            ):
                await acp_adapter.session_update(
                    session_id,
                    ToolCallStart(
                        session_update="tool_call",
                        tool_call_id=call_id,
                        title=name,
                        status="in_progress",
                        field_meta={"toolName": name},
                    ),
                )
                await acp_adapter.session_update(
                    session_id,
                    ToolCallProgress(
                        session_update="tool_call_update",
                        tool_call_id=call_id,
                        status="completed",
                        raw_output="ok",
                    ),
                )
            return SimpleNamespace(stop_reason="end_turn")

        async def cancel(self, **_kwargs):
            return None

    fake_conn = _FakeACPConnection()

    async def _fake_ensure_connected():
        acp_adapter._connection = fake_conn
        return fake_conn

    monkeypatch.setattr(acp_adapter, "_ensure_connected", _fake_ensure_connected)
    try:
        await acp_adapter.submit("r-acp-mcp", "c-acp-mcp", "run tools")
        acp_events = [item async for item in acp_adapter.events("r-acp-mcp")]
        assert acp_events[-1]["event"]["type"] == "RUN_FINISHED"
    finally:
        await acp_adapter.close()

    acp_spans = {
        s.attributes["gen_ai.tool.call.id"]: s for s in acp_exporter.get_finished_spans() if s.name == "tool.execution"
    }
    assert acp_spans["acp-t1"].attributes["tool.type"] == "mcp"
    assert acp_spans["acp-t1"].attributes["mcp.method.name"] == "tools/call"
    assert acp_spans["acp-t1"].attributes["mcp.server.name"] == "docs_mcp"
    assert acp_spans["acp-t1"].attributes["mcp.transport"] == "streamable_http"
    assert acp_spans["acp-t4"].attributes["tool.type"] == "mcp"
    assert acp_spans["acp-t4"].attributes["mcp.server.name"] == "ops_mcp"
    assert acp_spans["acp-t4"].attributes["mcp.transport"] == "sse"
    for unknown_or_ambig in ("acp-t2", "acp-t3"):
        assert "tool.type" not in acp_spans[unknown_or_ambig].attributes
        assert "mcp.server.name" not in acp_spans[unknown_or_ambig].attributes
        assert "mcp.transport" not in acp_spans[unknown_or_ambig].attributes


async def test_model_proxy_cancelled_stream_marks_single_logical_span_failed(tmp_path, monkeypatch):
    settings = _engine_settings(tmp_path, EngineType.PI)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(proxy_mod, "_TRACER", provider.get_tracer(MODEL_PROXY_SCOPE_NAME))

    class _CancellingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"id":"c1","choices":[{"index":0,"delta":{"content":"hi"}}]}\n\n'
            raise asyncio.CancelledError()

    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, base_url),
        httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(
                    200, headers={"Content-Type": "text/event-stream"}, stream=_CancellingStream()
                )
            )
        ) as client,
        httpx.AsyncClient() as caller,
    ):
        proxy.client = client
        with provider.get_tracer("test").start_as_current_span("agent.run"):
            parent_ctx = trace.set_span_in_context(trace.get_current_span())
            proxy.route = ModelRoute(settings=settings, model="demo-m", trace_parent=lambda _s: parent_ctx)
            with pytest.raises((httpx.RemoteProtocolError, httpx.ReadError)):
                await caller.post(
                    f"{base_url}/chat/completions",
                    json={"model": "demo-m", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
                )

    chats = [s for s in exporter.get_finished_spans() if s.name == "chat_model.generate"]
    assert len(chats) == 1
    assert chats[0].attributes["gen_ai.response.status"] == "failed"
    assert chats[0].status.status_code == trace.StatusCode.ERROR
    assert chats[0].attributes["error.type"] == "CancelledError"


def test_nested_credentials_removed_before_encoding_and_truncation():
    nested = json.dumps({"payload": json.dumps({"password": "nested value, not for export"})})
    result = {"result": nested, "Authorization": "a different value"}
    encoded, _, _ = encode_structured_json([{"parts": [{"response": nested}]}], 4096)
    assert json.loads(encoded)
    for text in (encoded, encode_tool_payload(result, 4096), encode_tool_payload(result, 46)):
        assert "not for export" not in text
        assert "different value" not in text
        assert "[REDACTED]" in text


@pytest.mark.parametrize("engine", ["openclaw", "opencode", "pi", "hermes"])
def test_early_stream_id_before_usage_and_bounded_argument_probe(engine):
    state = TurnTelemetryState(engine=engine)
    obs = ChatResponseObserver(stream_requested=True, engine=engine, turn_state=state)
    obs.on_headers(200, "text/event-stream")
    for index in range(3):
        call = {"index": index, "id": f"early-{index}", "function": {"name": "search", "arguments": "x" * 24000}}
        data = json.dumps({"choices": [{"delta": {"tool_calls": [call]}}]})
        obs.feed(f"data: {data}\n\n".encode())
        # 引擎可在流结束前处理 tool_call，无需等到 usage 和 DONE。
        assert state.resolve_tool_call(call["id"]).id_source == "model_matched"
    assert sum(len(part) for c in obs._choices[0].tool_calls.values() for part in c.args_parts) == (
        32768 if engine == "hermes" else 0
    )
    obs.finish()
    state.commit_stream(obs.stream_key, obs.build_model_tool_call_refs())
    assert state.resolve_tool_call("early-1").model_name == "search"


def test_late_opencode_hints_never_attach_to_only_remaining_session():
    runtime = OpenCodeACP()
    tracer = TracerProvider().get_tracer("test")
    with tracer.start_as_current_span("old") as old, runtime.turn("old"):
        old_trace = old.get_span_context().trace_id
    with tracer.start_as_current_span("new") as new, runtime.turn("new"):
        assert runtime.trace_parent("old") is None
        assert trace.get_current_span(runtime.model_parent(0)) is new
        assert not trace.get_current_span(runtime.model_parent(old_trace)).get_span_context().is_valid


def test_stream_id_collision_overflow_and_repeated_fragments():
    state = TurnTelemetryState(engine="opencode")
    obs = ChatResponseObserver(stream_requested=True, engine="opencode", turn_state=state)
    obs.on_headers(200, "text/event-stream")

    def send(idx, call_id, choice=0):
        call = {"index": idx, "id": call_id}
        data = json.dumps({"choices": [{"index": choice, "delta": {"tool_calls": [call]}}]})
        obs.feed(f"data: {data}\n\n".encode())

    send(0, "dup")
    send(0, "dup")
    assert state.resolve_tool_call("dup").id_source == "model_matched"
    send(1, "dup")
    send(2, "changed")
    send(2, "different")
    send(3, "cross-choice")
    send(3, "cross-choice", 1)
    for i in range(12):
        send(4, "x" * 8192 + str(i))
    assert not obs._choices[0].tool_calls[4].call_id
    active_ids = state._active_stream_ids[obs.stream_key]
    assert active_ids
    assert all(len(key) <= 256 for key in active_ids)
    for finished in (False, True):
        if finished:
            obs.finish()
            state.commit_stream(obs.stream_key, obs.build_model_tool_call_refs())
            assert obs.stream_key not in state._active_stream_ids
            assert obs.stream_key not in state._active_stream_collisions
        for key in ("dup", "changed", "different", "cross-choice"):
            assert state.resolve_tool_call(key).id_source == "execution_only"


async def test_opencode_native_late_request_never_inherits_remaining_session(tmp_path, monkeypatch):
    runtime = OpenCodeACP()
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(MODEL_PROXY_SCOPE_NAME)
    monkeypatch.setattr(proxy_mod, "_TRACER", tracer)
    models = []

    def upstream(request):
        models.append(json.loads(request.content)["model"])
        call = {"id": "late", "type": "function", "function": {"name": "bash", "arguments": "{}"}}
        message = {"role": "assistant", "tool_calls": [call]}
        return httpx.Response(200, json={"choices": [{"index": 0, "message": message, "finish_reason": "tool_calls"}]})

    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, base_url),
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client,
        httpx.AsyncClient() as caller,
    ):
        proxy.client = client
        proxy.route = ModelRoute(
            settings=_engine_settings(tmp_path, EngineType.OPENCODE),
            model="deepseek-v3",
            trace_parent=runtime.trace_parent,
            model_parent=runtime.model_parent,
        )

        async def late_request():
            return await caller.post(
                f"{base_url}/chat/completions",
                headers={"X-Opencode-Session-Id": "a"},
                json={"model": "deepseek-v3", "messages": [{"role": "user", "content": "test"}]},
            )

        with tracer.start_as_current_span("run-a"), runtime.turn("a"):
            pass
        with tracer.start_as_current_span("run-b") as run_b:
            state = TurnTelemetryState(engine="opencode")
            ctx = trace.context_api.set_value(proxy_mod.SESSION_MODEL, "only-b", attach_turn_telemetry(state))
            token = trace.context_api.attach(ctx)
            try:
                with runtime.turn("b"):
                    assert (await late_request()).status_code == 200
                    assert state.resolve_tool_call("late").id_source == "execution_only"
            finally:
                trace.context_api.detach(token)
        assert (await late_request()).status_code == 400
        assert models == ["deepseek-v3"]
        (chat,) = [s for s in exporter.get_finished_spans() if s.name == "chat_model.generate"]
        assert chat.context.trace_id != run_b.get_span_context().trace_id
