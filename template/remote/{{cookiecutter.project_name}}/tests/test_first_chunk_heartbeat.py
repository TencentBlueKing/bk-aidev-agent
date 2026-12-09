from threading import Event

import pytest
from bk_plugin.services import channel_gateway


def test_heartbeat_until_first_event(monkeypatch):
    release = Event()
    first = {"type": "RUN_STARTED"}
    last = {"type": "RUN_FINISHED"}

    def upstream():
        assert release.wait(3)
        yield first
        yield last

    assert channel_gateway.FIRST_CHUNK_HEARTBEAT_SECONDS == 5
    monkeypatch.setattr(channel_gateway, "FIRST_CHUNK_HEARTBEAT_SECONDS", 0.01)
    stream = channel_gateway.with_first_chunk_heartbeat(upstream())
    heartbeat = {"type": "RAW", "event": {"type": "heartbeat"}}
    assert next(stream) == next(stream) == heartbeat
    release.set()
    assert list(stream) == [first, last]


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


def test_first_read_failure_propagates():
    def upstream():
        raise channel_gateway.ChannelGatewayError("unavailable")
        yield

    with pytest.raises(channel_gateway.ChannelGatewayError, match="unavailable"):
        next(channel_gateway.with_first_chunk_heartbeat(upstream()))
