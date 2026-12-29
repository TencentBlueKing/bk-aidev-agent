"""Step 1 OpenClaw 冷启动/热复用性能优化回归测试：直连 Gateway WS 客户端、快速清锁、50ms 轮询与本地临时目录。"""

import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from acp.schema import (
    AgentMessageChunk,
    AgentThoughtChunk,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
)
from aidev_agent_adapter.runtimes.openclaw import runner as openclaw_runner
from aidev_agent_adapter.runtimes.openclaw.gateway_client import (
    OpenClawGatewayClient,
    direct_gateway_enabled,
    open_gateway_connection,
)
from aidev_agent_adapter.runtimes.openclaw.runner import (
    GATEWAY_POLL_INITIAL_SECONDS,
    OpenClawLauncher,
    fast_recover_stale_gateway_lock,
    wait_for_gateway,
)
from aidev_agent_adapter.services import adapter as adapter_service
from websockets.asyncio.server import serve as ws_serve


async def test_gateway_client_handshake_session_prompt_tools_and_traceparent():
    received_reqs: list[dict] = []
    updates: list[tuple[str, object]] = []

    async def on_update(session_id: str, update) -> None:
        updates.append((session_id, update))

    async def handler(ws):
        await ws.send(json.dumps({"type": "event", "event": "connect.challenge", "payload": {"nonce": "n-1", "ts": 1}}))
        async for raw in ws:
            frame = json.loads(raw)
            received_reqs.append(frame)
            method = frame.get("method")
            req_id = frame["id"]
            if method == "connect":
                assert frame["params"]["auth"]["token"] == "secret-gw-token"
                assert frame["params"]["minProtocol"] == 4
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {"protocol": 4}}))
            elif method == "sessions.create":
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {}}))
            elif method == "sessions.resolve":
                key = frame["params"]["key"]
                ok_payload = {"key": key} if "existing" in key else {}
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": ok_payload}))
            elif method == "chat.send":
                params = frame["params"]
                skey = params["sessionKey"]
                run_id = params["idempotencyKey"]
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {"status": "started"}}))
                # 1. Thinking + partial delta
                await ws.send(
                    json.dumps(
                        {
                            "type": "event",
                            "event": "chat",
                            "payload": {
                                "sessionKey": skey,
                                "runId": run_id,
                                "state": "delta",
                                "message": {
                                    "role": "assistant",
                                    "content": [
                                        {"type": "thinking", "thinking": "plan"},
                                        {"type": "text", "text": "Hel"},
                                    ],
                                },
                            },
                        }
                    )
                )
                # 2. Tool start & result
                await ws.send(
                    json.dumps(
                        {
                            "type": "event",
                            "event": "agent",
                            "payload": {
                                "sessionKey": skey,
                                "runId": run_id,
                                "stream": "tool",
                                "data": {
                                    "phase": "start",
                                    "toolCallId": "tc-1",
                                    "name": "bash",
                                    "args": {"cmd": "pwd"},
                                },
                            },
                        }
                    )
                )
                await ws.send(
                    json.dumps(
                        {
                            "type": "event",
                            "event": "agent",
                            "payload": {
                                "sessionKey": skey,
                                "runId": run_id,
                                "stream": "tool",
                                "data": {
                                    "phase": "result",
                                    "toolCallId": "tc-1",
                                    "isError": False,
                                    "result": {"text": "/app/workspace"},
                                },
                            },
                        }
                    )
                )
                # 3. Approval request -> should be auto-denied
                await ws.send(
                    json.dumps(
                        {
                            "type": "event",
                            "event": "exec.approval.requested",
                            "payload": {"id": "appr-1"},
                        }
                    )
                )
                # 4. Final text
                await ws.send(
                    json.dumps(
                        {
                            "type": "event",
                            "event": "chat",
                            "payload": {
                                "sessionKey": skey,
                                "runId": run_id,
                                "state": "final",
                                "message": {
                                    "role": "assistant",
                                    "content": [
                                        {"type": "thinking", "thinking": "plan"},
                                        {"type": "text", "text": "Hello world"},
                                    ],
                                },
                            },
                        }
                    )
                )
            elif method == "exec.approval.resolve":
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {}}))

    async with ws_serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with open_gateway_connection(port=port, token="secret-gw-token", on_update=on_update) as (client, handle):
            assert handle.returncode is None
            sess = await client.new_session(cwd="/app/workspace", mcp_servers=[])
            resp = await client.prompt(
                session_id=sess.session_id,
                prompt=[TextContentBlock(type="text", text="say hello")],
                traceparent="00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
            )
            assert resp.stop_reason == "end_turn"

            # Verify load_session with requireExisting
            await client.load_session(
                session_id="existing-1",
                cwd="/app/workspace",
                mcp_servers=[],
                _meta={"sessionKey": "acp-bridge:existing-1", "requireExisting": True},
            )
            with pytest.raises(RuntimeError, match="Session key not found"):
                await client.load_session(
                    session_id="missing-1",
                    cwd="/app/workspace",
                    mcp_servers=[],
                    _meta={"sessionKey": "acp-bridge:missing-1", "requireExisting": True},
                )
            await asyncio.sleep(0.05)

    chat_reqs = [req for req in received_reqs if req["method"] == "chat.send"]
    assert len(chat_reqs) == 1
    assert chat_reqs[0]["traceparent"] == "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    assert "[Working directory: /app/workspace]" in chat_reqs[0]["params"]["message"]

    approval_reqs = [req for req in received_reqs if req["method"] == "exec.approval.resolve"]
    assert approval_reqs and approval_reqs[0]["params"] == {"id": "appr-1", "decision": "deny"}

    kinds = [type(u) for _, u in updates]
    assert AgentThoughtChunk in kinds
    assert ToolCallStart in kinds
    assert ToolCallProgress in kinds
    text_chunks = [u.content.text for _, u in updates if isinstance(u, AgentMessageChunk)]
    assert "".join(text_chunks) == "Hello world"


async def test_gateway_client_reconciles_canonical_session_key():
    """Real OpenClaw Gateway canonicalizes acp-bridge:<id> -> agent:main:acp-bridge:<id> on chat/agent events."""
    seen_chat_keys: list[str] = []
    texts: list[str] = []

    async def on_update(_sid: str, update) -> None:
        if isinstance(update, AgentMessageChunk):
            texts.append(update.content.text)

    async def handler(ws):
        await ws.send(json.dumps({"type": "event", "event": "connect.challenge", "payload": {"nonce": "n-canon"}}))
        async for raw in ws:
            frame = json.loads(raw)
            method = frame.get("method")
            req_id = frame["id"]
            if method == "connect":
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {"protocol": 4}}))
            elif method == "sessions.create":
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {}}))
            elif method == "chat.send":
                skey = frame["params"]["sessionKey"]
                seen_chat_keys.append(skey)
                canonical = skey if skey.startswith("agent:main:") else f"agent:main:{skey}"
                run_id = frame["params"]["idempotencyKey"]
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {"status": "started"}}))
                await ws.send(
                    json.dumps(
                        {
                            "type": "event",
                            "event": "chat",
                            "payload": {
                                "sessionKey": canonical,
                                "runId": run_id,
                                "state": "final",
                                "message": {"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
                            },
                        }
                    )
                )

    async with ws_serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with open_gateway_connection(
            port=port,
            token="secret-gw-token",
            on_update=on_update,
        ) as (client, _):
            sess = await client.new_session(cwd="/app/workspace", mcp_servers=[])
            resp1 = await client.prompt(session_id=sess.session_id, prompt=[TextContentBlock(type="text", text="t1")])
            assert resp1.stop_reason == "end_turn"
            resp2 = await client.prompt(session_id=sess.session_id, prompt=[TextContentBlock(type="text", text="t2")])
            assert resp2.stop_reason == "end_turn"

    assert texts == ["ok", "ok"]
    assert seen_chat_keys[0].startswith("acp-bridge:")
    assert seen_chat_keys[1] == f"agent:main:{seen_chat_keys[0]}"


async def test_gateway_client_skips_session_create_by_default_and_resolves_canonical_on_load():
    methods: list[tuple[str, dict]] = []

    async def on_update(_sid: str, _u) -> None:
        return None

    async def handler(ws):
        await ws.send(json.dumps({"type": "event", "event": "connect.challenge", "payload": {"nonce": "n-skip"}}))
        async for raw in ws:
            frame = json.loads(raw)
            method = frame.get("method")
            req_id = frame["id"]
            methods.append((method, frame.get("params") or {}))
            if method == "connect":
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {"protocol": 4}}))
            elif method == "sessions.resolve":
                key = frame["params"]["key"]
                payload = {"key": key} if key.startswith("agent:main:acp-bridge:resumed") else {}
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": payload}))

    async with ws_serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with open_gateway_connection(port=port, token="secret-gw-token", on_update=on_update) as (client, _):
            sess = await client.new_session(cwd="/app/workspace", mcp_servers=[])
            assert sess.session_id
            await client.load_session(
                session_id="resumed-1",
                cwd="/app/workspace",
                mcp_servers=[],
                _meta={"sessionKey": "acp-bridge:resumed-1", "requireExisting": True},
            )

    assert all(m != "sessions.create" for m, _ in methods)
    resolve_keys = [p["key"] for m, p in methods if m == "sessions.resolve"]
    assert resolve_keys == ["acp-bridge:resumed-1", "agent:main:acp-bridge:resumed-1"]


async def test_gateway_client_cancel_sends_chat_abort():
    aborted: list[dict] = []

    async def on_update(_sid: str, _u) -> None:
        return None

    async def handler(ws):
        await ws.send(json.dumps({"type": "event", "event": "connect.challenge", "payload": {"nonce": "n-2"}}))
        async for raw in ws:
            frame = json.loads(raw)
            method = frame.get("method")
            req_id = frame["id"]
            if method in {"connect", "sessions.create"}:
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {}}))
            elif method == "chat.send":
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {"status": "started"}}))
            elif method == "chat.abort":
                aborted.append(frame["params"])
                await ws.send(
                    json.dumps(
                        {
                            "type": "res",
                            "id": req_id,
                            "ok": True,
                            "payload": {"aborted": True, "runIds": [frame["params"]["runId"]]},
                        }
                    )
                )

    async with ws_serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        client = OpenClawGatewayClient(url=f"ws://127.0.0.1:{port}", token="tok", on_update=on_update)
        await client.connect()
        try:
            sess = await client.new_session(cwd="/app/workspace", mcp_servers=[])
            task = asyncio.create_task(
                client.prompt(session_id=sess.session_id, prompt=[TextContentBlock(type="text", text="hang")])
            )
            await asyncio.sleep(0.05)
            await client.cancel(session_id=sess.session_id)
            resp = await task
            assert resp.stop_reason == "cancelled"
        finally:
            await client.close()

    assert len(aborted) == 1
    assert aborted[0]["sessionKey"].startswith("acp-bridge:")


def test_fast_recover_stale_gateway_lock_cleans_files_and_sqlite_lease(tmp_path: Path):
    state_dir = tmp_path / "state"
    lock_dir = state_dir / "tmp" / "openclaw-1000"
    lock_dir.mkdir(parents=True)
    assert fast_recover_stale_gateway_lock(state_dir, engine_uid=1000) == "clean_start"

    # Plant stale sidecars + SQLite state_leases
    (lock_dir / "gateway.state.lock").write_text("stale", encoding="utf-8")
    (lock_dir / "state.deadbeef01234567.lock").write_text("stale", encoding="utf-8")
    (lock_dir / "keep-other.txt").write_text("keep", encoding="utf-8")
    db_dir = state_dir / "state"
    db_dir.mkdir(parents=True)
    db_path = db_dir / "openclaw.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE state_leases (scope TEXT, lease_key TEXT, owner TEXT)")
    conn.execute("INSERT INTO state_leases VALUES ('gateway-owner', 'global', 'old-pod')")
    conn.execute("INSERT INTO state_leases VALUES ('other', 'keep', 'someone')")
    conn.commit()
    conn.close()

    assert fast_recover_stale_gateway_lock(state_dir, engine_uid=1000) == "recovered_fast"
    assert not (lock_dir / "gateway.state.lock").exists()
    assert not (lock_dir / "state.deadbeef01234567.lock").exists()
    assert (lock_dir / "keep-other.txt").exists()

    conn = sqlite3.connect(str(db_path))
    remaining = conn.execute("SELECT scope, lease_key FROM state_leases").fetchall()
    conn.close()
    assert remaining == [("other", "keep")]


async def test_wait_for_gateway_uses_fast_initial_backoff(monkeypatch):
    sleeps: list[float] = []
    responses = iter([503, 503, 200])

    async def fake_get(self, url):
        return httpx.Response(next(responses))

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    monkeypatch.setattr(openclaw_runner.asyncio, "sleep", fake_sleep)
    await wait_for_gateway(SimpleNamespace(returncode=None))
    assert sleeps[0] == pytest.approx(GATEWAY_POLL_INITIAL_SECONDS)
    assert sleeps[1] > sleeps[0]


def test_prepare_environment_routes_tmp_and_cache_to_local_root(tmp_path: Path):
    settings = SimpleNamespace(
        root=tmp_path,
        mounted_storage=False,
        ephemeral_state=False,
        engine_env={},
        command=None,
    )
    OpenClawLauncher().prepare_environment(settings, "/usr/local/bin/openclaw")
    assert Path(settings.engine_env["TMPDIR"]).parent == tmp_path
    assert Path(settings.engine_env["XDG_CACHE_HOME"]).parent == tmp_path
    assert direct_gateway_enabled(settings, settings.engine_env) is True

    settings.command = ["python3", "fake_acp.py"]
    assert direct_gateway_enabled(settings, settings.engine_env) is False


@pytest.mark.parametrize("failure", ["error", "aborted", "timeout", "ack_error", "ack_timeout", 1000, 1001])
async def test_gateway_terminal_failure_and_next_turn(adapter, failure):
    """收到明确错误仍可续聊，远端正常关连接时不能复用死连接。"""
    requests = []

    async def handler(ws):
        await ws.send(json.dumps({"type": "event", "event": "connect.challenge", "payload": {"nonce": "n"}}))
        async for raw in ws:
            req = json.loads(raw)
            reply = {"type": "res", "id": req["id"], "ok": True, "payload": {}}
            if req["method"] != "chat.send":
                await ws.send(json.dumps(reply))
                continue
            requests.append(req["params"]["sessionKey"])
            first = len(requests) == 1
            ack_failure = first and failure in ("ack_error", "ack_timeout")
            reply["payload"]["status"] = failure.removeprefix("ack_") if ack_failure else "started"
            await ws.send(json.dumps(reply))
            if first and isinstance(failure, int):
                await ws.close(code=failure)
                return
            if ack_failure:
                continue
            payload = {
                "sessionKey": requests[-1],
                "runId": req["params"]["idempotencyKey"],
                "state": failure if first else "final",
            }
            if first:
                payload["errorMessage"] = "private upstream detail"
            await ws.send(json.dumps({"type": "event", "event": "chat", "payload": payload}))

    async with ws_serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        adapter.settings.native_config = {"gateway": {"port": port}}
        adapter.settings.command = None
        adapter.settings.engine_env["OPENCLAW_GATEWAY_TOKEN"] = "test-token"
        await adapter.submit("r1", "t1", "hello")
        async with asyncio.timeout(2):
            events = [item async for item in adapter.events("r1")]
        assert [item["event"]["type"] for item in events] == ["RUN_STARTED", "RUN_ERROR"]
        assert "private upstream detail" not in json.dumps(events)
        assert adapter.journal.replay("r1") == events
        client = adapter._connection
        assert not client._pending_turns and not client._pending_reqs
        disconnected = isinstance(failure, int)
        if disconnected:
            assert client.process_handle.returncode == 1
        else:
            assert events[-1]["event"]["code"] == "ENGINE_EXECUTION_FAILED"
        await adapter.submit("r2", "t2" if disconnected else "t1", "again")
        followup = [item async for item in adapter.events("r2")]
        assert followup[-1]["event"]["type"] == "RUN_FINISHED"
        assert (adapter._connection is not client) == disconnected
        assert len(requests) == 2
        if not disconnected:
            assert requests[0] == requests[1]
        await adapter.close()


@pytest.mark.parametrize(
    ("prompt", "provider", "endpoint", "expected"),
    [
        ("hi", "aidev", "", "relay"),
        ("hi", "", "", None),
        (None, "", "", "relay"),
        ("hi", "aidev", "http://localhost:4318", "direct"),
    ],
)
def test_openclaw_telemetry_modes(monkeypatch, prompt, provider, endpoint, expected):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    if endpoint:
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", endpoint)
    monkeypatch.setattr(openclaw_runner, "configure_relay_otel", lambda app_code: "relay")
    monkeypatch.setattr(openclaw_runner, "configure_otel", lambda *_: "direct")
    settings = SimpleNamespace(openclaw_model_provider=provider, agent_app_code="demo")
    assert OpenClawLauncher().configure_telemetry(settings, prompt) == expected


@pytest.mark.parametrize(
    "mode",
    [
        "cancel",
        "confirmed",
        "timeout",
        "event",
        "wrong_run",
        "missing_ids",
        "before_ack",
        "invalid_events",
        "late_event",
    ],
)
async def test_adapter_openclaw_cancel_and_timeout_send_chat_abort(adapter, mode, monkeypatch):
    """OPT-06: 主动取消与 prompt_timeout 超时路径都必须向 OpenClaw Gateway 发送 chat.abort。"""
    sent_turns: list[tuple[str, str]] = []
    aborted: list[dict] = []
    turn_started = asyncio.Event()

    async def handler(ws):
        await ws.send(json.dumps({"type": "event", "event": "connect.challenge", "payload": {"nonce": "n-abort"}}))
        async for raw in ws:
            req = json.loads(raw)
            method = req.get("method")
            req_id = req["id"]
            if method in {"connect", "sessions.create"}:
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {}}))
            elif method == "chat.send":
                params = req["params"]
                sent_turns.append((params["sessionKey"], params["idempotencyKey"]))
                if mode == "before_ack":
                    turn_started.set()
                    continue
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {"status": "started"}}))
                turn_started.set()
            elif method == "chat.abort":
                aborted.append(req["params"])
                if mode == "invalid_events":
                    for invalid in (None, "", 42, True, ["old"], {"id": "old"}, "old"):
                        event = {"sessionKey": req["params"]["sessionKey"], "state": "aborted"}
                        if invalid is not None:
                            event["runId"] = invalid
                        await ws.send(json.dumps({"type": "event", "event": "chat", "payload": event}))
                if mode == "late_event":
                    await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {"aborted": False}}))
                    await asyncio.sleep(0.05)
                if mode in {"event", "late_event"}:
                    await ws.send(
                        json.dumps({"type": "event", "event": "chat", "payload": {**req["params"], "state": "aborted"}})
                    )
                    continue
                if mode == "confirmed":
                    await asyncio.sleep(2.1)
                payload = {}
                if mode in {"confirmed", "before_ack"}:
                    payload = {"aborted": True, "runIds": [req["params"]["runId"]]}
                elif mode == "missing_ids":
                    payload = {"aborted": True}
                elif mode == "wrong_run":
                    payload = {"aborted": True, "runIds": ["old"]}
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": payload}))

    async with ws_serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        adapter.settings.native_config = {"gateway": {"port": port}}
        adapter.settings.command = None
        adapter.settings.engine_env["OPENCLAW_GATEWAY_TOKEN"] = "test-token"
        if mode == "timeout":
            adapter.settings.prompt_timeout = 0.2

        if mode in {"wrong_run", "cancel", "missing_ids", "invalid_events"}:
            monkeypatch.setattr(adapter_service, "_USER_CANCEL_GRACE", 0.15)
        await adapter.submit("r-abort", "t-abort", "hang forever")
        await asyncio.wait_for(turn_started.wait(), timeout=2.0)
        if mode != "timeout":
            await asyncio.wait_for(adapter.cancel("r-abort"), 4)

        async with asyncio.timeout(3.0):
            events = [item async for item in adapter.events("r-abort")]

        assert events[-1]["event"]["type"] == "RUN_ERROR"
        assert events[-1]["event"]["code"] == (
            "CANCELLED" if mode in {"confirmed", "event", "before_ack", "late_event"} else "EXECUTION_UNKNOWN"
        )
        assert len(sent_turns) == 1
        assert len(aborted) == 1
        assert aborted[0] == {"sessionKey": sent_turns[0][0], "runId": sent_turns[0][1]}
        assert not adapter._connection._pending_turns
        await adapter.close()


async def test_gateway_client_direct_prompt_task_cancel_sends_chat_abort_once():
    """OPT-06: 直接取消 OpenClawGatewayClient.prompt() Task 时也可靠发送一次 chat.abort。"""
    aborted: list[dict] = []
    started = asyncio.Event()

    async def on_update(_sid: str, _u) -> None:
        return None

    async def handler(ws):
        await ws.send(json.dumps({"type": "event", "event": "connect.challenge", "payload": {"nonce": "n-direct"}}))
        async for raw in ws:
            frame = json.loads(raw)
            method = frame.get("method")
            req_id = frame["id"]
            if method in {"connect", "sessions.create"}:
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {}}))
            elif method == "chat.send":
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {"status": "started"}}))
                started.set()
            elif method == "chat.abort":
                aborted.append(frame["params"])
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {}}))

    async with ws_serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        client = OpenClawGatewayClient(url=f"ws://127.0.0.1:{port}", token="tok", on_update=on_update)
        await client.connect()
        try:
            sess = await client.new_session(cwd="/app/workspace", mcp_servers=[])
            task = asyncio.create_task(
                client.prompt(session_id=sess.session_id, prompt=[TextContentBlock(type="text", text="hang")])
            )
            await asyncio.wait_for(started.wait(), timeout=2.0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not client._pending_turns
        finally:
            await client.close()

    assert len(aborted) == 1
    assert aborted[0]["sessionKey"].startswith("acp-bridge:")


async def test_gateway_client_chat_send_ack_timeout_sends_abort_once_even_after_outer_cancel(monkeypatch):
    """P1-3: chat.send 等待 ACK 抛出 TimeoutError 时须在清理 pending 前补发一次 chat.abort，且后续外层 cancel 不重复发。"""
    sent_turns: list[tuple[str, str]] = []
    aborted: list[dict] = []

    async def on_update(_sid: str, _u) -> None:
        return None

    async def handler(ws):
        await ws.send(json.dumps({"type": "event", "event": "connect.challenge", "payload": {"nonce": "n-ack-to"}}))
        async for raw in ws:
            frame = json.loads(raw)
            method = frame.get("method")
            req_id = frame["id"]
            if method in {"connect", "sessions.create"}:
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {}}))
            elif method == "chat.send":
                params = frame["params"]
                sent_turns.append((params["sessionKey"], params["idempotencyKey"]))
                # 故意不回 ACK，模拟上游已接收但 ACK 超时
            elif method == "chat.abort":
                aborted.append(frame["params"])
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {}}))

    async with ws_serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        client = OpenClawGatewayClient(url=f"ws://127.0.0.1:{port}", token="tok", on_update=on_update)
        await client.connect()
        orig_request = client._request

        async def request_with_short_chat_send_timeout(method, params, *, traceparent=None, timeout=10.0):
            if method == "chat.send":
                timeout = 0.05
            return await orig_request(method, params, traceparent=traceparent, timeout=timeout)

        monkeypatch.setattr(client, "_request", request_with_short_chat_send_timeout)
        try:
            sess = await client.new_session(cwd="/app/workspace", mcp_servers=[])
            with pytest.raises(TimeoutError):
                await client.prompt(session_id=sess.session_id, prompt=[TextContentBlock(type="text", text="no-ack")])
            assert not client._pending_turns
            # 外层再补调 cancel / 重复 cancel，不应重复发送 chat.abort
            await client.cancel(session_id=sess.session_id)
            await client.cancel(session_id=sess.session_id)
        finally:
            await client.close()

    assert len(sent_turns) == 1
    assert aborted == [{"sessionKey": sent_turns[0][0], "runId": sent_turns[0][1]}]


async def test_gateway_client_outer_timeout_and_repeated_cancel_send_abort_once():
    """P1-3: 外层 wait_for 超时与重复 cancel 均沿用原 sessionKey/runId，且每轮仅发送一次 chat.abort。"""
    sent_turns: list[tuple[str, str]] = []
    aborted: list[dict] = []
    started = asyncio.Event()

    async def on_update(_sid: str, _u) -> None:
        return None

    async def handler(ws):
        await ws.send(json.dumps({"type": "event", "event": "connect.challenge", "payload": {"nonce": "n-outer-to"}}))
        async for raw in ws:
            frame = json.loads(raw)
            method = frame.get("method")
            req_id = frame["id"]
            if method in {"connect", "sessions.create"}:
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {}}))
            elif method == "chat.send":
                params = frame["params"]
                sent_turns.append((params["sessionKey"], params["idempotencyKey"]))
                await ws.send(json.dumps({"type": "res", "id": req_id, "ok": True, "payload": {"status": "started"}}))
                started.set()
            elif method == "chat.abort":
                aborted.append(frame["params"])
                await ws.send(
                    json.dumps(
                        {
                            "type": "res",
                            "id": req_id,
                            "ok": True,
                            "payload": {"aborted": True, "runIds": [frame["params"]["runId"]]},
                        }
                    )
                )

    async with ws_serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        client = OpenClawGatewayClient(url=f"ws://127.0.0.1:{port}", token="tok", on_update=on_update)
        await client.connect()
        try:
            sess = await client.new_session(cwd="/app/workspace", mcp_servers=[])
            # 1. 外层 asyncio.wait_for 超时
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(
                    client.prompt(session_id=sess.session_id, prompt=[TextContentBlock(type="text", text="slow")]),
                    timeout=0.05,
                )
            await client.cancel(session_id=sess.session_id)

            # 2. 主动连续重复 cancel
            started.clear()
            task = asyncio.create_task(
                client.prompt(session_id=sess.session_id, prompt=[TextContentBlock(type="text", text="hang-2")])
            )
            await asyncio.wait_for(started.wait(), timeout=2.0)
            await asyncio.gather(
                client.cancel(session_id=sess.session_id),
                client.cancel(session_id=sess.session_id),
            )
            resp = await task
            assert resp.stop_reason == "cancelled"
        finally:
            await client.close()

    assert len(sent_turns) == 2
    assert aborted == [
        {"sessionKey": sent_turns[0][0], "runId": sent_turns[0][1]},
        {"sessionKey": sent_turns[1][0], "runId": sent_turns[1][1]},
    ]
