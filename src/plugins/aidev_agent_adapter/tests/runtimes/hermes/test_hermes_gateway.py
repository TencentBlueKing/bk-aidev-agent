import asyncio
import os
import sys

import pytest
from aidev_agent_adapter.runtimes.hermes import gateway


@pytest.mark.parametrize("pid_offset", [0, 1])
async def test_gateway_accepts_only_owned_process_and_cleans_up(tmp_path, monkeypatch, pid_offset):
    spawn = asyncio.create_subprocess_exec
    spawned = []
    command = [sys.executable, "-c", "import time; time.sleep(60)"]

    async def recording_spawn(*args, **kwargs):
        process = await spawn(*args, **kwargs)
        spawned.append(process)
        return process

    async def status(socket_path):
        assert socket_path == tmp_path / "gateway.sock"
        return {"answering_pid": spawned[0].pid + pid_offset, "gateway_state": "running"}

    monkeypatch.setattr(gateway.asyncio, "create_subprocess_exec", recording_spawn)
    monkeypatch.setattr(gateway, "_read_status", status)
    manager = gateway.managed_gateway(command, home=tmp_path, cwd=tmp_path, environment=dict(os.environ))
    if pid_offset:
        with pytest.raises(RuntimeError, match="not owned"):
            async with manager:
                pytest.fail("unowned gateway was accepted")
    else:
        async with manager as process:
            acp_process = await spawn(*command)
            async with gateway.watch_gateway(process, acp_process):
                process.terminate()
                assert await asyncio.wait_for(acp_process.wait(), 3) != 0
    assert spawned[0].returncode is not None


async def test_gateway_rejects_non_socket_control_endpoint(tmp_path):
    socket_path = tmp_path / "gateway.sock"
    socket_path.write_text("not a Unix socket")
    with pytest.raises(ValueError, match="unsafe"):
        await gateway._read_status(socket_path)


async def test_gateway_wait_ready_uses_fast_backoff_and_60s_default_timeout(tmp_path, monkeypatch):
    assert gateway._DEFAULT_READY_TIMEOUT == 60.0
    delays: list[float] = []
    attempts = 0

    class _FakeProc:
        pid = 999
        returncode = None

    async def fake_read_status(_path):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise FileNotFoundError("not ready yet")
        return {"answering_pid": 999, "gateway_state": "running"}

    async def fake_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(gateway, "_read_status", fake_read_status)
    monkeypatch.setattr(gateway.asyncio, "sleep", fake_sleep)
    await gateway._wait_ready(_FakeProc(), tmp_path)
    assert len(delays) == 2
    assert delays[0] == 0.05
    assert delays[1] == pytest.approx(0.075)
