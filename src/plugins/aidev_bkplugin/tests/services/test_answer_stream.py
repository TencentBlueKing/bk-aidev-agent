import json

from aidev_bkplugin.services.answer_stream import AnswerStreamObserver, reasoning_messages, replay_handler, stream_answer


class ReplayHandler:
    def __init__(self):
        self.data = {}

    def has_replay_stream(self, key):
        return bool(self.data.get(key))

    def put(self, key, frame):
        self.data.setdefault(key, []).append(frame)

    def flush(self, key):
        pass

    def arm_completed_replay_expiry(self, key):
        return True

    def get_messages_since(self, key, offset, timeout):
        return self.data[key][offset:], len(self.data[key])


def collect(trace_id, backend):
    return list(stream_answer(trace_id, backend, lambda: False, lambda name, data: (name, data)))


def test_two_watchers_and_distinct_executions(mocker):
    backend = ReplayHandler()
    mocker.patch("aidev_bkplugin.services.answer_stream.replay_handler", return_value=backend)
    for trace_id in ("first", "second"):
        observer = AnswerStreamObserver(trace_id)
        observer.on_chunk('data: {"type": "TOOL_CALL_RESULT", "delta": "hidden"}')
        observer.on_chunk(f"data: {json.dumps({'type': 'TEXT_MESSAGE_CONTENT', 'delta': trace_id})}")
        observer.on_complete(None)

    expected = [
        ("ready", {"output_key": "output"}),
        ("agui", {"type": "TEXT_MESSAGE_CONTENT", "delta": "second"}),
        ("end", {"reason": "completed"}),
    ]
    assert collect("second", backend) == expected
    assert collect("second", backend) == expected
    assert collect("first", backend)[1][1]["delta"] == "first"


def test_preview_backend_failure_isolated_from_agent(mocker):
    backend = mocker.Mock()
    backend.has_replay_stream.side_effect = RuntimeError("backend unavailable")
    mocker.patch("aidev_bkplugin.services.answer_stream.replay_handler", return_value=backend)
    observer = AnswerStreamObserver("execution")
    observer.on_chunk('data: {"type": "TEXT_MESSAGE_CONTENT", "delta": "hello"}')
    observer.on_complete(None)
    backend.put.assert_not_called()


def test_preview_uses_redis_independently_of_the_chat_backend(mocker, monkeypatch):
    backend = mocker.patch("aidev_agent.services.messages_handler.redis.RedisMessageHandler")
    monkeypatch.setenv("MESSAGE_HANDLER_TYPE", "rabbitmq")
    monkeypatch.delenv("MESSAGE_REDIS_URL", raising=False)
    assert replay_handler() is None
    backend.assert_not_called()

    monkeypatch.setenv("MESSAGE_REDIS_URL", "redis://unit-test")
    assert replay_handler() is backend.return_value


def test_history_is_limited_to_current_turn_and_display_fields():
    items = [
        {"role": "reasoning", "content": ["old"], "property": {"turn_id": "old"}},
        {"role": "assistant", "content": "final", "property": {"turn_id": "current"}},
        {"role": "reasoning", "content": '["thinking"]', "duration": 8, "property": {"turn_id": "current"}},
    ]
    assert reasoning_messages(items, "current") == [
        {"id": None, "role": "reasoning", "content": ["thinking"], "duration": 8, "status": "complete"}
    ]
