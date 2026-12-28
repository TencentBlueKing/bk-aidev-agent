from unittest.mock import Mock

import pytest
from rstream.client import BrokerResolutionMaxRetryError

from aidev_agent.services.messages_handler import EOD_CHUNK, GeneratorStreamingHelper, InMemoryQueueMessageHandler
from aidev_agent.services.messages_handler.producer import ProducerOnlyRunner
from aidev_agent.utils import tracing

TracerProvider = pytest.importorskip("opentelemetry.sdk.trace").TracerProvider
SimpleSpanProcessor = pytest.importorskip("opentelemetry.sdk.trace.export").SimpleSpanProcessor
InMemorySpanExporter = pytest.importorskip(
    "opentelemetry.sdk.trace.export.in_memory_span_exporter"
).InMemorySpanExporter
StatusCode = pytest.importorskip("opentelemetry.trace").StatusCode


@pytest.mark.parametrize(("publish_to_queue", "failure"), [(False, None), (True, None), (True, "write"), (True, "eod")])
def test_producer_write_spans(monkeypatch, publish_to_queue, failure):
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(tracing, "_agent_tracer", tracer)
    handler = InMemoryQueueMessageHandler()
    helper = GeneratorStreamingHelper(handler, thread_id="producer-write")
    if not publish_to_queue:
        helper._producer_runner = ProducerOnlyRunner(publish_to_queue=False)
    monkeypatch.setattr(helper, "_schedule_session_cleanup", Mock())
    put = handler.put

    def write(thread_id, chunk):
        if (failure == "write" and chunk == "hello") or (failure == "eod" and chunk == EOD_CHUNK):
            raise BrokerResolutionMaxRetryError("broker unavailable")
        put(thread_id, chunk)

    monkeypatch.setattr(handler, "put", write)
    with tracer.start_as_current_span("request") as request:
        helper._run_producer(generator=iter(["hello"]))
    start, end, _ = exporter.get_finished_spans()
    assert [start.name, end.name] == ["bkplugin.chat.producer.write.start", "bkplugin.chat.producer.write.end"]
    assert start.attributes["publish_to_queue"] is publish_to_queue
    assert end.attributes["publish_to_queue"] is publish_to_queue
    assert start.parent == end.parent == request.get_span_context()
    assert end.status.status_code == (StatusCode.ERROR if failure else StatusCode.UNSET)
    if failure == "write":
        assert start.status.status_code == StatusCode.ERROR
        assert start.events[0].name == "exception"
        assert end.attributes["producer_error_type"] == "BrokerResolutionMaxRetryError"
        assert end.events[0].name == "exception"
    if failure == "eod":
        assert end.events[0].name == "exception"


def _make_producer_harness(monkeypatch, thread_id="producer-test"):
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)
    monkeypatch.setattr(tracing, "_agent_tracer", tracer)
    handler = InMemoryQueueMessageHandler()
    helper = GeneratorStreamingHelper(handler, thread_id=thread_id)
    monkeypatch.setattr(helper, "_schedule_session_cleanup", Mock())
    return tracer, exporter, handler, helper


def test_producer_start_span_waits_for_run_started_flush_and_closes_on_snapshot_only(monkeypatch):
    """start_span 须跨过带空格 JSON 的 MESSAGES_SNAPSHOT 等待 RUN_STARTED 刷盘，仅含快照流也应正常关闭。"""
    tracer, exporter, handler, helper = _make_producer_harness(monkeypatch, "producer-start-order")
    spans_at_flush = []
    original_flush = handler.flush

    def spy_flush(thread_id):
        spans_at_flush.append([s.name for s in exporter.get_finished_spans()])
        return original_flush(thread_id)

    monkeypatch.setattr(handler, "flush", spy_flush)
    chunks = [
        'data: {"type": "MESSAGES_SNAPSHOT", "messages": []}\n\n',
        'data: {"type":"RUN_STARTED","runId":"r1"}\n\n',
        'data: {"type":"RUN_FINISHED","runId":"r1"}\n\n',
    ]
    with tracer.start_as_current_span("request"):
        helper._run_producer(generator=iter(chunks))

    assert spans_at_flush[0] == []
    start, end, _ = exporter.get_finished_spans()
    assert start.status.status_code == StatusCode.UNSET
    assert end.status.status_code == StatusCode.UNSET

    exporter.clear()
    with tracer.start_as_current_span("request"):
        helper._run_producer(generator=iter(['data: {"type":"MESSAGES_SNAPSHOT","messages":[]}\n\n']))
    snap_start, snap_end, _ = exporter.get_finished_spans()
    assert snap_start.status.status_code == StatusCode.UNSET
    assert snap_end.status.status_code == StatusCode.UNSET


def test_producer_start_and_end_spans_record_empty_error_and_preserve_primary(monkeypatch):
    """RUN_STARTED 刷盘抛非瞬时空文案异常时标红 start/end；EOD 次生超时不覆写主因且双异常均入事件。"""
    tracer, exporter, handler, helper = _make_producer_harness(monkeypatch, "producer-start-error")
    flush_calls = 0

    def fail_flush(_thread_id):
        nonlocal flush_calls
        flush_calls += 1
        if flush_calls == 1:
            raise RuntimeError()
        raise TimeoutError()

    monkeypatch.setattr(handler, "flush", fail_flush)
    chunks = [
        'data: {"type":"MESSAGES_SNAPSHOT","messages":[]}\n\n',
        'data: {"type":"RUN_STARTED","runId":"r1"}\n\n',
    ]
    with tracer.start_as_current_span("request"):
        helper._run_producer(generator=iter(chunks))

    start, end, _ = exporter.get_finished_spans()
    assert start.status.status_code == StatusCode.ERROR
    assert start.status.description == "RuntimeError"
    assert start.attributes["producer_error_type"] == "RuntimeError"
    assert [e.name for e in start.events] == ["exception"]

    assert end.status.status_code == StatusCode.ERROR
    assert end.status.description == "RuntimeError"
    assert end.attributes["producer_error_type"] == "RuntimeError"
    assert [e.attributes["exception.type"] for e in end.events if e.name == "exception"] == [
        "RuntimeError",
        "TimeoutError",
    ]


def test_producer_generator_exit_does_not_mark_error(monkeypatch):
    """GeneratorExit 属于正常关闭，不应把写入 span 标红。"""
    tracer, exporter, _, helper = _make_producer_harness(monkeypatch, "producer-gen-exit")

    def exiting_gen():
        raise GeneratorExit()
        yield "never"

    with tracer.start_as_current_span("request"):
        helper._run_producer(generator=exiting_gen())

    start, end, _ = exporter.get_finished_spans()
    assert start.status.status_code == StatusCode.UNSET
    assert end.status.status_code == StatusCode.UNSET
