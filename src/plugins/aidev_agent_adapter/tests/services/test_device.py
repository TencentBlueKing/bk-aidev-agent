import json
import sys
from unittest.mock import AsyncMock

import pytest
from aidev_agent_adapter.services.device import LocalEnvironment, heartbeat
from aidev_agent_adapter.services.supervisor import RuntimeSupervisor


def profile(path):
    return {
        "endpoint": "https://gateway.example/runtime",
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
