import json
from datetime import timedelta
from threading import Event

import pytest
from aidev_bkplugin.models import OutputStreamEvent
from aidev_bkplugin.services import execution_preview
from aidev_bkplugin.services.execution_preview import (
    OutputStreamObserver,
    get_turn_reasoning_messages,
    iter_output_stream,
)
from django.db import OperationalError
from django.utils import timezone


def stream(trace_id, is_finished=lambda: False, **kwargs):
    return iter_output_stream(trace_id, is_finished, lambda name, data: (name, data), **kwargs)


@pytest.fixture
def publisher(mocker):
    mocker.patch.object(execution_preview, "_delete_expired_events", return_value=0)
    publisher = execution_preview._PreviewPublisher(max_pending=8)
    mocker.patch.object(execution_preview, "_get_publisher", return_value=publisher)
    yield publisher
    publisher.pending.join()


@pytest.mark.django_db(transaction=True)
def test_two_watchers_and_distinct_executions(mocker, publisher):
    mocker.patch.object(execution_preview, "PREVIEW_PAGE_SIZE", 1)
    for trace_id in ("first", "second"):
        observer = OutputStreamObserver(trace_id)
        observer.on_chunk('data: {"type": "TOOL_CALL_RESULT", "delta": "hidden"}')
        observer.on_chunk(f"data: {json.dumps({'type': 'TEXT_MESSAGE_CONTENT', 'delta': trace_id})}")
        observer.on_chunk('data: {"type": "TEXT_MESSAGE_CONTENT", "delta": "续"}')
        observer.on_complete(None)
    publisher.pending.join()

    expected = [
        ("ready", {"output_key": "output"}),
        ("agui", {"type": "TEXT_MESSAGE_CONTENT", "delta": "second"}),
        ("agui", {"type": "TEXT_MESSAGE_CONTENT", "delta": "续"}),
        ("end", {"reason": "completed"}),
    ]
    first_watcher, second_watcher = stream("second"), stream("second")
    assert list(zip(first_watcher, second_watcher, strict=True)) == list(zip(expected, expected, strict=True))
    assert list(stream("second")) == expected
    assert list(stream("first"))[1][1]["delta"] == "first"
    assert list(
        OutputStreamEvent.objects.filter(trace_id="second").order_by("sequence").values_list("sequence", flat=True)
    ) == [1, 2, 3]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("existing_preview_detected", [True, False])
def test_duplicate_producer_cannot_append_to_first_attempt(mocker, existing_preview_detected):
    first = OutputStreamObserver("trace")
    first._publish([{"type": "TEXT_MESSAGE_CONTENT", "delta": "first"}])
    if not existing_preview_detected:
        # Simulate two workers checking for the stream before the first batch commits.
        mocker.patch("django.db.models.QuerySet.exists", return_value=False)
    duplicate = OutputStreamObserver("trace")
    duplicate._publish([{"type": "TEXT_MESSAGE_CONTENT", "delta": "duplicate"}])
    first._publish([{"type": execution_preview.END_EVENT, "reason": "completed"}])

    assert duplicate.disabled
    assert list(stream("trace"))[1:] == [
        ("agui", {"type": "TEXT_MESSAGE_CONTENT", "delta": "first"}),
        ("end", {"reason": "completed"}),
    ]


@pytest.mark.django_db(transaction=True)
def test_preview_database_failure_isolated_from_agent(mocker, publisher):
    write = mocker.patch.object(OutputStreamEvent.objects, "bulk_create", side_effect=OperationalError("database down"))
    observer = OutputStreamObserver("execution")
    observer.on_chunk('data: {"type": "TEXT_MESSAGE_CONTENT", "delta": "hello"}')
    publisher.pending.join()
    observer.on_complete(None)
    assert observer.disabled
    write.assert_called_once()
    assert not OutputStreamEvent.objects.exists()


def test_blocked_database_drops_preview_when_queue_is_full(mocker):
    publisher = execution_preview._PreviewPublisher(max_pending=1)
    mocker.patch.object(execution_preview, "_get_publisher", return_value=publisher)
    mocker.patch.object(execution_preview, "_delete_expired_events", return_value=0)
    mocker.patch("django.db.models.QuerySet.exists", return_value=False)
    entered, unblock = Event(), Event()

    def slow_write(*args, **kwargs):
        entered.set()
        assert unblock.wait(5)

    write = mocker.patch.object(OutputStreamEvent.objects, "bulk_create", side_effect=slow_write)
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
    write.assert_called_once()


@pytest.mark.django_db
def test_stream_drains_events_written_after_formal_completion():
    observer = OutputStreamObserver("trace")
    observer._publish([{"type": "THINKING_TEXT_MESSAGE_CONTENT", "delta": "thinking"}])
    now = 0

    def sleep(seconds):
        nonlocal now
        now += seconds
        observer._publish([{"type": execution_preview.END_EVENT, "reason": "completed"}])

    assert list(stream("trace", lambda: True, clock=lambda: now, sleep=sleep))[1:] == [
        ("agui", {"type": "THINKING_TEXT_MESSAGE_CONTENT", "delta": "thinking"}),
        ("end", {"reason": "completed"}),
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(("is_finished", "reason"), [(True, "finished"), (False, "not_ready")])
def test_stream_closes_when_no_events_arrive(is_finished, reason):
    now = 0

    def sleep(seconds):
        nonlocal now
        now += seconds

    events = stream("missing", lambda: is_finished, clock=lambda: now, sleep=sleep)
    assert list(events)[-1] == ("end", {"reason": reason})


@pytest.mark.django_db
def test_expired_preview_is_hidden_even_during_batched_cleanup(mocker):
    old = OutputStreamObserver("old")
    old._publish([{"type": "TEXT_MESSAGE_CONTENT", "delta": "expired"}])
    old._publish([{"type": execution_preview.END_EVENT, "reason": "completed"}])
    fresh = OutputStreamObserver("fresh")
    fresh._publish([{"type": execution_preview.END_EVENT, "reason": "completed"}])
    assert OutputStreamEvent.objects.filter(trace_id="old", expires_at=old.expires_at).count() == 2
    old.expires_at = timezone.now() - timedelta(seconds=1)
    OutputStreamEvent.objects.filter(trace_id="old").update(expires_at=old.expires_at)

    mocker.patch.object(execution_preview, "PREVIEW_CLEANUP_BATCH_SIZE", 1)
    assert execution_preview._delete_expired_events() == 1
    assert OutputStreamEvent.objects.filter(trace_id="old").count() == 1
    old._publish([{"type": "TEXT_MESSAGE_CONTENT", "delta": "too late"}])
    assert old.disabled

    now = 0

    def sleep(seconds):
        nonlocal now
        now += seconds

    assert list(stream("old", lambda: True, clock=lambda: now, sleep=sleep)) == [
        ("ready", {"output_key": "output"}),
        ("end", {"reason": "finished"}),
    ]
    assert execution_preview._delete_expired_events() == 1
    assert execution_preview._delete_expired_events() == 0
    assert list(stream("fresh"))[-1] == ("end", {"reason": "completed"})


def test_reasoning_is_limited_to_current_turn_and_display_fields():
    items = [
        {"role": "reasoning", "content": ["old"], "property": {"turn_id": "old"}},
        {"role": "assistant", "content": "final", "property": {"turn_id": "current"}},
        {"role": "reasoning", "content": '["thinking"]', "duration": 8, "property": {"turn_id": "current"}},
    ]
    assert get_turn_reasoning_messages(items, "current") == [
        {"id": None, "role": "reasoning", "content": ["thinking"], "duration": 8, "status": "complete"}
    ]
