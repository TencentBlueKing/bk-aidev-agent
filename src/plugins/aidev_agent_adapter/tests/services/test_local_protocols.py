import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from acp import PROTOCOL_VERSION
from aidev_agent_adapter.runtimes.local_protocols import ACPClient, CodeBuddyClient, CodexClient
from aidev_agent_adapter.services.supervisor import LocalApproval, RuntimeInstance


@pytest.fixture
def instance(tmp_path, monkeypatch):
    monkeypatch.setenv("AIDEV_ACCESS_TOKEN", "never-inherit")
    monkeypatch.setattr(
        "aidev_agent_adapter.services.supervisor.confined_command",
        lambda *_: (sys.executable, "-m", "tests.fake_agent"),
    )
    return RuntimeInstance(tmp_path / "state", "offline", ("codebuddy", "--acp"), tmp_path)


async def test_stdio_replay(instance):
    packet = dict(type="chat.start", thread_id="t", run_id="run", text="hello")
    try:
        await instance.handle(packet)
        await asyncio.wait_for(instance._tasks["run"], 5)
        result = await instance.handle(packet)
        assert result["events"][-1]["event"]["type"] == "RUN_FINISHED"
        assert not instance._tasks
        assert instance.journal.remote_session("t") == "session-1"
        assert result == await instance.handle(dict(type="chat.resume", thread_id="t", run_id="run"))
    finally:
        await instance.close()


async def test_cancel_and_queue(instance):
    packet = dict(type="chat.start", thread_id="t", run_id="run", text="wait-for-cancel")
    try:
        await instance.handle(packet)
        async with asyncio.timeout(5):
            async for row in instance.events("run"):
                if row["event"]["type"] == "TEXT_MESSAGE_CONTENT":
                    break
        await instance.cancel("run")
        assert instance.journal.replay("run")[-1]["event"]["code"] == "CANCELLED"
        assert instance.cooldown["t"] > asyncio.get_running_loop().time() + 0.45
        await instance.handle({**packet, "run_id": "next"})
        await asyncio.sleep(0)
        await instance.cancel("next")
        assert instance.journal.replay("next")[-1]["event"]["code"] == "CANCELLED_BEFORE_DISPATCH"
        assert instance.cooldown["t"] > asyncio.get_running_loop().time()
        assert "other" not in instance.cooldown
    finally:
        await instance.close()


@pytest.fixture
async def codex():
    reader = asyncio.StreamReader()
    writer = Mock(drain=AsyncMock())
    mapper = Mock(active_message=None, run_id="run")
    client = CodexClient(reader, writer, mapper, AsyncMock(return_value=False))
    try:
        yield client
    finally:
        await client.close()


async def rpc(client, method, result):
    async with asyncio.timeout(1):
        while (
            not client.writer.write.called or json.loads(client.writer.write.call_args.args[0]).get("method") != method
        ):
            await asyncio.sleep(0)
    frame = json.loads(client.writer.write.call_args.args[0])
    client.reader.feed_data(json.dumps(dict(id=frame["id"], result=result)).encode() + b"\n")
    return frame["params"]


@pytest.mark.parametrize("saved", [None, "thread"])
async def test_codex_interrupt(codex, saved):
    opening = asyncio.create_task(codex.open("/workspace", saved))
    await rpc(codex, "initialize", {})
    params = await rpc(codex, "thread/resume" if saved else "thread/start", {"thread": {"id": "thread"}})
    assert params["sandbox"] == "read-only"
    assert await opening == "thread"
    task = asyncio.create_task(codex.prompt("hello"))
    await rpc(codex, "turn/start", {"turn": {"id": "current"}})
    await codex.started.wait()
    for turn in ("old", "current"):
        delta = dict(threadId="thread", turnId=turn, delta="hello")
        codex.reader.feed_data(json.dumps(dict(method="item/agentMessage/delta", params=delta)).encode() + b"\n")
    cancel = asyncio.create_task(codex.cancel())
    assert await rpc(codex, "turn/interrupt", {}) == {"threadId": "thread", "turnId": "current"}
    await cancel
    assert not task.done()
    assert codex.mapper.emit.call_count == 2
    end = dict(threadId="thread", turn={"id": "current", "status": "interrupted"})
    codex.reader.feed_data(json.dumps(dict(method="turn/completed", params=end)).encode() + b"\n")
    assert await asyncio.wait_for(task, 1) == "cancelled"


async def test_codex_stop_while_approval_pending(codex):
    codex.session = "thread"
    question = asyncio.Event()

    async def wait_for_user(*args):
        question.set()
        await asyncio.Future()

    codex.approval = wait_for_user
    task = asyncio.create_task(codex.prompt("hello"))
    await rpc(codex, "turn/start", {"turn": {"id": "current"}})
    params = dict(threadId="thread", turnId="current", itemId="item")
    packet = dict(id=89, method="item/commandExecution/requestApproval", params=params)
    codex.reader.feed_data(json.dumps(packet).encode() + b"\n")
    await asyncio.wait_for(question.wait(), 1)
    cancel = asyncio.create_task(codex.cancel())
    await rpc(codex, "turn/interrupt", {})
    await cancel
    assert not task.done()
    end = dict(threadId="thread", turn={"id": "current", "status": "interrupted"})
    codex.reader.feed_data(json.dumps(dict(method="turn/completed", params=end)).encode() + b"\n")
    assert await asyncio.wait_for(task, 1) == "cancelled"


async def test_acp_rejects_by_default(instance):
    try:
        await instance.handle(dict(type="chat.start", thread_id="t", run_id="run", text="permission"))
        await asyncio.wait_for(instance._tasks["run"], 5)
        events = [row["event"] for row in instance.journal.replay("run")]
        assert any(event.get("name") == "approval.required" for event in events)
        assert events[-1]["type"] == "RUN_FINISHED"
    finally:
        await instance.close()


def test_codebuddy_outcome_filters_diagnostics():
    client = object.__new__(CodeBuddyClient)
    client.mapper = Mock()
    result = Mock(
        field_meta={"codebuddy.ai/outcome": {"status": "failed", "diagnostic": "private"}}, stop_reason="end_turn"
    )
    with pytest.raises(RuntimeError):
        client.stop_reason(result)
    assert client.mapper.emit.call_args.args[0].value == {"status": "failed"}


@pytest.mark.parametrize("eof", [True, False])
async def test_start_failure_wakes_cancel(codex, eof):
    task = asyncio.create_task(codex.prompt("q"))
    await asyncio.sleep(0)
    stop = asyncio.create_task(codex.cancel())
    if eof:
        codex.reader.feed_eof()
    else:
        codex.reader.feed_data(b'{"id":1,"error":{}}\n')
    await asyncio.wait_for(stop, 0.5)
    with pytest.raises((RuntimeError, ConnectionError)):
        await task
    assert codex.writer.write.call_count == 1


async def test_serial_writes(codex):
    draining = False

    async def drain():
        nonlocal draining
        assert not draining
        draining = True
        await asyncio.sleep(0)
        draining = False

    codex.writer.drain.side_effect = drain
    await asyncio.gather(codex._send(id=1), codex._send(id=2))
    assert codex.writer.write.call_count == 2


@pytest.mark.parametrize(
    "allowed,stopping,expected", [(True, False, "accept"), (False, False, "decline"), (True, True, "decline")]
)
async def test_codex_decision(codex, allowed, stopping, expected):
    codex.turn = "turn"
    codex.session = "session"
    codex.stopping = stopping
    codex.approval.return_value = allowed
    params = dict(turnId="turn", threadId="session", itemId="item")
    await codex._approve(dict(id=1, params=params))
    assert json.loads(codex.writer.write.call_args.args[0])["result"]["decision"] == expected
    assert codex.approval.await_count == int(not stopping)


async def test_invalid_and_late_notifications(codex):
    codex.reader.feed_data(b'{"method":["invalid"],"id":1}\n')
    codex.session = "s"
    codex.turn = "t"
    codex.reader.feed_data(b'invalid\n[]\n{"method":"turn/completed","params":{"threadId":"s"}}\n')
    for delta in ("", None, 42):
        params = dict(threadId="s", turnId="t", delta=delta)
        codex.reader.feed_data(json.dumps(dict(method="item/agentMessage/delta", params=params)).encode() + b"\n")
    await asyncio.sleep(0)
    codex.stopping = True
    params["delta"] = "late"
    codex.reader.feed_data(json.dumps(dict(method="item/agentMessage/delta", params=params)).encode() + b"\n")
    codex.reader.feed_data(
        b'{"method":"turn/completed","params":{"threadId":"s","turn":{"id":"t","status":"interrupted"}}}\n'
    )
    assert await asyncio.wait_for(codex.terminal, 1) == "interrupted"
    codex.mapper.emit.assert_not_called()


@pytest.mark.parametrize(
    "version,caps,error",
    [(0, None, ValueError), (PROTOCOL_VERSION, None, RuntimeError), (PROTOCOL_VERSION, Mock(load_session=True), None)],
)
async def test_acp_load(monkeypatch, version, caps, error):
    conn = AsyncMock()
    conn.initialize.return_value = SimpleNamespace(protocol_version=version, agent_capabilities=caps)
    monkeypatch.setattr("aidev_agent_adapter.runtimes.local_protocols.connect_to_agent", lambda *_: conn)
    client = ACPClient(None, None, Mock(), AsyncMock())
    if error:
        with pytest.raises(error):
            await client.open("/workspace", "saved")
        conn.load_session.assert_not_called()
        return
    assert await client.open("/workspace", "saved") == "saved"
    conn.load_session.assert_awaited_once_with(session_id="saved", cwd="/workspace", mcp_servers=[])
    await client.cancel()
    await client.session_update("saved", Mock())
    await client.request_permission("saved", Mock(), [Mock(kind="allow_once")])
    client.mapper.update.assert_not_called()
    client.approval.assert_not_called()


async def test_reject_while_terminal_busy(instance, monkeypatch):
    monkeypatch.setattr(sys, "stdin", Mock(isatty=Mock(return_value=True)))
    instance.approval = LocalApproval()
    instance.journal.claim("r", "t", {"text": "hello"})
    try:
        async with instance.approval.lock:
            task = asyncio.create_task(instance._ask("r", "i", "operation"))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            await instance.handle(dict(type="chat.reject", run_id="r", thread_id="t", item="i"))
            assert not await asyncio.wait_for(task, 0.5)
            assert not instance.approvals
    finally:
        await instance.close()


async def test_failed_approval_write_ends_reader(codex):
    codex.writer.drain.side_effect = BrokenPipeError
    codex.reader.feed_data(b'{"id":1,"method":"item/fileChange/requestApproval","params":{}}\n')
    assert await asyncio.wait_for(codex.terminal, 1) == "unknown"
    assert not codex.approvals
