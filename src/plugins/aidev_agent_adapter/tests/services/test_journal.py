import json
from unittest.mock import patch

import pytest
from ag_ui.core import CustomEvent, RunFinishedEvent, TextMessageStartEvent
from aidev_agent_adapter.services.journal import Journal


def test_append_timestamps_each_event_and_replays_persisted_values(tmp_path):
    event = CustomEvent(name="progress", value=1, timestamp=None)
    finished = RunFinishedEvent(thread_id="thread", run_id="run")
    millis = [1700000000000 + i for i in range(3)]
    with Journal(tmp_path / "journal", "id") as journal:
        with patch(
            "aidev_agent_adapter.services.journal.time_ns", side_effect=[t * 1_000_000 + 999999 for t in millis]
        ):
            journal.claim("run", "thread", {})
            journal.append("run", event, finished, terminal=True)
        assert event.timestamp is None and finished.timestamp is None
        rows = journal.replay("run")
        assert [row["event"]["type"] for row in rows] == ["RUN_STARTED", "CUSTOM", "RUN_FINISHED"]
        for i, row in enumerate(rows, 1):
            assert set(row) == {"runId", "threadId", "sequence", "eventId", "event"}
            assert (row["runId"], row["threadId"], row["sequence"], row["eventId"]) == ("run", "thread", i, f"run:{i}")
            assert type(row["event"]["timestamp"]) is int
            assert row["event"]["timestamp"] == millis[i - 1]
        assert journal.terminal("run")
    with Journal(tmp_path / "journal", "id") as journal:
        assert journal.replay("run", after=1) == rows[1:]


@pytest.mark.parametrize("timestamp", [0, 1700000000123])
def test_append_preserves_timestamp(tmp_path, timestamp):
    with Journal(tmp_path / "journal", "id") as journal:
        journal.claim("run", "thread", {})
        journal.append("run", CustomEvent(name="progress", value=1, timestamp=timestamp))
        assert journal.replay("run", after=1)[0]["event"]["timestamp"] == timestamp


def test_abort_timestamps_closing_events_without_backfilling_history(tmp_path):
    with Journal(tmp_path / "journal", "id") as journal:
        journal.claim("run", "thread", {})
        legacy = journal.replay("run")[0]
        legacy["event"].pop("timestamp", None)
        payload = json.dumps(legacy)
        with journal.db:
            journal.db.execute("UPDATE events SET payload=? WHERE sequence=1", (payload,))
        journal.append("run", TextMessageStartEvent(message_id="m"))
        journal.abort("run", "ERROR", "interrupted")
        rows = journal.replay("run")
        assert rows[0] == legacy
        assert journal.db.execute("SELECT payload FROM events WHERE sequence=1").fetchone()[0] == payload
        assert [row["event"]["type"] for row in rows[1:]] == ["TEXT_MESSAGE_START", "TEXT_MESSAGE_END", "RUN_ERROR"]
        assert all(type(row["event"]["timestamp"]) is int for row in rows[1:])
        assert journal.terminal("run")
