"""二阶段减依赖回归测试：容器本地 Journal、session.bound 双向透传、跨沙箱续聊与 OpenCode 配置解耦。"""

import asyncio
import json
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.protocols import models as models_mod
from aidev_agent_adapter.protocols.models import Settings
from aidev_agent_adapter.runtimes.opencode.acp import OpenCodeACP
from aidev_agent_adapter.runtimes.pi.adapter import PiAdapter
from aidev_agent_adapter.services import adapter as adapter_mod
from aidev_agent_adapter.services import runner as runner_mod
from aidev_agent_adapter.services.adapter import Adapter
from aidev_agent_adapter.services.config_sync import Snapshot
from aidev_agent_adapter.services.runner import _serve_multiplexed_runner


def _persistent_settings(tmp_path: Path, name: str, engine: EngineType) -> Settings:
    return Settings(
        endpoint="https://platform.example",
        agent_code="demo-agent",
        agent_app_code="demo-app",
        tenant_id="default",
        version="1.0.0",
        engine=engine,
        config_source="agent_info",
        mounted_storage=True,
        ephemeral_state=False,
        access_token="tok-1",
        root=tmp_path / name,
    )


def test_persistent_journal_stays_container_local_and_never_creates_user_volume_adapter_dir(tmp_path, monkeypatch):
    user_vol = tmp_path / "user-vol"
    user_vol.mkdir()
    monkeypatch.setattr(models_mod, "USER_VOLUME", user_vol)

    settings = _persistent_settings(tmp_path, "sandbox-local", EngineType.OPENCLAW)
    assert settings.persistent_sessions is True
    assert settings.journal_path == settings.root / "journal"
    assert not settings.journal_path.is_relative_to(user_vol)

    snap = Snapshot(path=tmp_path / "snap", revision="rev-1", engine=EngineType.OPENCLAW)
    adapter = Adapter(settings, snap)
    try:
        assert (settings.root / "journal" / "events.sqlite3").is_file()
        assert not (user_vol / ".aidev-adapter").exists()
    finally:
        adapter.journal.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("drop_first", [False, True])
async def test_acp_adapter_emits_session_bound_and_resumes_across_fresh_container_root(
    tmp_path, monkeypatch, drop_first
):
    user_vol = tmp_path / "user-vol"
    session_vol = tmp_path / "session-vol"
    project_ws = tmp_path / "workspace"
    for directory in (user_vol, session_vol, project_ws):
        directory.mkdir()
    monkeypatch.setattr(models_mod, "USER_VOLUME", user_vol)
    monkeypatch.setattr(adapter_mod, "SESSION_VOLUME", session_vol)
    monkeypatch.setattr(adapter_mod, "PROJECT_WORKSPACE", project_ws)

    snap = Snapshot(path=tmp_path / "snap", revision="rev-1", engine=EngineType.HERMES)
    snap.path.mkdir(parents=True, exist_ok=True)
    bound_events: list[tuple[str, str, str]] = []
    call_order: list[str] = []

    class FakeACPConnection:
        def __init__(self) -> None:
            self.new_calls = 0
            self.loaded_sessions: list[str] = []

        async def new_session(self, **_kwargs):
            self.new_calls += 1
            return SimpleNamespace(session_id="acp-remote-42")

        async def load_session(self, *, session_id: str, **_kwargs):
            self.loaded_sessions.append(session_id)

        async def prompt(self, *, session_id: str, **_kwargs):
            call_order.append(f"prompt:{session_id}")
            return SimpleNamespace(stop_reason="end_turn")

        async def cancel(self, **_kwargs):
            return None

    # 1. 沙箱 1：首次建会话，必须在 prompt 之前通过回调发出 session.bound
    conn1 = FakeACPConnection()
    s1 = _persistent_settings(tmp_path, "sandbox-1", EngineType.HERMES)
    async with Adapter(s1, snap) as adapter1:

        async def _on_bound(session_code: str, run_id: str, remote_id: str) -> None:
            if drop_first and not call_order:
                call_order.append("lost")
                raise ConnectionError
            call_order.append(f"bound:{remote_id}")
            bound_events.append((session_code, run_id, remote_id))

        adapter1.set_session_bound_callback(_on_bound)
        adapter1._connection = conn1
        adapter1._process = SimpleNamespace(returncode=None)
        adapter1.__dict__["runtime"] = SimpleNamespace(
            turn=lambda _sid: nullcontext(),
            prompt_metadata=dict,
            observe_update=lambda *_args: None,
        )

        await adapter1.submit("run-1", "sess-01", "hello")
        events1 = [env async for env in adapter1.events("run-1", 0)]
        assert events1[-1]["event"]["type"] == "RUN_FINISHED"
        assert conn1.new_calls == 1
        if drop_first:
            assert not bound_events
            await adapter1.submit("run-1", "sess-01", "hello")
            assert call_order == ["lost", "prompt:acp-remote-42", "bound:acp-remote-42"]
        else:
            assert call_order == ["bound:acp-remote-42", "prompt:acp-remote-42"]
        assert bound_events == [("sess-01", "run-1", "acp-remote-42")]
        assert not (user_vol / ".aidev-adapter").exists()

    # 2. 沙箱 2：全新容器本地 settings.root（不含旧 Journal），依靠 Channel 下发的 remote_session_id 续聊
    conn2 = FakeACPConnection()
    s2 = _persistent_settings(tmp_path, "sandbox-2", EngineType.HERMES)
    async with Adapter(s2, snap) as adapter2:
        adapter2._connection = conn2
        adapter2._process = SimpleNamespace(returncode=None)
        adapter2.__dict__["runtime"] = SimpleNamespace(
            turn=lambda _sid: nullcontext(),
            prompt_metadata=dict,
            observe_update=lambda *_args: None,
        )

        await adapter2.submit(
            "run-2",
            "sess-01",
            "continue",
            require_existing=True,
            remote_session_id=bound_events[-1][2],
        )
        events2 = [env async for env in adapter2.events("run-2", 0)]
        assert events2[-1]["event"]["type"] == "RUN_FINISHED"
        assert conn2.new_calls == 0
        assert conn2.loaded_sessions == ["acp-remote-42"]


@pytest.mark.asyncio
async def test_multiplexed_runner_forwards_session_bound_and_remote_session_id(tmp_path):
    received_submits: list[dict] = []
    sent_frames: list[dict] = []
    done_second = asyncio.Event()

    class FakeAdapter:
        def __init__(self) -> None:
            self.settings = SimpleNamespace(source_revision="")
            self._cb = None
            self._runs: dict[str, list[dict]] = {}
            self.journal = SimpleNamespace(belongs_to=lambda run_id, _sess: run_id in self._runs)

        def set_session_bound_callback(self, cb) -> None:
            self._cb = cb

        async def submit(
            self, run_id, session, text, *, queued_ns=None, require_existing=False, remote_session_id=None
        ):
            received_submits.append(
                {
                    "run_id": run_id,
                    "session": session,
                    "text": text,
                    "require_existing": require_existing,
                    "remote_session_id": remote_session_id,
                }
            )
            if run_id == "run-1" and self._cb is not None:
                await self._cb(session, run_id, "acp-bound-1")
            self._runs[run_id] = [
                {
                    "runId": run_id,
                    "threadId": session,
                    "sequence": 1,
                    "eventId": f"{run_id}:1",
                    "event": {"type": "RUN_FINISHED", "threadId": session, "runId": run_id},
                }
            ]

        async def events(self, run_id, after=0):
            for env in self._runs[run_id]:
                if env["sequence"] > after:
                    yield env

    inbound_queue: asyncio.Queue[str] = asyncio.Queue()

    class FakeSocket:
        async def recv(self) -> str:
            return await inbound_queue.get()

        async def send(self, payload: str) -> None:
            frame = json.loads(payload)
            sent_frames.append(frame)
            if frame.get("type") == "session.event" and frame.get("runId") == "run-2":
                done_second.set()

    adapter = FakeAdapter()
    socket = FakeSocket()
    runner_task = asyncio.create_task(_serve_multiplexed_runner(adapter, socket, epoch=3, relay=False))
    try:
        await inbound_queue.put(
            json.dumps(
                {
                    "type": "chat.submit",
                    "epoch": 3,
                    "session_code": "sess-m1",
                    "run_id": "run-1",
                    "text": "first",
                    "after": 0,
                }
            )
        )
        await inbound_queue.put(
            json.dumps(
                {
                    "type": "chat.submit",
                    "epoch": 3,
                    "session_code": "sess-m2",
                    "run_id": "run-2",
                    "text": "resumed",
                    "require_existing": True,
                    "remote_session_id": "acp-bound-2",
                    "after": 0,
                }
            )
        )
        await asyncio.wait_for(done_second.wait(), timeout=2.0)
    finally:
        runner_task.cancel()
        await asyncio.gather(runner_task, return_exceptions=True)

    bound_frames = [f for f in sent_frames if f.get("type") == "session.bound"]
    assert bound_frames == [
        {
            "type": "session.bound",
            "epoch": 3,
            "session_code": "sess-m1",
            "run_id": "run-1",
            "remote_session_id": "acp-bound-1",
        }
    ]
    bound_idx = sent_frames.index(bound_frames[0])
    finish_idx = next(
        i for i, f in enumerate(sent_frames) if f.get("type") == "session.event" and f.get("runId") == "run-1"
    )
    assert bound_idx < finish_idx
    assert received_submits[0]["remote_session_id"] is None
    assert received_submits[1]["require_existing"] is True
    assert received_submits[1]["remote_session_id"] == "acp-bound-2"


@pytest.mark.asyncio
async def test_pi_adapter_emits_session_bound_and_resumes_across_fresh_container_root(tmp_path, monkeypatch):
    user_vol = tmp_path / "user-vol"
    user_vol.mkdir()
    monkeypatch.setattr(models_mod, "USER_VOLUME", user_vol)

    pi_home = user_vol / "pi-runtime"
    sessions_dir = pi_home / "sessions"
    sessions_dir.mkdir(parents=True)
    session_file = sessions_dir / "pi-session-01.jsonl"
    session_file.write_text("{}\n", encoding="utf-8")

    snap = Snapshot(path=tmp_path / "snap", revision="rev-1", engine=EngineType.PI)
    snap.path.mkdir(parents=True, exist_ok=True)

    # 1. 沙箱 1：新建 Pi session 后触发 session.bound
    bound_calls: list[tuple[str, str, str]] = []
    s1 = _persistent_settings(tmp_path, "pi-sbx-1", EngineType.PI)
    async with PiAdapter(s1, snap) as pi1:
        pi1.set_session_bound_callback(lambda sc, rid, rsid: bound_calls.append((sc, rid, rsid)))
        pi1._pi_home = pi_home

        async def _fake_ensure_1():
            return SimpleNamespace(returncode=None)

        async def _fake_cmd_1(cmd_type: str, **payload):
            if cmd_type == "new_session":
                return {"success": True}
            if cmd_type == "get_state":
                return {"success": True, "data": {"sessionFile": str(session_file)}}
            if cmd_type == "prompt":
                return {"success": True, "data": {"disposition": "handled"}}
            raise AssertionError(f"unexpected command: {cmd_type} {payload}")

        pi1._ensure_connected = _fake_ensure_1
        pi1._send_command = _fake_cmd_1

        await pi1.submit("run-pi-1", "sess-pi-1", "hi pi")
        events1 = [env async for env in pi1.events("run-pi-1", 0)]
        assert events1[-1]["event"]["type"] == "RUN_FINISHED"
        assert bound_calls == [("sess-pi-1", "run-pi-1", str(session_file.resolve()))]
        assert not (user_vol / ".aidev-adapter").exists()

    # 2. 沙箱 2：全新容器本地 root，传入 remote_session_id + require_existing=True 走 switch_session 续聊
    switched_paths: list[str] = []
    s2 = _persistent_settings(tmp_path, "pi-sbx-2", EngineType.PI)
    async with PiAdapter(s2, snap) as pi2:
        pi2._pi_home = pi_home

        async def _fake_ensure_2():
            return SimpleNamespace(returncode=None)

        async def _fake_cmd_2(cmd_type: str, **payload):
            if cmd_type == "switch_session":
                switched_paths.append(payload["sessionPath"])
                return {"success": True, "data": {"cancelled": False}}
            if cmd_type == "prompt":
                return {"success": True, "data": {"disposition": "handled"}}
            raise AssertionError(f"unexpected command: {cmd_type} {payload}")

        pi2._ensure_connected = _fake_ensure_2
        pi2._send_command = _fake_cmd_2

        await pi2.submit(
            "run-pi-2",
            "sess-pi-1",
            "resume pi",
            require_existing=True,
            remote_session_id=str(session_file.resolve()),
        )
        events2 = [env async for env in pi2.events("run-pi-2", 0)]
        assert events2[-1]["event"]["type"] == "RUN_FINISHED"
        assert switched_paths == [str(session_file.resolve())]


@pytest.mark.asyncio
async def test_opencode_acp_keeps_runtime_config_local_and_data_on_user_volume(tmp_path, monkeypatch):
    user_vol = tmp_path / "user-vol"
    user_vol.mkdir()
    monkeypatch.setattr(models_mod, "USER_VOLUME", user_vol)

    settings = _persistent_settings(tmp_path, "oc-sbx", EngineType.OPENCODE)
    snap_dir = tmp_path / "oc-snap"
    snap_dir.mkdir()
    (snap_dir / "opencode.json").write_text(json.dumps({"mcp": {"servers": {}}}), encoding="utf-8")
    snap = Snapshot(path=snap_dir, revision="rev-1", engine=EngineType.OPENCODE)

    captured_env: dict[str, str] = {}

    @asynccontextmanager
    async def _fake_start_acp(env: dict[str, str]):
        captured_env.update(env)
        yield SimpleNamespace(), SimpleNamespace()

    runtime = OpenCodeACP()
    async with runtime.connect(settings, snap, tmp_path, {}, _fake_start_acp):
        pass

    assert Path(captured_env["XDG_CONFIG_HOME"]) == settings.root / "opencode-runtime"
    assert Path(captured_env["OPENCODE_CONFIG"]) == settings.root / "opencode-runtime" / "opencode.json"
    assert Path(captured_env["XDG_DATA_HOME"]) == user_vol / "data"
    assert not (user_vol / "opencode-runtime").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["chat.resume", "chat.submit"])
async def test_runner_rebinds_before_terminal_after_reconnect_and_lost_ack(monkeypatch, kind):
    monkeypatch.setattr(runner_mod, "BIND_ACK_TIMEOUT", 0.02)
    received = asyncio.Queue()
    sent = []
    done = asyncio.Event()
    ids = {"epoch": 7, "session_code": "session", "run_id": "run"}

    class AdapterStub:
        journal = SimpleNamespace(belongs_to=lambda *_: True, remote_session=lambda _: "remote")

        async def submit(self, *args, **kwargs):
            pass

        async def events(self, *_):
            yield {"runId": "run", "event": {"type": "RUN_FINISHED"}}

    async def send(payload):
        frame = json.loads(payload)
        sent.append(frame["type"])
        if frame["type"] == "session.bound":
            # 第一次只收到旧代次回执。第二次模拟成功落库后的有效回执。
            ack = {**ids, "type": "session.bound.ack", "remote_session_id": "remote"}
            if len(sent) == 1:
                ack["epoch"] -= 1
            await received.put(json.dumps(ack))
        elif frame["type"] == "session.event":
            done.set()

    socket = SimpleNamespace(recv=received.get, send=send)
    await received.put(json.dumps({**ids, "type": kind, "text": "sample"}))
    task = asyncio.create_task(
        _serve_multiplexed_runner(AdapterStub(), socket, 7, relay=False, session_binding_ack=True)
    )
    try:
        await asyncio.wait_for(done.wait(), 2)
        assert sent == ["session.bound", "session.bound", "session.event"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
