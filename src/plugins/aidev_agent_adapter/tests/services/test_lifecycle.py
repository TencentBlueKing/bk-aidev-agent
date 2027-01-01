import asyncio
import hashlib
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from zipfile import ZipFile

import pytest
from aidev_agent_adapter.runtimes import registry
from aidev_agent_adapter.services import lifecycle as lc
from aidev_agent_adapter.services import runner
from aidev_agent_adapter.services.adapter_archive import STARTUP
from aidev_agent_adapter.services.session_manager import SessionManager


@pytest.mark.parametrize(
    "elapsed,immediate,busy,expected",
    [(599, False, False, False), (600, False, False, True), (0, True, False, True), (700, True, True, False)],
)
def test_window(elapsed, immediate, busy, expected):
    control = lc.Lifecycle(1, SimpleNamespace(can_reuse_configuration=lambda: not busy))
    control.candidate = {"immediate": immediate}
    assert control.due(control.idle + elapsed) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["busy", "lost", "installed", "race"])
async def test_local_switch_only_after_drain(tmp_path, monkeypatch, outcome):
    monkeypatch.setenv("SANDBOX_ID", "7")
    monkeypatch.setattr(lc, "ROOT", tmp_path)
    monkeypatch.setattr(lc, "download", Mock())
    adapter = Mock()
    adapter.last_finished_at = 0
    writer = AsyncMock()
    control = lc.Lifecycle(5, adapter)
    await control.prepare(dict(version="2.0.0", sha256="a" * 64, immediate=True))
    await control.tick(writer)
    path = tmp_path / ".upgrade.json"
    assert not path.exists()
    assert writer.send_control.await_args.args == ("adapter.updating",)
    op = writer.send_control.await_args.kwargs["operation"]
    assert not control.drained(dict(operation="other", drained=True))
    if outcome == "race":
        adapter.can_reuse_configuration.return_value = False
        assert not control.drained(dict(operation=op, drained=True))
        control.sent_at -= 31
        assert not await control.tick(writer)
        adapter.can_reuse_configuration.return_value = True
        with pytest.raises(ConnectionError):
            await control.tick(writer)
    elif outcome == "installed":
        assert control.drained(dict(operation=op, drained=True))
        receipt = json.loads(path.read_bytes())
        assert receipt["phase"] == "preparing" and receipt["claims"]["operation"] == op
        return
    elif outcome == "busy":
        assert not control.drained(dict(operation=op, drained=False))
    assert not path.exists()


def test_lost_confirmation_retains_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "ROOT", tmp_path)
    monkeypatch.setenv("AIDEV_ADAPTER_SUPERVISED", "1")
    monkeypatch.setattr(lc, "engine_identity", lambda: True)
    (tmp_path / "bundle").mkdir()
    receipt = tmp_path / ".upgrade.json"
    lc.atomic(receipt, dict(phase="attempted", claims=dict(operation="op", source="1.0.0", target="1.1.0")))
    with pytest.raises(ValueError):
        lc.confirm({"epoch": 3}, None)
    assert receipt.exists()
    assert json.loads(receipt.read_bytes())["phase"] == "attempted"


def test_confirm_cleans_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "ROOT", tmp_path)
    monkeypatch.setenv("AIDEV_ADAPTER_SUPERVISED", "1")
    monkeypatch.setattr(lc, "engine_identity", lambda: True)
    (tmp_path / "bundle").mkdir()
    receipt = tmp_path / ".upgrade.json"
    lc.atomic(receipt, dict(phase="attempted", claims=dict(operation="op", source="1.0.0", target="1.1.0")))
    lc.confirm({"epoch": 3, "confirmed": "op"}, SimpleNamespace(source_revision=""))
    assert lc.registration()["running_epoch"] == 3
    assert lc.waiting_trial() == {"running": {"epoch": 3, "version": lc.CURRENT_VERSION}}


def test_trial_revision_only_applies_to_candidate(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "ROOT", tmp_path)
    (tmp_path / "bundle").mkdir()
    lc.atomic(tmp_path / ".revision", dict(version="v2", generation=2, source_revision="old"))
    release = dict(agent_version="v3", generation=3, revision="new")
    receipt = tmp_path / ".upgrade.json"
    lc.atomic(receipt, dict(phase="attempted", claims={"publication": release}))
    assert lc.restore_profile({}) == dict(version="v3", source_revision="new", generation=3)
    lc.atomic(receipt, dict(phase="restored", claims={"publication": release}))
    assert lc.restore_profile({})["version"] == "v2"


@pytest.mark.asyncio
async def test_refresh_survives_lost_drain_ack(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(lc, "time", SimpleNamespace(monotonic=lambda: now[0]))
    writer = SimpleNamespace(send_control=AsyncMock())
    control = lc.Lifecycle(1, SimpleNamespace(can_reuse_configuration=lambda: True))
    assert await control.tick(writer)
    control.candidate = {"version": "1.0.1", "sha256": "a" * 64, "immediate": True}
    now[0] = 1
    assert not await control.tick(writer)
    now[0] = 61
    with pytest.raises(ConnectionError):
        await control.tick(writer)
    assert writer.send_control.await_count == 1


def test_revision_saved_before_receipt_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "ROOT", tmp_path)
    monkeypatch.setenv("AIDEV_ADAPTER_SUPERVISED", "1")
    monkeypatch.setattr(lc, "engine_identity", lambda: True)
    (tmp_path / "bundle").mkdir()
    receipt = tmp_path / ".upgrade.json"
    lc.atomic(receipt, dict(phase="attempted", claims=dict(operation="op", source="1.0.0", target="1.1.0")))
    monkeypatch.setattr(lc, "atomic", Mock(side_effect=OSError("full")))
    with pytest.raises(OSError):
        lc.confirm({"epoch": 3, "confirmed": "op"}, SimpleNamespace(source_revision="rev", version="v2", generation=2))
    assert receipt.exists()


@pytest.mark.parametrize("identity,key", [(False, True), (True, False), (True, True)])
def test_registration_boundary(identity, key, tmp_path, monkeypatch):
    monkeypatch.setenv("AIDEV_ADAPTER_SUPERVISED", "1")
    monkeypatch.setattr(lc, "ROOT", tmp_path)
    monkeypatch.setattr(lc, "engine_identity", lambda: identity)
    monkeypatch.setenv("AIDEV_ADAPTER_SUPERVISED", "1" if key else "0")
    assert bool(lc.registration()) == lc.Lifecycle(1, None).enabled == (identity and key)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["digest", "invalid", "valid", "network"])
@pytest.mark.parametrize("scheme", ["http", "https"])
async def test_prefetch_cache(case, tmp_path, monkeypatch, scheme):
    monkeypatch.setattr(lc, "ROOT", tmp_path)
    (tmp_path / "bundle").mkdir()
    path = tmp_path / "bundle/9.9.9.zip"
    buf = io.BytesIO()
    with ZipFile(buf, "w") as z:
        for name in STARTUP:
            z.writestr(name, b"entry")
        z.writestr(
            "manifest.json",
            '{"version":"9.9.9","schema_version":1,"default_impl":"python","launcher_contract_version":1}',
        )
        wheel = io.BytesIO()
        with ZipFile(wheel, "w") as inner:
            inner.writestr("pkg/module.py", "pass")
        for name in ("python/aidev_agent_adapter-9.9.9-py3-none-any.whl", "python/deps/example-1-py3-none-any.whl"):
            z.writestr(name, wheel.getvalue())
    data = buf.getvalue()
    if case == "invalid":
        data = b"not zip"
    path.write_bytes(data if case in ("valid", "invalid") else b"stale")
    conn = MagicMock()
    response = conn.return_value.getresponse.return_value.__enter__.return_value
    response.status = 500 if case == "network" else 200
    response.read.side_effect = [data, b""]
    monkeypatch.setattr(lc, "HTTPSConnection" if scheme == "https" else "HTTPConnection", conn)
    control = lc.Lifecycle(1, None)
    await control.prepare(
        dict(
            version="9.9.9",
            sha256=hashlib.sha256(data).hexdigest(),
            url=f"{scheme}://cdn.example:8080/download/pkg?token=test",
            immediate=True,
        )
    )
    assert conn.call_count == int(case != "valid")
    assert not path.with_suffix(".part").exists()
    assert bool(control.candidate) == path.exists() == (case in ("valid", "digest"))
    if control.candidate:
        assert path.read_bytes() == data


@pytest.mark.asyncio
async def test_finished_turn_resets_idle(tmp_path):
    manager = SessionManager(tmp_path / "state", "id")
    manager.last_finished_at = 0
    task = asyncio.create_task(asyncio.sleep(0))
    manager._track_turn("id", task)
    await task
    assert manager.last_finished_at > 0


@pytest.mark.asyncio
async def test_runner_control_frames(monkeypatch):
    control = Mock(enabled=True, pending=None, candidate=None, tick=AsyncMock(return_value=False), prepare=AsyncMock())
    control.drained.return_value = False
    monkeypatch.setattr(lc, "Lifecycle", lambda *_: control)
    adapter = Mock()
    adapter.settings = SimpleNamespace(
        source_revision="old", version="draft", generation=1, access_token=Mock(get_secret_value=lambda: "test")
    )
    monkeypatch.setattr(runner.upgrade, "should_upgrade", Mock(side_effect=AssertionError("unexpected direct upgrade")))
    frames = [
        {"type": "adapter.upgrade", "version": "1.0.1"},
        {"type": "adapter.check"},
        {"type": "adapter.offer"},
        {"type": "adapter.drain_status", "operation": "op", "drained": False},
        {
            "type": "config.reload",
            "generation": 2,
            "revision": "a" * 64,
            "proof": "test",
            "reuse_runner_credential": True,
        },
    ]
    socket = AsyncMock()
    socket.recv.side_effect = [json.dumps(dict(f, epoch=1)) for f in frames]
    change = await runner._serve_multiplexed_runner(adapter, socket, 1, relay=False)
    assert change["access_token"] == "test"
    control.prepare.assert_awaited_once()
    control.drained.assert_called_once()


@pytest.mark.asyncio
async def test_registry_restores_revision(tmp_path, monkeypatch):
    monkeypatch.setenv("AIDEV_ADAPTER_SUPERVISED", "1")
    monkeypatch.setenv("AIDEV_ADAPTER_CONFIG", '{"engine":"pi"}')
    monkeypatch.setenv("CHANNEL_RUNNER_TICKET", "test")
    monkeypatch.setattr(lc, "ROOT", tmp_path)
    lc.atomic(tmp_path / ".revision", dict(version="v3", generation=3, engine="other"))

    async def launch(profile, _):
        assert json.loads(profile.read_text()) == dict(engine="pi", version="v3", generation=3)

    monkeypatch.setattr(registry, "get_runtime_launcher", lambda engine: SimpleNamespace(run=launch))
    monkeypatch.setattr(registry, "store_runner_ticket", Mock())
    monkeypatch.setattr(registry, "clear_runner_ticket", Mock())
    await registry._launch_from_env()


@pytest.mark.asyncio
async def test_runner_rejects_trial_via_rollback_frame(tmp_path, monkeypatch, settings):
    socket = AsyncMock()
    socket.recv.return_value = json.dumps(dict(type="adapter.rollback", operation="op"))
    connection = MagicMock()
    connection.__aenter__.return_value = socket
    monkeypatch.setattr(runner, "DirectConnection", lambda *a, **kw: connection)
    ticket = tmp_path / "ticket"
    ticket.write_text("test")
    with pytest.raises(ValueError, match="registration rejected"):
        await asyncio.wait_for(
            runner.serve_runner(SimpleNamespace(settings=settings), "wss://channel.example/", ticket, "1"), 2
        )
    assert not (tmp_path / ".upgrade.json").exists()


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/generic/temporary/pkg",
        "http://user@example.com/generic/temporary/pkg",
        "http://example.com/generic/temporary/pkg#fragment",
        "http:///missing-host",
    ],
)
def test_download_rejects_invalid_url(url):
    with pytest.raises(ValueError, match="invalid URL"):
        lc.download({"version": "9.9.9", "url": url})


@pytest.mark.parametrize("bad", [None, "run", ".venv", "target", "sandbox", "phase"])
def test_waiting_trial_proves_installed_adapter_and_keeps_receipt(tmp_path, monkeypatch, bad):
    monkeypatch.setattr(lc, "ROOT", tmp_path)
    monkeypatch.setenv("AIDEV_ADAPTER_SUPERVISED", "1")
    monkeypatch.setenv("SANDBOX_ID", "7")
    monkeypatch.setattr(lc, "engine_identity", lambda: True)
    claims = dict(
        sandbox="7",
        operation="op",
        epoch=2,
        target=lc.CURRENT_VERSION,
        sha256="a" * 64,
        launcher_contract_version=1,
        publication=dict(agent_version="v3", generation=3, revision="r"),
    )
    for sub in ("run", ".venv"):
        (tmp_path / sub).mkdir()
        lc.atomic(tmp_path / sub / ".digest", "b" * 64 if sub == bad else claims["sha256"])
    if bad in ("target", "sandbox"):
        claims[bad] = "wrong"
    receipt = tmp_path / ".upgrade.json"
    lc.atomic(receipt, dict(phase="preparing" if bad == "phase" else "attempted", claims=dict(claims, extra="private")))
    if bad:
        with pytest.raises(ValueError):
            lc.waiting_trial()
    else:
        assert lc.waiting_trial() == {"trial": claims}
    assert receipt.exists()


@pytest.mark.asyncio
async def test_install_notice_sent_after_local_decision_without_reply(monkeypatch):
    control = Mock(enabled=True, tick=AsyncMock(return_value=False))
    control.drained.return_value = True
    monkeypatch.setattr(lc, "Lifecycle", lambda *_: control)
    socket = AsyncMock()
    socket.recv.return_value = json.dumps(dict(type="adapter.drain_status", operation="op", epoch=4, drained=True))
    with pytest.raises(SystemExit):
        await runner._serve_multiplexed_runner(Mock(), socket, 4, relay=False)
    assert socket.recv.await_count == 1
    assert json.loads(socket.send.await_args.args[0]) == dict(
        type="adapter.updating", operation="op", epoch=4, installing=True
    )
