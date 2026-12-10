import time
from threading import Event

import pytest
from bk_plugin.services import channel_gateway


def test_immediate_heartbeat_then_periodic_until_first_event(monkeypatch):
    release = Event()
    first = {"type": "RUN_STARTED"}
    last = {"type": "RUN_FINISHED"}

    def upstream():
        assert release.wait(3)
        yield first
        yield last

    assert channel_gateway.FIRST_CHUNK_HEARTBEAT_SECONDS == 5
    # 验证进流立即下发首个心跳，无需等待 5 秒超时。
    started = time.monotonic()
    stream_fast = channel_gateway.with_first_chunk_heartbeat(upstream())
    heartbeat = {"type": "RAW", "event": {"type": "heartbeat"}}
    assert next(stream_fast) == heartbeat
    assert time.monotonic() - started < 1.0
    release.set()
    assert list(stream_fast) == [first, last]

    # 验证首包到达前按间隔持续发送心跳，收到首包后直接透传后续事件。
    release2 = Event()

    def upstream2():
        assert release2.wait(3)
        yield first
        yield last

    monkeypatch.setattr(channel_gateway, "FIRST_CHUNK_HEARTBEAT_SECONDS", 0.01)
    stream = channel_gateway.with_first_chunk_heartbeat(upstream2())
    assert next(stream) == heartbeat
    assert next(stream) == heartbeat
    assert next(stream) == heartbeat
    release2.set()
    assert list(stream) == [first, last]


def test_stream_factory_emits_immediate_heartbeat_before_connect_completes(monkeypatch):
    connect_release = Event()
    closed = Event()
    heartbeat = {"type": "RAW", "event": {"type": "heartbeat"}}
    first = {"type": "RUN_STARTED"}

    def factory():
        assert connect_release.wait(3)

        def _gen():
            try:
                yield first
            finally:
                closed.set()

        return _gen()

    monkeypatch.setattr(channel_gateway, "FIRST_CHUNK_HEARTBEAT_SECONDS", 0.01)
    stream = channel_gateway.with_first_chunk_heartbeat(factory)
    assert next(stream) == heartbeat
    assert next(stream) == heartbeat
    connect_release.set()
    assert list(stream) == [first]
    assert closed.wait(1)


def test_disconnect_before_first_event_closes_upstream(monkeypatch):
    release = Event()
    closed = Event()

    def upstream():
        try:
            assert release.wait(3)
            yield {"type": "RUN_STARTED"}
        finally:
            closed.set()

    monkeypatch.setattr(channel_gateway, "FIRST_CHUNK_HEARTBEAT_SECONDS", 0.01)
    stream = channel_gateway.with_first_chunk_heartbeat(upstream())
    assert next(stream)["type"] == "RAW"
    stream.close()
    release.set()
    assert closed.wait(1)


def test_first_read_failure_propagates_after_initial_heartbeat():
    def upstream():
        raise channel_gateway.ChannelGatewayError("unavailable")
        yield

    stream = channel_gateway.with_first_chunk_heartbeat(upstream())
    assert next(stream) == {"type": "RAW", "event": {"type": "heartbeat"}}
    with pytest.raises(channel_gateway.ChannelGatewayError, match="unavailable"):
        next(stream)
