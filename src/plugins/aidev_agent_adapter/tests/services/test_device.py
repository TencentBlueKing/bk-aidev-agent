import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aidev_agent_adapter.services import device
from aidev_agent_adapter.services.device import LocalEnvironment, heartbeat
from aidev_agent_adapter.services.supervisor import RuntimeSupervisor
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus
from websockets.frames import Close


def profile(path):
    return {
        "endpoint": "https://gateway.example/stag/api/aidev/channel-gateway/runtime/",
        "workspaces": {"one": str(path)},
        "instances": {"agent": {"workspace_id": "one", "engine": "agy"}},
    }


def test_local_binding(tmp_path):
    path = tmp_path / "project"
    path.mkdir()
    env = LocalEnvironment(profile(path))
    assert env.resolve("agent", "one") == (("agy", "acp"), path)
    with pytest.raises(PermissionError):
        env.resolve("agent", "../other")
    path.rename(tmp_path / "old")
    path.symlink_to(tmp_path)
    with pytest.raises(PermissionError):
        env.resolve("agent", "one")


@pytest.mark.parametrize("extra", [{"command": ["sh"]}, {"env": {"PATH": "/"}}, {"engine": "shell"}])
def test_local_manifest_rejects_injection(tmp_path, extra):
    data = profile(tmp_path)
    data["instances"]["agent"].update(extra)
    with pytest.raises(ValueError):
        LocalEnvironment(data)


async def test_stale_ack(monkeypatch):
    socket = AsyncMock()
    socket.recv.side_effect = ['{"type":"device.registered","epoch":2}', '{"type":"device.ack","epoch":1}']
    monkeypatch.setattr("aidev_agent_adapter.services.device.asyncio.sleep", AsyncMock())
    with pytest.raises(PermissionError):
        await heartbeat(socket, {"device_id": "test", "secret": "test"})
    assert json.loads(socket.send.call_args.args[0]) == {"type": "device.heartbeat", "epoch": 2}


async def test_reopen_instance_does_not_redispatch(monkeypatch, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    environment = LocalEnvironment(profile(project))
    packet = dict(
        type="chat.start",
        epoch=1,
        device_id="local",
        workspace_id="one",
        instance_id="agent",
        thread_id="t",
        run_id="r",
        text="hello",
    )
    supervisor = RuntimeSupervisor(environment, tmp_path / "state", "local")
    monkeypatch.setattr(
        "aidev_agent_adapter.services.supervisor.confined_command",
        lambda *_: (sys.executable, "-m", "tests.fake_agent"),
    )
    try:
        for patch in ({"env": {"HOME": "/"}}, {"device_id": "other"}, {"workspace_id": "other"}):
            with pytest.raises(PermissionError):
                await supervisor.dispatch({**packet, **patch})
        assert not supervisor.instances
        await supervisor.dispatch(packet)
        await supervisor.instances["agent"]._tasks["r"]
        first = await supervisor.dispatch(packet)
        assert first["events"][-1]["event"]["type"] == "RUN_FINISHED"
    finally:
        await supervisor.close()
    reopened = RuntimeSupervisor(environment, tmp_path / "state", "local")
    try:
        assert await reopened.dispatch({**packet, "epoch": 2}) == first
        assert not reopened.instances["agent"]._tasks
    finally:
        await reopened.close()


async def test_enroll_discover_revoke(tmp_path, monkeypatch, capsys):
    project = tmp_path / "project"
    project.mkdir()
    config = tmp_path / "profile"
    config.write_text(json.dumps(profile(project)))
    monkeypatch.setenv("AIDEV_DEVICE_AUTHORIZATION", "test")
    http = MagicMock()
    post = http.return_value.__aenter__.return_value.post
    post.return_value = MagicMock()
    post.return_value.json.return_value = dict(device_id="a" * 32, instances={}, epoch=1)
    monkeypatch.setattr(device.httpx, "AsyncClient", http)
    await device.run_device(config, "enroll")
    state = tmp_path / "profile.device"
    assert post.call_args.args[0] == "https://gateway.example/stag/api/aidev/channel-gateway/runtime/device/"
    assert (
        LocalEnvironment(profile(project)).socket
        == "wss://gateway.example/stag/api/aidev/channel-gateway/runtime/device/ws/"
    )
    assert state.stat().st_mode & 0o777 == 0o600
    assert set(post.call_args.kwargs["json"]) == {"type", "digest", "instances"}
    with pytest.raises(FileExistsError):
        await device.run_device(config, "enroll")
    await device.run_device(config, "discover")
    assert json.loads(capsys.readouterr().out) == {"instances": {}, "epoch": 1}
    await device.run_device(config, "revoke")
    assert post.call_args.kwargs["json"] == {"type": "device.revoke", "device_id": "a" * 32}
    state.chmod(0o644)
    with pytest.raises(PermissionError):
        await device.run_device(config, "start")
    state.chmod(0o600)
    config.write_text(json.dumps({**profile(project), "interactive_approval": True}))
    with pytest.raises(PermissionError):
        await device.run_device(config, "start")


async def test_reconnect_reset(monkeypatch):
    socket = MagicMock()
    monkeypatch.setattr(device, "DirectConnection", lambda *a, **kw: socket)
    delays = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", delays)
    errors = iter(
        [
            TimeoutError(),
            OSError(),
            InvalidHandshake(),
            InvalidStatus(SimpleNamespace(status_code=503)),
            ConnectionClosed(None, None),
            TimeoutError(),
            ConnectionClosed(Close(1008, ""), None),
        ]
    )

    async def disconnect(ws, registration, supervisor, registered):
        exc = next(errors)
        if isinstance(exc, ConnectionClosed):
            registered()
        raise exc

    monkeypatch.setattr(device, "heartbeat", disconnect)
    with pytest.raises(PermissionError):
        await device.serve_device("wss://example.com", {}, {}, None)
    assert [call.args[0] for call in delays.await_args_list] == [1, 2, 4, 8, 1, 2]


async def test_permanent_handshake_failure(monkeypatch):
    error = InvalidStatus(SimpleNamespace(status_code=403))
    monkeypatch.setattr(device, "DirectConnection", MagicMock(side_effect=error))
    with pytest.raises(InvalidStatus):
        await device.serve_device("wss://example.com", {}, {}, None)
