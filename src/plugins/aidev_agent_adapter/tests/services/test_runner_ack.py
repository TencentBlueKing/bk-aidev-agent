"""在同一个 Runner 连接上验证突发事件和慢消费者隔离。"""

import asyncio
import json
from types import SimpleNamespace

import pytest
from aidev_agent_adapter.services import runner


class Socket:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()

    def push(self, kind, session="slow", run="r", epoch=1, **kwargs):
        self.incoming.put_nowait(json.dumps(dict(type=kind, epoch=epoch, session_code=session, run_id=run, **kwargs)))

    async def recv(self):
        return await self.incoming.get()

    async def send(self, msg):
        await self.outgoing.put(json.loads(msg))


async def events(run, after):
    total = 600 if run == "r" else 1
    for seq in range(after + 1, total + 1):
        yield {"sequence": seq, "event": {"type": "CUSTOM" if seq < total else "RUN_FINISHED"}}


async def start(ws):
    journal = SimpleNamespace(belongs_to=lambda *_: True)
    adapter = SimpleNamespace(events=events, journal=journal)
    return asyncio.create_task(runner._serve_multiplexed_runner(adapter, ws, 1, relay=False))


async def stop(task):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_burst_ack_is_cumulative_and_isolated_on_resume():
    ws = Socket()
    task = await start(ws)
    try:
        async with asyncio.timeout(5):
            ws.push("chat.resume", after=100)
            for i in range(101, 165):
                assert (await ws.outgoing.get())["sequence"] == i
            ws.push("event.ack", epoch=0, sequence=164)
            ws.push("event.ack", session="other", sequence=164)
            ws.push("event.ack", run="other", sequence=164)
            for seq in (True, 0, 100, 165, "invalid"):
                ws.push("event.ack", sequence=seq)
            ws.push("chat.resume", session="fast", run="f")
            assert (await ws.outgoing.get())["session_code"] == "fast"
            # 每次确认一个窗口，包含重复 ACK。所有帧和唯一终态都要按序交付。
            for n in range(164, 600, 64):
                assert ws.outgoing.empty()
                ws.push("event.ack", sequence=n)
                ws.push("event.ack", sequence=n)
                for i in range(n + 1, min(600, n + 64) + 1):
                    frame = await ws.outgoing.get()
                    assert frame["sequence"] == i
                    assert (frame["event"]["type"] == "RUN_FINISHED") == (i == 600)
    finally:
        await stop(task)


@pytest.mark.asyncio
async def test_lost_ack_does_not_hold_sender_forever(monkeypatch):
    monkeypatch.setattr(runner, "EVENT_ACK_TIMEOUT", 0.05)
    ws = Socket()
    task = await start(ws)
    try:
        async with asyncio.timeout(2):
            ws.push("chat.resume")
            for i in range(1, 65):
                assert (await ws.outgoing.get())["sequence"] == i
            error = await ws.outgoing.get()
            assert (error["type"], error["error"]) == ("session.error", "DeliveryTimeout")
    finally:
        await stop(task)
