import json
from threading import Event

import pytest
from aidev_bkplugin.services import execution_preview
from aidev_bkplugin.services.execution_preview import (
    OutputStreamObserver,
    get_turn_reasoning_messages,
    is_output_stream_enabled,
    iter_output_stream,
    replay_handler,
)


class ReplayHandler:
    def __init__(self):
        self.data = {}

    def has_replay_stream(self, key):
        return bool(self.data.get(key))

    def append_replay_batch(self, key, frames, *, completed=False):
        self.data.setdefault(key, []).extend(frames)

    def get_messages_since(self, key, offset, timeout):
        return self.data[key][offset:], len(self.data[key])


def collect(trace_id, backend):
    return list(iter_output_stream(trace_id, backend, lambda: False, lambda name, data: (name, data)))


@pytest.mark.parametrize(
    "storage,expected",
    [
        ({}, False),
        ({"answer_stream": True}, True),
        ({"output_stream_enabled": True}, True),
        ({"output_stream_enabled": False, "answer_stream": True}, False),
    ],
)
def test_output_stream_enabled_reads_legacy_storage(storage, expected):
    assert is_output_stream_enabled(storage) is expected


@pytest.fixture
def publisher(mocker):
    publisher = execution_preview._PreviewPublisher(max_pending=8)
    mocker.patch.object(execution_preview, "_get_publisher", return_value=publisher)
    yield publisher
    publisher.pending.join()


def test_two_watchers_and_distinct_executions(mocker, publisher):
    backend = ReplayHandler()
    mocker.patch("aidev_bkplugin.services.execution_preview.replay_handler", return_value=backend)
    for trace_id in ("first", "second"):
        observer = OutputStreamObserver(trace_id)
        observer.on_chunk('data: {"type": "TOOL_CALL_RESULT", "delta": "hidden"}')
        observer.on_chunk(f"data: {json.dumps({'type': 'TEXT_MESSAGE_CONTENT', 'delta': trace_id})}")
        observer.on_complete(None)
    publisher.pending.join()

    expected = [
        ("ready", {"output_key": "output"}),
        ("agui", {"type": "TEXT_MESSAGE_CONTENT", "delta": "second"}),
        ("end", {"reason": "completed"}),
    ]
    assert collect("second", backend) == expected
    assert collect("second", backend) == expected
    assert collect("first", backend)[1][1]["delta"] == "first"


def test_preview_backend_failure_isolated_from_agent(mocker, publisher):
    backend = mocker.Mock()
    backend.has_replay_stream.side_effect = RuntimeError("backend unavailable")
    mocker.patch("aidev_bkplugin.services.execution_preview.replay_handler", return_value=backend)
    observer = OutputStreamObserver("execution")
    observer.on_chunk('data: {"type": "TEXT_MESSAGE_CONTENT", "delta": "hello"}')
    observer.on_complete(None)
    publisher.pending.join()
    assert observer.disabled
    backend.append_replay_batch.assert_not_called()


def test_blocked_redis_drops_preview_when_queue_is_full(mocker):
    publisher = execution_preview._PreviewPublisher(max_pending=1)
    mocker.patch.object(execution_preview, "_get_publisher", return_value=publisher)
    entered, unblock = Event(), Event()
    backend = mocker.Mock()
    backend.has_replay_stream.return_value = False

    def slow_write(*args, **kwargs):
        entered.set()
        assert unblock.wait(5)

    backend.append_replay_batch.side_effect = slow_write
    mocker.patch.object(execution_preview, "replay_handler", return_value=backend)
    observer = OutputStreamObserver("blocked")
    chunk = 'data: {"type": "TEXT_MESSAGE_CONTENT", "delta": "hello"}'
    try:
        observer.on_chunk(chunk)
        assert entered.wait(2)
        observer.on_chunk(chunk)
        observer.on_complete(None)
        assert observer.disabled and not unblock.is_set()
    finally:
        unblock.set()
        publisher.pending.join()
    backend.append_replay_batch.assert_called_once()


def test_stream_drains_events_written_after_formal_completion():
    backend = ReplayHandler()
    now = 0

    def sleep(seconds):
        nonlocal now
        now += seconds
        backend.append_replay_batch(
            "bkplugin-answer-trace", [{"type": execution_preview.END_EVENT, "reason": "completed"}]
        )

    events = iter_output_stream(
        "trace", backend, lambda: True, lambda event, data: (event, data), clock=lambda: now, sleep=sleep
    )
    assert list(events)[-1] == ("end", {"reason": "completed"})


def test_preview_uses_redis_independently_of_the_chat_backend(mocker, monkeypatch):
    backend = mocker.patch("aidev_agent.services.messages_handler.redis.RedisMessageHandler")
    monkeypatch.setenv("MESSAGE_HANDLER_TYPE", "rabbitmq")
    monkeypatch.delenv("MESSAGE_REDIS_URL", raising=False)
    assert replay_handler() is None
    backend.assert_not_called()

    monkeypatch.setenv("MESSAGE_REDIS_URL", "redis://unit-test")
    assert replay_handler() is backend.return_value


def test_reasoning_is_limited_to_current_turn_and_display_fields():
    items = [
        {"role": "reasoning", "content": ["old"], "property": {"turn_id": "old"}},
        {"role": "assistant", "content": "final", "property": {"turn_id": "current"}},
        {"role": "reasoning", "content": '["thinking"]', "duration": 8, "property": {"turn_id": "current"}},
    ]
    assert get_turn_reasoning_messages(items, "current") == [
        {"id": None, "role": "reasoning", "content": ["thinking"], "duration": 8, "status": "complete"}
    ]
