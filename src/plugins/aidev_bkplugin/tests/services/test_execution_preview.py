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
from django.db import OperationalError, connections
from django.utils import timezone


def stream(trace_id, is_finished=lambda: False, **kwargs):
    return iter_output_stream(trace_id, is_finished, lambda name, data: (name, data), **kwargs)


@pytest.fixture
def publisher(mocker):
    mocker.patch.object(execution_preview, "_delete_expired_events", return_value=0)
    publisher = execution_preview._PreviewPublisher(max_pending=16)
    mocker.patch.object(execution_preview, "_get_publisher", return_value=publisher)
    yield publisher
    publisher.pending.join()


@pytest.mark.django_db(transaction=True)
def test_two_watchers_and_distinct_executions(mocker, publisher):
    mocker.patch.object(execution_preview, "PREVIEW_PAGE_SIZE", 1)
    for trace_id in ("first", "second"):
        observer = OutputStreamObserver(trace_id)
        observer.on_chunk('data: {"type": "TOOL_CALL_RESULT", "delta": "hidden"}')
        observer.on_chunk(f"data: {json.dumps({'type': 'TEXT_MESSAGE_START', 'messageId': 'm1'})}")
        observer.on_chunk(f"data: {json.dumps({'type': 'TEXT_MESSAGE_CONTENT', 'messageId': 'm1', 'delta': trace_id})}")
        observer.on_chunk('data: {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "续"}')
        observer.on_complete(None)
    publisher.pending.join()

    expected = [
        ("ready", {"output_key": "output"}),
        ("agui", {"type": "TEXT_MESSAGE_START", "messageId": "m1"}),
        ("agui", {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "second续"}),
        ("end", {"reason": "completed"}),
    ]
    first_watcher, second_watcher = stream("second"), stream("second")
    assert list(zip(first_watcher, second_watcher, strict=True)) == list(zip(expected, expected, strict=True))
    assert list(stream("second")) == expected
    assert list(stream("first"))[2][1]["delta"] == "first续"
    assert list(
        OutputStreamEvent.objects.filter(trace_id="second").order_by("sequence").values_list("sequence", flat=True)
    ) == [1, 2, 3]


@pytest.mark.django_db
def test_coalesces_consecutive_deltas_only_for_matching_message_id():
    observer = OutputStreamObserver("coalesce")
    observer._publish(
        [
            {"type": "THINKING_TEXT_MESSAGE_CONTENT", "messageId": "t1", "delta": "先"},
            {"type": "THINKING_TEXT_MESSAGE_CONTENT", "messageId": "t1", "delta": "想"},
            {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "正"},
            {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "文"},
            {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m2", "delta": "二"},
            {"type": execution_preview.END_EVENT, "reason": "completed"},
        ]
    )
    assert list(stream("coalesce")) == [
        ("ready", {"output_key": "output"}),
        ("agui", {"type": "THINKING_TEXT_MESSAGE_CONTENT", "messageId": "t1", "delta": "先想"}),
        ("agui", {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "正文"}),
        ("agui", {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m2", "delta": "二"}),
        ("end", {"reason": "completed"}),
    ]


@pytest.mark.django_db
def test_long_tool_call_phase_does_not_trigger_premature_not_ready():
    observer = OutputStreamObserver("tool-phase")
    observer._publish([{"type": execution_preview.START_EVENT}])
    now = 0

    def sleep(seconds):
        nonlocal now
        now += seconds
        if now == 40:
            observer._publish(
                [
                    {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "工具完成后的回答"},
                    {"type": execution_preview.END_EVENT, "reason": "completed"},
                ]
            )

    events = list(stream("tool-phase", lambda: False, clock=lambda: now, sleep=sleep))
    assert ("agui", {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "工具完成后的回答"}) in events
    assert events[-1] == ("end", {"reason": "completed"})
    assert all(event != ("end", {"reason": "not_ready"}) for event in events)


@pytest.mark.django_db
def test_resume_from_after_sequence_and_fallback_when_cursor_missing():
    observer = OutputStreamObserver("resume")
    observer._publish([{"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "第一段"}])
    observer._publish([{"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "第二段"}])
    observer._publish([{"type": execution_preview.END_EVENT, "reason": "completed"}])

    resumed_events = list(stream("resume", after_sequence=1))
    assert resumed_events == [
        ("ready", {"output_key": "output", "resumed": True}),
        ("agui", {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "第二段"}),
        ("end", {"reason": "completed"}),
    ]

    # Missing cursor falls back to full replay without resumed=True.
    fallback_events = list(stream("resume", after_sequence=999))
    assert fallback_events == [
        ("ready", {"output_key": "output"}),
        ("agui", {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "第一段"}),
        ("agui", {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "第二段"}),
        ("end", {"reason": "completed"}),
    ]


@pytest.mark.django_db
def test_iter_output_stream_recovers_from_transient_db_error(mocker):
    observer = OutputStreamObserver("recover")
    observer._publish([{"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "ok"}])
    observer._publish([{"type": execution_preview.END_EVENT, "reason": "completed"}])

    original_filter = OutputStreamEvent.objects.filter
    attempts = 0

    def flaky_filter(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OperationalError("MySQL server has gone away")
        return original_filter(*args, **kwargs)

    mocker.patch.object(OutputStreamEvent.objects, "filter", side_effect=flaky_filter)
    close_all = mocker.patch.object(execution_preview.connections, "close_all")
    now = 0

    def sleep(seconds):
        nonlocal now
        now += seconds

    events = list(stream("recover", clock=lambda: now, sleep=sleep))
    assert close_all.call_count == 1
    assert events == [
        ("ready", {"output_key": "output"}),
        ("agui", {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "ok"}),
        ("end", {"reason": "completed"}),
    ]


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


def test_reasoning_is_limited_to_current_execution_turn_and_display_fields():
    prop = {"turn_id": "current", "extra": {"plugin_execution_id": "trace"}}
    items = [
        {"role": "reasoning", "content": ["old"], "property": {**prop, "turn_id": "old"}},
        {"role": "reasoning", "content": ["unmarked"], "property": {"turn_id": "current", "extra": None}},
        {"role": "assistant", "content": "final", "property": prop},
        {"role": "reasoning", "content": '["thinking"]', "duration": 8, "property": prop},
    ]
    assert get_turn_reasoning_messages(items, "current", "trace") == [
        {"id": None, "role": "reasoning", "content": ["thinking"], "duration": 8, "status": "complete"}
    ]


@pytest.mark.django_db
def test_preview_filters_raw_events_before_coalescing_and_on_replay(mocker):
    from ag_ui.core import TextMessageContentEvent
    from ag_ui.encoder import EventEncoder

    observer = OutputStreamObserver("display")
    frames = []
    mocker.patch.object(observer, "_enqueue", side_effect=frames.append)
    for text in ["第一", "段"]:
        event = TextMessageContentEvent(message_id="m1", delta=text, raw_event={"data": {"chunk": text}})
        observer.on_chunk(EventEncoder().encode(event))
    observer.on_chunk('data: {"type":"TEXT_MESSAGE_END","messageId":"m1","rawEvent":{"data":"private"}}')
    observer.on_complete(None)
    assert all("rawEvent" not in frame for frame in frames)
    observer._publish(frames)
    rows = OutputStreamEvent.objects.filter(trace_id="display")
    assert rows.count() == 3
    first = rows.get(sequence=1)
    assert first.payload == {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "第一段"}
    # Old rows can still contain full model events until they expire.
    first.payload.update(rawEvent={"data": "private"}, extra={"note": "private"})
    first.save()
    assert list(stream("display"))[1] == (
        "agui",
        {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "第一段"},
    )


@pytest.mark.django_db
def test_persistent_state_error_has_its_own_retry_limit(mocker):
    OutputStreamObserver("state")._publish([{"type": execution_preview.START_EVENT}])
    check = mocker.Mock(side_effect=OperationalError("state unavailable"))
    mocker.patch.object(execution_preview.connections, "close_all")
    sleep = mocker.Mock()
    with pytest.raises(OperationalError):
        list(stream("state", is_finished=check, sleep=sleep))
    assert check.call_count == execution_preview.PREVIEW_DB_ERROR_RETRIES + 1
    assert sleep.call_count == execution_preview.PREVIEW_DB_ERROR_RETRIES


@pytest.mark.django_db
def test_transient_cursor_failure_still_resumes(mocker):
    observer = OutputStreamObserver("cursor")
    observer._publish(
        [
            {"type": "TEXT_MESSAGE_CONTENT", "delta": "first"},
            {"type": execution_preview.END_EVENT, "reason": "completed"},
        ]
    )
    original = OutputStreamEvent.objects.filter
    mocker.patch.object(execution_preview.connections, "close_all")
    mocker.patch.object(
        OutputStreamEvent.objects,
        "filter",
        side_effect=[
            OperationalError("unavailable"),
            original(sequence=1),
            original(sequence__gt=1),
        ],
    )
    assert list(stream("cursor", after_sequence=1, sleep=mocker.Mock())) == [
        ("ready", {"output_key": "output", "resumed": True}),
        ("end", {"reason": "completed"}),
    ]


@pytest.mark.django_db(transaction=True)
def test_stream_reuses_connection_until_disconnect(monkeypatch, mocker):
    db = connections["default"]
    monkeypatch.setitem(db.settings_dict, "CONN_MAX_AGE", 0)
    db.close()
    connect = mocker.spy(db, "connect")
    clock = 0

    def sleep(seconds):
        nonlocal clock
        clock += seconds

    def is_finished():
        return OutputStreamEvent.objects.filter(trace_id="idle").exists()

    events = stream("idle", is_finished, clock=lambda: clock, sleep=sleep)
    assert next(events)[0] == "ready"
    assert next(events) == ": ping\n\n"
    events.close()
    assert connect.call_count == 1
    assert db.connection is None
