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
