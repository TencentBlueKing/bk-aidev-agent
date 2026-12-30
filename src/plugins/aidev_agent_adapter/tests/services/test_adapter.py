import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from acp.schema import AgentMessageChunk, TextContentBlock, ToolCallProgress, ToolCallStart
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.protocols import models
from aidev_agent_adapter.protocols.events import EventMapper
from aidev_agent_adapter.runtimes.hermes.acp import HermesACP
from aidev_agent_adapter.services import adapter as adapter_service
from aidev_agent_adapter.services.adapter import Adapter
from aidev_agent_adapter.services.journal import Journal
from aidev_agent_adapter.services.proxies import ModelRoute, serve_model_proxy
from aidev_agent_adapter.telemetry.hermes_tools import ToolExecutionSpans
from aidev_agent_adapter.telemetry.otel import RelaySpanProcessor, _engine_span
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from websockets.asyncio.server import serve as ws_serve


async def collect(adapter, run_id="r1", thread_id="t1", text="hello", after=0, **submit_kwargs):
    await adapter.submit(run_id, thread_id, text, **submit_kwargs)
    return [event async for event in adapter.events(run_id, after)]


async def test_real_stdio_mapping_and_duplicate_request(adapter):
    events = await collect(adapter)
    types = [item["event"]["type"] for item in events]
    assert types[0] == "RUN_STARTED" and types[-1] == "RUN_FINISHED"
    assert types.count("TEXT_MESSAGE_CONTENT") == 2  # identical valid deltas are not discarded
    args = [item["event"] for item in events if item["event"]["type"] == "TOOL_CALL_ARGS"]
    assert [json.loads(item["delta"]) for item in args] == [{"q": "final"}]
    assert all(item["threadId"] == "t1" and item["runId"] == "r1" for item in events)
    assert len({item["eventId"] for item in events}) == len(events)
    assert await collect(adapter, after=3) == events[3:]


@pytest.mark.parametrize("field", ["text", "thread_id"])
async def test_same_run_cannot_be_rebound(adapter, field):
    await collect(adapter)
    values = {"text": "hello", "thread_id": "t1"}
    values[field] = "other"
    with pytest.raises(ValueError, match="different request"):
        await adapter.submit("r1", **values)


async def test_consumer_disconnect_replays_without_rerunning(adapter):
    await adapter.submit("r1", "t1", "slow")
    stream = adapter.events("r1")
    first = await anext(stream)
    await stream.aclose()
    rest = [item async for item in adapter.events("r1", first["sequence"])]
    assert first["event"]["type"] == "RUN_STARTED"
    assert rest[-1]["event"]["type"] == "RUN_FINISHED"
    assert not any(item["event"]["type"] == "RUN_STARTED" for item in rest)


@pytest.mark.parametrize("text", ["crash", "timeout"])
async def test_transport_failure_is_terminal_and_not_retried(adapter, text):
    await adapter._ensure_connected()
    adapter.settings.prompt_timeout = 0.3
    events = await collect(adapter, text=text)
    assert events[-1]["event"]["type"] == "RUN_ERROR"
    assert events[-1]["event"]["code"] == "EXECUTION_UNKNOWN"
    assert await collect(adapter, text=text) == events
    second = await collect(adapter, run_id="r2", thread_id="t1")
    assert second[-1]["event"]["type"] == "RUN_ERROR"


@pytest.mark.parametrize("text", ["permission", "cancelled"])
async def test_permission_denied_and_agent_stop_reason(adapter, text):
    events = await collect(adapter, text=text)
    assert events[-1]["event"]["type"] == "RUN_FINISHED"
    assert events[-1]["event"]["result"]["stopReason"] == ("cancelled" if text == "cancelled" else "end_turn")


async def test_serial_turns_keep_session(adapter):
    await adapter.submit("r1", "t1", "slow")
    await adapter.submit("r2", "t1", "hello")
    for run_id in ("r1", "r2"):
        events = [item async for item in adapter.events(run_id)]
        assert events[-1]["event"]["type"] == "RUN_FINISHED"
    assert adapter._sessions == {"t1": "session-1"}


async def test_cancel_before_task_scheduled_is_terminal(adapter):
    await adapter.submit("r1", "t1", "hello")
    await adapter.cancel("r1")
    events = [item async for item in adapter.events("r1")]
    assert events[-1]["event"]["code"] == "CANCELLED_BEFORE_DISPATCH"


async def test_cancel_inflight_does_not_report_success(adapter):
    await adapter.submit("r1", "t1", "slow")
    await asyncio.sleep(0.1)
    await adapter.cancel("r1")
    events = [item async for item in adapter.events("r1")]
    assert events[-1]["event"]["type"] == "RUN_ERROR"
    assert not any(item["event"]["type"] == "RUN_FINISHED" for item in events)


def test_journal_restart_recovers_once_and_identity_is_bound(tmp_path):
    journal = Journal(tmp_path / "journal", "identity")
    journal.claim("run", "thread", {"input": "x"})
    EventMapper(journal, "run", "thread")
    journal.close()
    journal = Journal(tmp_path / "journal", "identity")
    assert [event["event"]["type"] for event in journal.replay("run")] == ["RUN_STARTED", "RUN_ERROR"]
    journal.close()
    with pytest.raises(ValueError, match="identity mismatch"):
        Journal(tmp_path / "journal", "other")
    journal = Journal(tmp_path / "journal", "identity")
    assert len(journal.replay("run")) == 2
    journal.close()


def test_late_updates_cannot_follow_terminal(tmp_path):
    journal = Journal(tmp_path / "journal", "id")
    journal.claim("run", "thread", {})
    mapper = EventMapper(journal, "run", "thread")
    mapper.finish("end_turn")
    mapper.update(
        AgentMessageChunk(session_update="agent_message_chunk", content=TextContentBlock(type="text", text="late"))
    )
    mapper.finish(error="LATE")
    assert len(journal.replay("run")) == 2
    journal.close()


def test_two_instances_cannot_own_same_journal(tmp_path):
    journal = Journal(tmp_path / "journal", "id")
    with pytest.raises(RuntimeError, match="already running"):
        Journal(tmp_path / "journal", "id")
    journal.close()


async def test_terminal_emitted_while_consumer_pauses_is_not_lost(adapter):
    await adapter.submit("r1", "t1", "hello")
    stream = adapter.events("r1")
    await anext(stream)
    while not adapter.journal.terminal("r1"):
        await asyncio.sleep(0.02)
    remaining = [item async for item in stream]
    assert remaining[-1]["event"]["type"] == "RUN_FINISHED"


async def test_restart_replays_old_run_but_rejects_lost_thread(adapter):
    adapter.settings.ephemeral_state = True
    adapter._persist_sessions = False
    old = await collect(adapter)
    await adapter.close()
    restarted = Adapter(adapter.settings, adapter.snapshot)
    try:
        assert await collect(restarted) == old
        events = await collect(restarted, run_id="r2")
        assert events[-1]["event"]["code"] == "SESSION_NOT_RECOVERABLE"
        new = await collect(restarted, run_id="r3", thread_id="new-thread")
        assert new[-1]["event"]["type"] == "RUN_FINISHED"
    finally:
        await restarted.close()


async def test_foreign_acp_session_cannot_contaminate_run(adapter):
    await adapter.submit("r1", "t1", "slow")
    async with asyncio.timeout(2):
        while not adapter._active:
            await asyncio.sleep(0.01)
    await adapter.session_update(
        "foreign-session",
        AgentMessageChunk(session_update="agent_message_chunk", content=TextContentBlock(type="text", text="foreign")),
    )
    events = [item async for item in adapter.events("r1")]
    assert all(item["event"].get("delta") != "foreign" for item in events)


async def test_two_threads_complete_independently(adapter, controlled_connection, monkeypatch):
    connection = controlled_connection
    session_ids = iter(["slow-session", "fast-session"])

    async def new_session(**kwargs):
        return SimpleNamespace(session_id=next(session_ids))

    monkeypatch.setattr(connection, "new_session", new_session)
    await adapter.submit("slow-run", "thread-a", "first")
    await asyncio.wait_for(connection.first_started.wait(), 1)
    await adapter.submit("fast-run", "thread-b", "next")
    try:
        async with asyncio.timeout(1):
            fast = [event async for event in adapter.events("fast-run")]
        assert fast[-1]["event"]["type"] == "RUN_FINISHED"
        assert all(event["threadId"] == "thread-b" for event in fast)
        assert not adapter.journal.terminal("slow-run")
        await adapter.session_update(
            "slow-session",
            AgentMessageChunk(session_update="agent_message_chunk", content=TextContentBlock(type="text", text="A")),
        )
    finally:
        connection.finish_first.set()
    slow = [event async for event in adapter.events("slow-run")]
    assert slow[-1]["event"]["type"] == "RUN_FINISHED"
    assert [event["event"]["delta"] for event in slow if event["event"]["type"] == "TEXT_MESSAGE_CONTENT"] == ["A"]


async def test_interleaved_runs_propagate_own_parent_to_acp(adapter, controlled_connection, monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(trace, "get_tracer", lambda name: tracer)
    monkeypatch.setenv(
        "AIDEV_TRACE_IDENTITY",
        json.dumps(
            {
                "aidev.agent.code": "demo",
                "aidev.username": "alice",
                "aidev.sandbox.id": 5,
                "aidev.engine.code": "openclaw",
                "aidev.engine.version": "0.0.3",
                "access_token": "private",
            }
        ),
    )
    seen = {}
    original_prompt = controlled_connection.prompt

    async def capture(session_id, prompt, **metadata):
        seen[prompt[0].text] = metadata["traceparent"]
        return await original_prompt(session_id, prompt)

    monkeypatch.setattr(controlled_connection, "prompt", capture)
    for run, text in [("a", "first"), ("b", "second")]:
        with tracer.start_as_current_span(run):
            await adapter.submit(run, run, text)
        if run == "a":
            await asyncio.wait_for(controlled_connection.first_started.wait(), 1)
    try:
        await asyncio.wait_for(controlled_connection.second_started.wait(), 1)
    finally:
        controlled_connection.finish_first.set()
    for run in ("a", "b"):
        events = [item async for item in adapter.events(run)]
        assert events[-1]["event"]["type"] == "RUN_FINISHED"
    spans = exporter.get_finished_spans()
    parents = {span.name: span.context for span in spans if span.name in {"a", "b"}}
    assert parents["a"].trace_id != parents["b"].trace_id
    for span_name in ("turn.queue", "agent.execution"):
        children = [span for span in spans if span.name == span_name]
        assert len(children) == 2
        for span in children:
            run = span.attributes["aidev.run.id"]
            assert span.attributes["aidev.session.code"] == run
            assert span.attributes["aidev.agent.code"] == "demo"
            assert span.attributes["aidev.sandbox.id"] == 5
            assert span.attributes["aidev.engine_version"] == "0.0.3"
            assert "access_token" not in span.attributes
            assert span.parent.span_id == parents[run].span_id
            if span_name == "agent.execution":
                assert span.kind == trace.SpanKind.SERVER
                assert span.attributes["agent.status"] == "completed"
    invoke_spans = [span for span in spans if span.name.startswith("invoke_agent")]
    assert len(invoke_spans) == 2
    for invoke_span in invoke_spans:
        run = invoke_span.attributes["aidev.run.id"]
        exec_span = next(s for s in spans if s.name == "agent.execution" and s.attributes["aidev.run.id"] == run)
        assert invoke_span.parent.span_id == exec_span.context.span_id
        carrier = seen["first" if run == "a" else "second"].split("-")
        assert int(carrier[1], 16) == parents[run].trace_id
        assert int(carrier[2], 16) == invoke_span.context.span_id


@pytest.mark.parametrize("text", ["hello", "hermes-tool-failure", "hermes-tool-interrupted"])
async def test_hermes_tool_span_reuses_turn_context_and_excludes_payload(adapter, monkeypatch, text):
    adapter.settings.engine = "hermes"
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(trace, "get_tracer", lambda name: tracer)
    with tracer.start_as_current_span("session.turn.relay") as parent:
        events = await collect(adapter, text=text)
    assert events[-1]["event"]["type"] == "RUN_FINISHED"
    spans = exporter.get_finished_spans()
    (exec_span,) = [span for span in spans if span.name == "agent.execution"]
    (invoke_span,) = [span for span in spans if span.name == f"invoke_agent {adapter.settings.agent_code}"]
    (tool_span,) = [span for span in spans if span.name == "tool.execution"]
    assert exec_span.kind == trace.SpanKind.SERVER
    assert invoke_span.parent.span_id == exec_span.context.span_id
    assert tool_span.context.trace_id == invoke_span.context.trace_id == parent.get_span_context().trace_id
    assert tool_span.parent.span_id == invoke_span.context.span_id
    assert tool_span.attributes["agent.conversation_root_span_id"] == format(invoke_span.context.span_id, "016x")
    assert tool_span.kind == trace.SpanKind.INTERNAL
    assert tool_span.attributes["aidev.engine_code"] == "hermes"
    assert tool_span.attributes["gen_ai.operation.name"] == "execute_tool"
    assert tool_span.attributes["gen_ai.tool.type"] == "function"
    assert tool_span.attributes["aidev.tool.kind"] == "execute"
    assert "gen_ai.tool.call.arguments" not in tool_span.attributes
    assert "gen_ai.tool.call.result" not in tool_span.attributes
    assert not tool_span.events
    assert tool_span.status.status_code == (trace.StatusCode.OK if text == "hello" else trace.StatusCode.ERROR)


@pytest.mark.parametrize("text", ["hello", "hermes-tool-failure", "hermes-tool-interrupted"])
async def test_openclaw_tool_span_reuses_turn_context_and_excludes_payload(adapter, monkeypatch, text):
    adapter.settings.engine = "openclaw"
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(trace, "get_tracer", lambda name: tracer)
    with tracer.start_as_current_span("session.turn.relay") as parent:
        events = await collect(adapter, text=text)
    assert events[-1]["event"]["type"] == "RUN_FINISHED"
    spans = exporter.get_finished_spans()
    (exec_span,) = [span for span in spans if span.name == "agent.execution"]
    (invoke_span,) = [span for span in spans if span.name == f"invoke_agent {adapter.settings.agent_code}"]
    (tool_span,) = [span for span in spans if span.name == "tool.execution"]
    assert invoke_span.parent.span_id == exec_span.context.span_id
    assert tool_span.context.trace_id == invoke_span.context.trace_id == parent.get_span_context().trace_id
    assert tool_span.parent.span_id == invoke_span.context.span_id
    assert tool_span.attributes["agent.conversation_root_span_id"] == format(invoke_span.context.span_id, "016x")
    assert tool_span.kind == trace.SpanKind.INTERNAL
    assert tool_span.attributes["aidev.engine_code"] == "openclaw"
    assert tool_span.attributes["gen_ai.operation.name"] == "execute_tool"
    assert tool_span.attributes["gen_ai.tool.type"] == "function"
    assert tool_span.attributes["aidev.tool.kind"] == "execute"
    assert "gen_ai.tool.call.arguments" not in tool_span.attributes
    assert "gen_ai.tool.call.result" not in tool_span.attributes
    assert not tool_span.events
    assert tool_span.status.status_code == (trace.StatusCode.OK if text == "hello" else trace.StatusCode.ERROR)


def test_openclaw_tool_span_starts_on_pending_and_uses_openclaw_service(monkeypatch):
    relay = RelaySpanProcessor()
    provider = TracerProvider()
    provider.add_span_processor(relay)
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(trace, "get_tracer", lambda name: tracer)

    with tracer.start_as_current_span("agent.execution", attributes={"aidev.engine_code": "openclaw"}):
        tools = ToolExecutionSpans(otel_context.get_current(), engine="openclaw")
        tools.observe(
            ToolCallStart(sessionUpdate="tool_call", toolCallId="c1", title="pwd", status="pending", kind="execute")
        )
        tools.observe(ToolCallProgress(sessionUpdate="tool_call_update", toolCallId="c1", status="completed"))
        tools.close()

    records = relay.drain(10)
    (tool_record,) = [item for item in records if item["name"] == "tool.execution"]
    assert tool_record["attributes"]["aidev.engine_code"] == "openclaw"
    assert tool_record["attributes"]["gen_ai.operation.name"] == "execute_tool"
    assert tool_record["attributes"]["gen_ai.tool.type"] == "function"
    assert tool_record["attributes"]["aidev.tool.kind"] == "execute"
    assert tool_record["attributes"]["gen_ai.tool.call.id"] == "c1"
    assert _engine_span(tool_record).resource.attributes["service.name"] == "openclaw-gateway"


async def test_hermes_provider_attempts_from_local_hook_do_not_emit_legacy_spans(adapter, monkeypatch):
    adapter.settings.engine = "hermes"
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(trace, "get_tracer", lambda name: tracer)
    with tracer.start_as_current_span("session.turn.relay") as parent:
        events = await collect(adapter, text="hermes-model")
    assert events[-1]["event"]["type"] == "RUN_FINISHED"
    spans = exporter.get_finished_spans()
    (exec_span,) = [span for span in spans if span.name == "agent.execution"]
    (invoke_span,) = [span for span in spans if span.name == f"invoke_agent {adapter.settings.agent_code}"]
    assert exec_span.context.trace_id == parent.get_span_context().trace_id
    assert invoke_span.parent.span_id == exec_span.context.span_id
    assert [span for span in spans if span.name == "hermes.model.call"] == []


@pytest.mark.parametrize("fresh_first", [False, True])
async def test_dead_acp_never_resets_a_previous_thread(adapter, fresh_first):
    adapter.settings.ephemeral_state = True
    adapter._persist_sessions = False
    first = await collect(adapter)
    assert first[-1]["event"]["type"] == "RUN_FINISHED"
    adapter._process.kill()
    await adapter._process.wait()
    if fresh_first:
        assert (await collect(adapter, run_id="fresh", thread_id="new"))[-1]["event"]["type"] == "RUN_FINISHED"
    replay = await collect(adapter, run_id="continuation")
    assert replay[-1]["event"]["code"] == "SESSION_NOT_RECOVERABLE"
    assert "t1" not in adapter._sessions
    assert await collect(adapter) == first


async def test_published_agent_loads_existing_acp_session_after_adapter_restart(adapter, monkeypatch, tmp_path):
    settings, snapshot = adapter.settings, adapter.snapshot
    await adapter.close()
    settings.config_source = "agent_info"
    settings.ephemeral_state = False
    settings.mounted_storage = True
    monkeypatch.setattr(adapter_service, "PROJECT_WORKSPACE", tmp_path)
    monkeypatch.setattr(models, "USER_VOLUME", tmp_path / "user")
    monkeypatch.setattr(adapter_service, "SESSION_VOLUME", tmp_path / "sessions")
    assert not settings.source_revision
    bound_ids: list[str] = []
    async with Adapter(settings, snapshot) as initial:
        initial.set_session_bound_callback(lambda _sc, _rid, rsid: bound_ids.append(rsid))
        assert (await collect(initial))[-1]["event"]["type"] == "RUN_FINISHED"
        original = initial.journal.remote_session("t1")
        assert original
        assert bound_ids == [original]
        assert not (tmp_path / "user" / ".aidev-adapter").exists()

    settings.root = tmp_path / "second-container"
    async with Adapter(settings, snapshot) as restarted:
        connection = SimpleNamespace(
            load_session=AsyncMock(side_effect=[ConnectionError(), None]), new_session=AsyncMock()
        )
        monkeypatch.setattr(restarted, "_ensure_connected", AsyncMock(return_value=connection))
        monkeypatch.setattr(restarted, "_prompt", AsyncMock(return_value=SimpleNamespace(stop_reason="end_turn")))
        attempt = await collect(restarted, run_id="before-dispatch", require_existing=True, remote_session_id=original)
        assert attempt[-1]["event"]["code"] == "ACP_NOT_DISPATCHED"
        assert restarted.journal.remote_session("t1") == original
        events = await collect(restarted, run_id="after-restart", require_existing=True, remote_session_id=original)
        assert events[-1]["event"]["type"] == "RUN_FINISHED"
        connection.new_session.assert_not_awaited()
        assert connection.load_session.await_count == 2
        assert connection.load_session.call_args.kwargs["session_id"] == original
        assert connection.load_session.call_args.kwargs["_meta"]["requireExisting"] is True


@pytest.mark.parametrize(("reason", "code"), [("cancelled", "CANCELLED"), ("end_turn", "EXECUTION_UNKNOWN")])
async def test_hermes_stop_racing_prompt_result(adapter, controlled_connection, reason, code):
    adapter.settings.engine = EngineType.HERMES
    stops = []

    async def prompt(**kwargs):
        stops.append(asyncio.create_task(adapter.cancel("r1")))
        return SimpleNamespace(stop_reason=reason)

    controlled_connection.prompt = AsyncMock(side_effect=prompt)
    events = await collect(adapter)
    await asyncio.gather(*stops)
    assert events[-1]["event"]["code"] == code
    assert not controlled_connection.cancel_entered.is_set()


@pytest.mark.parametrize("engine", [EngineType.HERMES, EngineType.OPENCODE, EngineType.OPENCLAW])
async def test_acp_late_stop_keeps_session_and_serializes_turns(adapter, engine, controlled_connection):
    adapter.settings.engine = engine
    connection = controlled_connection
    connection.finish_cancel.set()

    async def prompt(session_id, prompt):
        if prompt[0].text == "first":
            connection.first_started.set()
            await connection.finish_first.wait()
            return SimpleNamespace(stop_reason="cancelled")
        assert not adapter._active[session_id].turn_telemetry.user_stop_requested
        return SimpleNamespace(stop_reason="end_turn")

    connection.prompt = AsyncMock(side_effect=prompt)
    await adapter.submit("r1", "t1", "first")
    await asyncio.wait_for(connection.first_started.wait(), 1)
    stop = asyncio.create_task(adapter.cancel("r1"))
    await asyncio.wait_for(connection.cancel_entered.wait(), 1)
    assert adapter._active["controlled-session"].turn_telemetry.user_stop_requested
    await adapter.submit("r2", "t1", "next")
    await asyncio.sleep(0.6)
    assert not stop.done()
    connection.prompt.assert_awaited_once()
    before = adapter.journal.replay("r1")
    await adapter.session_update(
        "controlled-session",
        AgentMessageChunk(sessionUpdate="agent_message_chunk", content=TextContentBlock(type="text", text="stale")),
    )
    assert adapter.journal.replay("r1") == before
    connection.finish_first.set()
    await asyncio.wait_for(stop, 1)
    assert adapter.journal.replay("r1")[-1]["event"]["code"] == "CANCELLED"
    second = [item async for item in adapter.events("r2")]
    assert second[-1]["event"]["type"] == "RUN_FINISHED"
    assert (await collect(adapter, run_id="r3"))[-1]["event"]["type"] == "RUN_FINISHED"
    assert [call.kwargs["session_id"] for call in connection.prompt.await_args_list] == ["controlled-session"] * 3


@pytest.mark.parametrize("replace_connection", [False, True])
@pytest.mark.parametrize("engine", [EngineType.HERMES, EngineType.OPENCODE, EngineType.OPENCLAW])
async def test_acp_disconnected_stop_waiter_does_not_cancel_prompt(
    adapter, engine, controlled_connection, monkeypatch, replace_connection
):
    adapter.settings.engine = engine
    connection = controlled_connection
    connection.finish_cancel.set()
    driver = Mock()
    driver.edit_permission.return_value = "allow"
    monkeypatch.setattr(adapter_service, "get_engine_driver", lambda engine: driver)

    async def prompt(**kwargs):
        connection.first_started.set()
        await connection.finish_first.wait()
        return SimpleNamespace(stop_reason="cancelled")

    connection.prompt = AsyncMock(side_effect=prompt)
    await adapter.submit("r1", "t1", "first")
    await asyncio.wait_for(connection.first_started.wait(), 1)
    assert (await adapter.request_permission("controlled-session", {}, [])).outcome.outcome == "selected"
    waiter = asyncio.create_task(adapter.cancel("r1"))
    await asyncio.wait_for(connection.cancel_entered.wait(), 1)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert (await adapter.request_permission("controlled-session", {}, [])).outcome.outcome == "cancelled"
    driver.edit_permission.assert_called_once()
    assert not adapter.journal.terminal("r1")
    if replace_connection:
        adapter._connection = Mock()
    connection.finish_first.set()
    events = [item async for item in adapter.events("r1")]
    assert events[-1]["event"]["code"] == ("EXECUTION_UNKNOWN" if replace_connection else "CANCELLED")
    if not replace_connection:
        connection.prompt = AsyncMock(return_value=SimpleNamespace(stop_reason="end_turn"))
        assert (await collect(adapter, run_id="r2"))[-1]["event"]["type"] == "RUN_FINISHED"


async def test_hermes_prompt_timeout_does_not_use_user_stop_grace(adapter, controlled_connection):
    adapter.settings.engine = EngineType.HERMES
    adapter.settings.prompt_timeout = 0.2
    controlled_connection.finish_cancel.set()
    events = await asyncio.wait_for(collect(adapter, text="first"), 2)
    assert controlled_connection.cancel_entered.is_set()
    assert events[-1]["event"]["code"] == "EXECUTION_UNKNOWN"


@pytest.mark.parametrize("engine", [EngineType.HERMES, EngineType.OPENCODE, EngineType.OPENCLAW])
async def test_acp_stop_without_terminal_stays_unknown(adapter, engine, controlled_connection, monkeypatch):
    adapter.settings.engine = engine
    monkeypatch.setattr(adapter_service, "_USER_CANCEL_GRACE", 0.01)
    controlled_connection.finish_cancel.set()
    await adapter.submit("r1", "t1", "first")
    await asyncio.wait_for(controlled_connection.first_started.wait(), 1)
    await asyncio.wait_for(adapter.cancel("r1"), 1)
    assert adapter.journal.replay("r1")[-1]["event"]["code"] == "EXECUTION_UNKNOWN"
    assert (await collect(adapter, run_id="r2"))[-1]["event"]["code"] == "SESSION_NOT_RECOVERABLE"
    assert not controlled_connection.second_started.is_set()


async def test_cancel_confirmed_by_engine_preserves_next_turn(adapter, controlled_connection):
    connection = controlled_connection

    async def prompt(**kwargs):
        connection.first_started.set()
        await connection.cancel_entered.wait()
        return SimpleNamespace(stop_reason="cancelled")

    connection.prompt = AsyncMock(side_effect=prompt)
    connection.cancel = AsyncMock(wraps=connection.cancel)
    connection.finish_cancel.set()
    await adapter.submit("r1", "t1", "first")
    await asyncio.wait_for(connection.first_started.wait(), 1)
    await asyncio.gather(adapter.cancel("r1"), adapter.cancel("r1"))
    connection.cancel.assert_awaited_once_with(session_id="controlled-session")
    terminal = adapter.journal.replay("r1")
    assert terminal[-1]["event"]["code"] == "CANCELLED"
    await adapter.session_update(
        "controlled-session",
        ToolCallStart(sessionUpdate="tool_call", toolCallId="late", title="pwd", status="pending", kind="execute"),
    )
    # 断线重投已取消的同一轮，只能回放终态，不能再次向引擎发起 prompt。
    assert await collect(adapter, run_id="r1", text="first") == terminal
    connection.prompt.assert_awaited_once()
    connection.prompt = AsyncMock(return_value=SimpleNamespace(stop_reason="end_turn"))
    events = await collect(adapter, run_id="r2")
    assert events[-1]["event"]["type"] == "RUN_FINISHED"
    connection.prompt.assert_awaited_once()


@pytest.mark.parametrize(("receipt", "reason"), [(False, "cancelled"), (True, "end_turn")])
async def test_unconfirmed_cancel_blocks_followup_prompt(adapter, controlled_connection, receipt, reason):
    connection = controlled_connection

    async def prompt(**kwargs):
        connection.first_started.set()
        await connection.cancel_entered.wait()
        return SimpleNamespace(stop_reason=reason)

    async def cancel(**kwargs):
        connection.cancel_entered.set()
        return receipt

    connection.prompt = AsyncMock(side_effect=prompt)
    connection.cancel = AsyncMock(side_effect=cancel)
    await adapter.submit("r1", "t1", "first")
    await asyncio.wait_for(connection.first_started.wait(), 1)
    await adapter.cancel("r1")
    assert adapter.journal.replay("r1")[-1]["event"]["code"] == "EXECUTION_UNKNOWN"
    events = await collect(adapter, run_id="r2")
    assert events[-1]["event"]["code"] == "SESSION_NOT_RECOVERABLE"
    connection.cancel.assert_awaited_once()
    connection.prompt.assert_awaited_once()


@pytest.fixture
def phase_trace(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    relay = RelaySpanProcessor()
    provider.add_span_processor(relay)
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(trace, "get_tracer", lambda name: tracer)
    return tracer, exporter, relay


@pytest.mark.parametrize("engine", ["hermes", "openclaw", "opencode"])
async def test_acp_replenished_session_is_independent_of_previous_turn(adapter, engine, phase_trace):
    tracer, exporter, relay = phase_trace
    adapter.settings.engine = engine
    if engine == "opencode":
        (adapter.snapshot.path / "opencode.json").write_text("{}", encoding="utf-8")
    with tracer.start_as_current_span("startup") as startup:
        await adapter.ready(prewarm_sessions=True)
        assert await adapter._standby_session
    for index in range(2):
        with tracer.start_as_current_span("relay"):
            events = await collect(adapter, run_id=f"r{index}", thread_id=f"t{index}")
            assert events[-1]["event"]["type"] == "RUN_FINISHED"
            assert await adapter._standby_session

    spans = exporter.get_finished_spans()
    initial, replacement, pending = [s for s in spans if s.name == f"{engine}.acp.new_session"]
    turns = [s for s in spans if s.name.startswith("invoke_agent ")]
    waits = [s for s in spans if s.name == f"{engine}.acp.prewarm.wait"]
    assert initial.parent == startup.get_span_context()
    assert replacement.parent is pending.parent is None
    assert len(turns) == len(waits) == 2
    for turn, wait, source in zip(turns, waits, (initial, replacement), strict=True):
        assert wait.parent == turn.context
        assert wait.links[0].context == source.context
        assert source.attributes[f"aidev.{engine}.prewarm.enabled"] is True
    records = relay.drain(100)
    assert any(
        r["span_id"] == trace.format_span_id(replacement.context.span_id) and not r["parent_span_id"] for r in records
    )
    assert all(f"aidev.{engine}.prewarm" not in r["attributes"] for r in records)


async def test_hermes_first_request_and_reuse(adapter, phase_trace):
    tracer, exporter, relay = phase_trace
    adapter.settings.engine = "hermes"
    with tracer.start_as_current_span("relay"):
        assert (await collect(adapter, text="hermes-model"))[-1]["event"]["type"] == "RUN_FINISHED"
        assert (await collect(adapter, run_id="reuse"))[-1]["event"]["type"] == "RUN_FINISHED"
    spans = exporter.get_finished_spans()
    (created,) = [s for s in spans if s.name == "hermes.acp.new_session"]
    first, second = [s for s in spans if s.name == "hermes.acp.prompt.prepare"]
    (request,) = [s for s in spans if s.name == "hermes.acp.prompt_to_first_api_request"]
    invoke, reuse = [s for s in spans if s.name.startswith("invoke_agent ")]
    assert created.attributes["aidev.hermes.prewarm.enabled"] is False
    assert created.parent == first.parent == request.parent == invoke.context
    assert second.parent == reuse.context
    assert (
        created.end_time
        <= first.start_time
        <= first.end_time
        <= request.start_time
        <= request.end_time
        < invoke.end_time
    )
    records = [r for r in relay.drain(100) if r["name"].startswith("hermes.acp.")]
    assert {r["span_id"] for r in records} >= {
        trace.format_span_id(s.context.span_id) for s in (created, first, second, request)
    }
    assert "test-only" not in str(records)
    assert all(not s.events for s in (created, first, second, request))


@pytest.mark.parametrize("mode", ["ready", "inflight", "failed", "cancelled"])
@pytest.mark.parametrize("engine", ["hermes", "openclaw", "opencode"])
async def test_acp_prewarm_producer_and_consumer(adapter, engine, phase_trace, mode):
    tracer, exporter, relay = phase_trace
    adapter.settings.engine = engine
    started = asyncio.Event()
    release = asyncio.Event()

    async def create(**kwargs):
        started.set()
        await release.wait()
        if mode == "failed":
            raise ValueError("private-payload")
        return SimpleNamespace(session_id="private-session")

    conn = SimpleNamespace(new_session=AsyncMock(side_effect=create))
    adapter._connection = conn
    adapter._prewarm_sessions = True
    with tracer.start_as_current_span("startup") as startup:
        adapter._start_standby(conn)
        await started.wait()
        if mode == "ready":
            release.set()
            await adapter._standby_session
    with tracer.start_as_current_span("turn") as turn:
        task = asyncio.create_task(adapter._new_session_id(conn))
        await asyncio.sleep(0)
        if mode == "cancelled":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            release.set()
            if mode == "failed":
                with pytest.raises(ValueError):
                    await task
            else:
                assert await task == "private-session"
    adapter._connection = None
    spans = exporter.get_finished_spans()
    created = [s for s in spans if s.name == f"{engine}.acp.new_session"]
    (wait,) = [s for s in spans if s.name == f"{engine}.acp.prewarm.wait"]
    assert len(created) == (2 if mode == "failed" else 1)
    assert created[0].parent == startup.get_span_context()
    assert wait.parent == turn.get_span_context()
    assert wait.links[0].context == created[0].context
    assert (created[0].end_time <= wait.start_time) == (mode == "ready")
    if mode == "failed":
        assert created[1].parent == wait.parent and created[1].start_time >= wait.end_time
    for span in [*created, wait]:
        assert (span.status.status_code == trace.StatusCode.ERROR) == (mode in {"failed", "cancelled"})
        assert not span.events and "private" not in span.to_json()
    records = relay.drain(100)
    (record,) = [r for r in records if r["name"] == wait.name]
    assert record["attributes"][f"aidev.{engine}.prewarm.span_id"] == trace.format_span_id(created[0].context.span_id)
    assert record["attributes"][f"aidev.{engine}.prewarm.trace_id"] == trace.format_trace_id(
        created[0].context.trace_id
    )


async def test_other_engine_emits_no_hermes_phases(adapter, phase_trace):
    _, exporter, _ = phase_trace
    assert (await collect(adapter))[-1]["event"]["type"] == "RUN_FINISHED"
    assert not any(s.name.startswith("hermes.") for s in exporter.get_finished_spans())


async def test_hermes_interleaved_native_hooks_use_dispatch_parent_and_first_timestamp(phase_trace):
    tracer, exporter, _ = phase_trace
    runtime = HermesACP()
    ready = asyncio.Barrier(3)
    finished = asyncio.Event()

    async def run(session):
        with tracer.start_as_current_span(session) as parent, runtime.turn(session):
            runtime.prompt_dispatched(session)
            await ready.wait()
            await finished.wait()
            return parent.get_span_context()

    tasks = [asyncio.create_task(run(session)) for session in ("a", "b")]
    await ready.wait()
    runtime._associate_affinity("a", None, 1)
    runtime._associate_affinity("b", None, time.time_ns() + 10**12)
    runtime._associate_affinity("unknown", None, time.time_ns())
    ends = {}
    for session in ("b", "a"):
        ends[session] = time.time_ns()
        runtime._associate_affinity(session, None, ends[session])
        runtime._associate_affinity(session, None, time.time_ns())
    finished.set()
    parents = await asyncio.gather(*tasks)
    runtime._associate_affinity("a", None, time.time_ns())
    spans = [s for s in exporter.get_finished_spans() if s.name == "hermes.acp.prompt_to_first_api_request"]
    assert len(spans) == 2
    for session, parent in zip(("a", "b"), parents, strict=True):
        (span,) = [s for s in spans if s.parent == parent]
        assert span.start_time <= span.end_time == ends[session]
        assert not span.events and not span.attributes


async def test_direct_gateway_dispatch_to_model_proxy(adapter, phase_trace):
    tracer, exporter, relay = phase_trace
    sent = []
    upstream = []

    def generate(request):
        upstream.append(time.time_ns())
        return httpx.Response(200, json={"choices": []})

    async def gateway(ws):
        await ws.send(json.dumps({"type": "event", "event": "connect.challenge", "payload": {"nonce": "n"}}))
        async for raw in ws:
            req = json.loads(raw)
            await ws.send(json.dumps({"type": "res", "id": req["id"], "ok": True, "payload": {}}))
            if req["method"] != "chat.send":
                continue
            sent.append(time.time_ns())
            if len(sent) == 1:
                response = await caller.post(
                    f"{url}/chat/completions", headers={"traceparent": req["traceparent"]}, json={"model": "demo"}
                )
                assert response.status_code == 200
            params = req["params"]
            await ws.send(
                json.dumps(
                    {
                        "type": "event",
                        "event": "chat",
                        "payload": {
                            "sessionKey": params["sessionKey"],
                            "runId": params["idempotencyKey"],
                            "state": "final",
                        },
                    }
                )
            )

    async with (
        serve_model_proxy("https://llm.example/v1/chat/completions", session_header=None) as (proxy, url),
        httpx.AsyncClient() as caller,
        ws_serve(gateway, "127.0.0.1", 0) as server,
    ):
        adapter.settings.native_config = {"gateway": {"port": server.sockets[0].getsockname()[1]}}
        adapter.settings.command = None
        adapter.settings.engine_env["OPENCLAW_GATEWAY_TOKEN"] = "local"
        await proxy.client.aclose()
        proxy.client = httpx.AsyncClient(transport=httpx.MockTransport(generate))
        proxy.route = ModelRoute(settings=adapter.settings, model="demo", model_parent=adapter.runtime.model_parent)
        with tracer.start_as_current_span("relay"):
            await adapter.ready(prewarm_sessions=True)
            for run in ("first", "reuse"):
                assert (await collect(adapter, run_id=run))[-1]["event"]["type"] == "RUN_FINISHED"
        await adapter.close()
    spans = exporter.get_finished_spans()
    (first,) = [s for s in spans if s.name == "openclaw.acp.prompt_to_first_model_request"]
    prepared, reused = [s for s in spans if s.name == "openclaw.acp.prompt.prepare"]
    assert first.parent == prepared.parent != reused.parent
    assert prepared.end_time <= first.start_time <= sent[0] <= first.end_time <= upstream[0] < sent[1]
    records = relay.drain(100)
    assert {first.name, "openclaw.acp.connect", "openclaw.acp.prewarm.wait"} <= {r["name"] for r in records}


@pytest.mark.parametrize("engine", [EngineType.HERMES, EngineType.OPENCODE, EngineType.OPENCLAW])
async def test_acp_close_interrupts_pending_cancel_rpc(adapter, engine, controlled_connection):
    journal_path, identity = adapter.settings.journal_path, adapter.settings.identity
    adapter.settings.engine = engine
    await adapter.submit("r1", "t1", "first")
    await asyncio.wait_for(controlled_connection.first_started.wait(), 1)
    stop = asyncio.create_task(adapter.cancel("r1"))
    await asyncio.wait_for(controlled_connection.cancel_entered.wait(), 1)
    await asyncio.wait_for(adapter.close(), 1)
    await stop
    with Journal(journal_path, identity) as journal:
        assert journal.replay("r1")[-1]["event"]["code"] == "EXECUTION_UNKNOWN"
