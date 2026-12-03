import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from aidev_agent.services.messages_handler.control import ControlInputError
from aidev_agent.services.messages_handler.in_memory import InMemoryControlMixin


@pytest.fixture
def channel():
    handler = InMemoryControlMixin()
    handler._global_lock = threading.Lock()
    handler._control_inboxes = {}
    handler._producer_owners = set()
    handler.open_control("session", "run")
    return handler


@pytest.mark.parametrize("conflict", [False, True])
def test_input_retry_is_deduplicated_or_rejected(channel, conflict):
    channel.publish_control("session", "run", "id", "first")
    if conflict:
        with pytest.raises(ControlInputError, match="MESSAGE_ID_CONFLICT"):
            channel.publish_control("session", "run", "id", "changed")
    else:
        channel.publish_control("session", "run", "id", "first")
    assert [item["content"] for item in channel.drain_control("session", "run")] == ["first"]


def test_close_and_publish_have_a_single_order(channel):
    def publish():
        try:
            return channel.publish_control("session", "run", "id", "steer")
        except ControlInputError:
            return "closed"

    with ThreadPoolExecutor(2) as pool:
        sent = pool.submit(publish)
        received = pool.submit(channel.drain_control, "session", "run", close=True)
    assert (sent.result() == "received") == bool(received.result())
    if received.result():
        assert channel.drain_control("session", "run", close=True) == []
    with pytest.raises(ControlInputError, match="NO_ACTIVE_RUN"):
        channel.publish_control("session", "run", "next", "late")


def test_old_run_and_second_producer_cannot_take_current_run(channel):
    assert channel.acquire_producer("session")
    assert not channel.acquire_producer("session")
    with pytest.raises(ControlInputError, match="NO_ACTIVE_RUN"):
        channel.publish_control("session", "old-run", "id", "stale")
    channel.release_control("session", "old-run")
    assert channel.publish_control("session", "run", "id", "current") == "received"


@pytest.fixture
def redis_channel():
    from aidev_agent.services.messages_handler.redis import RedisMessageHandler

    handler = object.__new__(RedisMessageHandler)
    handler._client = pytest.importorskip("fakeredis").FakeRedis()
    handler._producer_tokens = {"session": b"owner"}
    handler._producer_lock_guard = threading.Lock()
    handler._queue_ttl_seconds = 600
    handler._control_runs = {}
    handler._client.set(handler._producer_lock_key("session"), b"owner")
    handler.open_control("session", "run")
    return handler


def test_redis_scripts_deduplicate_and_atomically_close(redis_channel):
    handler = redis_channel
    for _ in range(2):
        assert handler.publish_control("session", "run", "id", "text") == "published"
    with pytest.raises(ControlInputError, match="MESSAGE_ID_CONFLICT"):
        handler.publish_control("session", "run", "id", "different")
    assert len(handler.drain_control("session", "run", close=True)) == 1
    assert handler.drain_control("session", "run", close=True) == []
    with pytest.raises(ControlInputError, match="NO_ACTIVE_RUN"):
        handler.publish_control("session", "run", "late", "text")


def test_redis_rejects_stale_run_and_lost_producer_lease(redis_channel):
    handler = redis_channel
    with pytest.raises(ControlInputError, match="RUN_MISMATCH"):
        handler.publish_control("session", "old", "id", "text")
    handler.publish_control("session", "run", "id", "text")
    handler._client.set(handler._producer_lock_key("session"), b"new-owner")
    with pytest.raises(ControlInputError, match="NO_ACTIVE_RUN"):
        handler.drain_control("session", "run")
    with pytest.raises(ControlInputError, match="NO_ACTIVE_RUN"):
        handler.publish_control("session", "run", "next", "text")


@pytest.mark.parametrize("backend", ["channel", "redis_channel"])
def test_retried_logical_run_cannot_receive_previous_generation(request, backend):
    from aidev_agent.services.messages_handler.control import control_run_id

    handler = request.getfixturevalue(backend)
    handler.release_control("session", "run")
    handler.open_control("session", control_run_id("run", "new-generation"))
    with pytest.raises(ControlInputError):
        handler.publish_control("session", control_run_id("run", "old-generation"), "id", "stale")
    handler.publish_control("session", control_run_id("run", "new-generation"), "id", "current")


def test_redis_control_keys_renew_with_the_producer(redis_channel):
    key = redis_channel._key("session", "control_run")
    redis_channel._client.expire(key, 1)
    redis_channel.renew_control("session", b"owner")
    assert redis_channel._client.ttl(key) > 500


def test_rabbitmq_drains_only_current_run_on_owned_connection():
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from aidev_agent.services.messages_handler.control import encode_input
    from aidev_agent.services.messages_handler.rabbitmq import RabbitMQControlMixin

    handler = RabbitMQControlMixin()
    channel = MagicMock()
    channel.basic_get.side_effect = [
        (object(), None, encode_input("old", "id", "stale").encode()),
        (object(), None, encode_input("$current", "id", "current", configuration={"reasoning_effort": "low"}).encode()),
        (None, None, None),
    ]
    handler._producer_lock_io_lock = threading.Lock()
    handler._producer_lock_connections = {"session": SimpleNamespace(channel=lambda: channel)}
    handler._get_producer_lock_queue_name = lambda _: "owner-queue"
    handler._control_inboxes = {}
    handler._control_channels = {}
    handler.open_control("session", "run")
    items = handler.drain_control("session", "run")
    assert [item["content"] for item in items] == ["current"]
    assert items[0]["configuration"] == {"reasoning_effort": "low"}
    # The control channel is reused across drains and closed only when the run releases it.
    channel.close.assert_not_called()
    channel.basic_get.side_effect = [(None, None, None)]
    assert handler.drain_control("session", "run") == []
    handler.release_control("session", "run")
    channel.close.assert_called_once()


@pytest.mark.parametrize("backend", ["channel", "redis_channel"])
def test_session_targeted_input_resolves_active_run_and_rejects_after_close(request, backend):
    handler = request.getfixturevalue(backend)
    handler.publish_current_control("session", "id", "direction")
    assert handler.drain_control("session", "run")[0]["content"] == "direction"
    handler.drain_control("session", "run", close=True)
    with pytest.raises(ControlInputError):
        handler.publish_current_control("session", "late", "late")


@pytest.mark.parametrize("backend", ["channel", "redis_channel"])
def test_configuration_roundtrip_and_retry_conflict(request, backend):
    handler = request.getfixturevalue(backend)
    configuration = {"model": "new", "reasoning_effort": "low"}
    for _ in range(2):
        handler.publish_current_control("session", "id", "direction", configuration=configuration)
    with pytest.raises(ControlInputError, match="MESSAGE_ID_CONFLICT"):
        handler.publish_current_control("session", "id", "direction", configuration={"reasoning_effort": "high"})
    items = handler.drain_control("session", "run")
    assert len(items) == 1 and items[0]["configuration"] == configuration
