# -*- coding: utf-8 -*-
"""AG-UI 轮次生命周期事件（RUN_STARTED / RUN_ERROR / RUN_FINISHED）统一 traceId 注入单测。"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from ag_ui.core import (
    EventType,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    TextMessageStartEvent,
)
from ag_ui.encoder import EventEncoder

from aidev_agent.core.ag_ui.aidev_agent import AidevAGUIAgent
from aidev_agent.services.agent.flow import FlowAgentCompletionAgent
from aidev_agent.services.messages_handler.streaming_helper import GeneratorStreamingHelper
from aidev_agent.utils.event import emit_run_finished_event, resolve_run_trace_id, stamp_run_trace_id


def _decode(chunk: str) -> dict:
    return json.loads(chunk.removeprefix("data: ").strip())


def test_stamp_run_trace_id_covers_three_lifecycle_events_and_ignores_others():
    trace_id = "a" * 32
    started = RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t1", run_id="r1")
    error = RunErrorEvent(type=EventType.RUN_ERROR, message="boom")
    finished = RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id="t1", run_id="r1")
    text = TextMessageStartEvent(type=EventType.TEXT_MESSAGE_START, message_id="m1", role="assistant")

    for event in (started, error, finished):
        assert stamp_run_trace_id(event, trace_id=trace_id) == trace_id
        assert _decode(EventEncoder().encode(event))["traceId"] == trace_id

    assert stamp_run_trace_id(text, trace_id=trace_id) == ""
    assert "traceId" not in _decode(EventEncoder().encode(text))


def test_stamp_run_trace_id_skips_resume_replay_and_preserves_existing():
    replay_finished = RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id="t1", run_id="r1", resume_replay=True)
    assert stamp_run_trace_id(replay_finished, trace_id="a" * 32) == ""
    assert "traceId" not in _decode(EventEncoder().encode(replay_finished))

    existing_started = RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t1", run_id="r1", traceId="b" * 32)
    assert stamp_run_trace_id(existing_started, trace_id="c" * 32) == "b" * 32
    assert _decode(EventEncoder().encode(existing_started))["traceId"] == "b" * 32


def test_resolve_run_trace_id_priority_and_consumer_span_isolation(monkeypatch):
    monkeypatch.setattr("aidev_agent.utils.event.get_current_trace_id", lambda: "d" * 32)
    handler = SimpleNamespace(trace_id="b" * 32)
    carrier = {"traceparent": f"00-{'c' * 32}-{'1' * 16}-01"}

    assert resolve_run_trace_id(trace_id="a" * 32, event_handler=handler, trace_context=carrier) == "a" * 32
    assert resolve_run_trace_id(event_handler=handler, trace_context=carrier) == "b" * 32
    assert resolve_run_trace_id(trace_context=carrier) == "c" * 32
    assert resolve_run_trace_id() == "d" * 32
    assert resolve_run_trace_id(allow_current_span=False) == ""


def test_emit_run_finished_event_isolates_consumer_span_but_accepts_producer_sources(monkeypatch):
    monkeypatch.setattr("aidev_agent.utils.event.get_current_trace_id", lambda: "9" * 32)

    consumer_payload = _decode(emit_run_finished_event(thread_id="t1", run_id="stopped"))
    assert "traceId" not in consumer_payload

    handler_payload = _decode(
        emit_run_finished_event(
            thread_id="t1",
            run_id="r1",
            event_handler=SimpleNamespace(trace_id="a" * 32, __call__=lambda _e: None),
        )
    )
    assert handler_payload["traceId"] == "a" * 32

    carrier_payload = _decode(
        emit_run_finished_event(
            thread_id="t1",
            run_id="r1",
            trace_context={"traceparent": f"00-{'b' * 32}-{'1' * 16}-01"},
        )
    )
    assert carrier_payload["traceId"] == "b" * 32


@pytest.mark.parametrize(
    "event_factory",
    [
        lambda: RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t1", run_id="r1"),
        lambda: RunErrorEvent(type=EventType.RUN_ERROR, message="失败"),
        lambda: RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id="t1", run_id="r1"),
    ],
)
def test_aidev_agui_agent_dispatch_stamps_trace_id_before_encoding(event_factory):
    handler = MagicMock()
    handler.trace_id = "e" * 32
    agent = AidevAGUIAgent(name="demo", graph=MagicMock(), event_handler=handler)

    dispatched = agent._dispatch_event(event_factory())
    payload = _decode(EventEncoder().encode(dispatched))

    assert payload["traceId"] == "e" * 32
    handler.assert_called_once()


def test_flow_agent_dispatch_stamps_trace_id_before_encoding():
    seen_before_dispatch: list[str | None] = []
    writer = MagicMock(side_effect=lambda event: seen_before_dispatch.append(getattr(event, "traceId", None)))
    writer.trace_id = "f" * 32
    flow_agent = FlowAgentCompletionAgent.model_construct(thread_id="t1", event_handler=writer)

    started = RunStartedEvent(type=EventType.RUN_STARTED, thread_id="t1", run_id="r1")
    flow_agent._dispatch_event(started)

    assert _decode(EventEncoder().encode(started))["traceId"] == "f" * 32
    writer.assert_called_once_with(started)

    finished_chunks = list(flow_agent._emit_finish("r1"))
    assert len(finished_chunks) == 1
    assert _decode(finished_chunks[0])["traceId"] == "f" * 32
    assert seen_before_dispatch == ["f" * 32, "f" * 32]


def test_streaming_helper_cancel_events_stamp_trace_id_before_encoding():
    helper = GeneratorStreamingHelper(MagicMock(), thread_id="t1")
    handler = SimpleNamespace(trace_id="1" * 32)

    pairs = helper._build_terminal_cancel_events(event_handler=handler)
    payloads = [_decode(encoded) for _event, encoded in pairs]

    assert [p["type"] for p in payloads] == ["RUN_ERROR", "RUN_FINISHED"]
    assert all(p["traceId"] == "1" * 32 for p in payloads)


def test_streaming_helper_consumer_error_events_support_trace_context_and_isolate_attach(monkeypatch):
    monkeypatch.setattr("aidev_agent.utils.event.get_current_trace_id", lambda: "8" * 32)
    helper = GeneratorStreamingHelper(MagicMock(), thread_id="t1")

    start_payloads = [
        _decode(chunk)
        for chunk in helper.emit_consumer_error_events(
            "TimeoutError",
            trace_context={"traceparent": f"00-{'2' * 32}-{'1' * 16}-01"},
        )
    ]
    assert [p["type"] for p in start_payloads] == ["RUN_ERROR", "RUN_FINISHED"]
    assert all(p["traceId"] == "2" * 32 for p in start_payloads)

    attach_payloads = [
        _decode(chunk)
        for chunk in helper.emit_consumer_error_events(
            "TimeoutError",
            trace_context=None,
        )
    ]
    assert [p["type"] for p in attach_payloads] == ["RUN_ERROR", "RUN_FINISHED"]
    assert all("traceId" not in p for p in attach_payloads)
