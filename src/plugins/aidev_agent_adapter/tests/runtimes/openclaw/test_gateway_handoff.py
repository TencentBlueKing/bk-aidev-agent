"""用真实 exec 验证子进程和 loopback 监听器的所有权跨 Adapter 版本转移。"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from aidev_agent_adapter.packages import handoff_v1
from aidev_agent_adapter.runtimes import registry
from aidev_agent_adapter.runtimes.openclaw.reload import InheritedGateway, ResidentGateway
from aidev_agent_adapter.runtimes.openclaw.runner import _gateway_token
from aidev_agent_adapter.services import upgrade
from aiohttp import web


async def _exercise(root):
    async with handoff_v1.lifetime() as (state, incoming):

        async def handler(_request):
            return web.Response(text="new" if incoming else "old")

        for name in ("model", "trace"):
            app = web.Application()
            app.router.add_get("/", handler)
            runner = web.AppRunner(app)
            await runner.setup()
            state.stack.push_async_callback(runner.cleanup)
            await handoff_v1.listen(runner, name)
            port = runner.addresses[0][1]
            if incoming:
                assert port == int(os.environ[name])
                assert not state.listeners[name].get_inheritable()
            else:
                os.environ[name] = str(port)
            async with httpx.AsyncClient(trust_env=False) as client:
                assert (await client.get(f"http://127.0.0.1:{port}/")).text == ("new" if incoming else "old")

        if incoming:
            state.gateway = ResidentGateway.adopt(incoming)
            state.stack.push_async_callback(state.gateway.close)
            assert state.gateway.live and state.gateway.process.pid == int(os.environ["CHILD"])
            assert state.gateway._path.is_file()
            assert _gateway_token() == "test-local"
            assert state.trace_token == "test-receiver"
            assert "AIDEV_OPENCLAW_HANDOFF_FD" not in os.environ
            return

        state.trace_token = "test-receiver"
        state.gateway = ResidentGateway(root, 18789)
        path = root / "gateway-test" / "openclaw.json"
        path.parent.mkdir()
        path.write_text("{}")
        state.gateway._path = path
        state.gateway._environment = {"OPENCLAW_GATEWAY_TOKEN": "test-local"}
        proc = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time;time.sleep(10)")
        state.gateway.process = proc
        with state.transfer(dict(os.environ, CHILD=str(proc.pid))) as env:
            assert "test-local" not in env.values() and "test-receiver" not in env.values()
            os.execve(sys.executable, [sys.executable, __file__, str(root)], env)
    assert not path.exists()


def test_real_exec_keeps_child_and_listeners_then_reaps(tmp_path):
    env = dict(os.environ, SANDBOX_ID="test", PYTHONPATH=str(Path(__file__).resolve().parents[3]))
    subprocess.run([sys.executable, __file__, str(tmp_path)], env=env, check=True, timeout=15)
    assert not (tmp_path / "gateway-test").exists()


async def test_reject_unrelated_pid_and_never_signal_it(monkeypatch):
    kill = Mock()
    monkeypatch.setattr(os, "kill", kill)
    child = InheritedGateway(os.getpid())
    assert child.returncode is not None
    await child.close()
    kill.assert_not_called()


async def test_exited_child_is_not_reused():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    child = InheritedGateway(proc.pid)
    proc.returncode = await asyncio.wait_for(child.wait(), 3)
    assert proc.returncode == 0
    await child.close()


@pytest.mark.parametrize("compatible", [True, False])
async def test_only_compatible_wheel_receives_gateway(tmp_path, settings, monkeypatch, compatible):
    monkeypatch.setenv("AIDEV_ADAPTER_CONFIG", json.dumps({"engine": "openclaw"}))
    monkeypatch.setenv("SANDBOX_ID", "test")
    monkeypatch.setenv("AIDEV_ACCESS_TOKEN", "outdated")
    gateway = Mock(live=True, close=AsyncMock())
    gateway.export.return_value = {"pid": 42}
    if compatible:
        marker = tmp_path / "aidev_agent_adapter/packages/handoff_v1.py"
        marker.parent.mkdir(parents=True)
        marker.touch()

    async def launch():
        handoff_v1.current().gateway = gateway
        raise upgrade.RestartAdapter(tmp_path, settings)

    def restart(directory, env):
        assert directory == tmp_path
        assert env["AIDEV_ACCESS_TOKEN"] == settings.access_token.get_secret_value()
        assert ("AIDEV_OPENCLAW_HANDOFF_FD" in env) == compatible
        if compatible:
            assert os.get_inheritable(int(env["AIDEV_OPENCLAW_HANDOFF_FD"]))
            gateway.close.assert_not_awaited()
        else:
            gateway.close.assert_awaited_once()

    monkeypatch.setattr(registry, "_launch_from_env", launch)
    monkeypatch.setattr(upgrade, "restart", restart)
    await registry.run_from_env()
    assert handoff_v1.current() is None


if __name__ == "__main__":
    asyncio.run(_exercise(Path(sys.argv[1])))


def test_handoff_rejects_other_sandbox_and_clears_inheritance(monkeypatch):
    state = handoff_v1.Handoff()
    state.gateway = Mock()
    state.gateway.export.return_value = {"pid": 42}
    monkeypatch.setenv("SANDBOX_ID", "this-sandbox")
    with state.transfer({"SANDBOX_ID": "other-sandbox"}) as env:
        fd = int(env["AIDEV_OPENCLAW_HANDOFF_FD"])
        with pytest.raises(ValueError, match="owner"):
            handoff_v1.Handoff().receive(os.dup(fd))
    with pytest.raises(OSError):
        os.fstat(fd)


def test_handoff_never_adopts_path_outside_runtime(tmp_path):
    path = tmp_path.parent / "gateway-other" / "openclaw.json"
    with pytest.raises(ValueError, match="invalid resident"):
        ResidentGateway.adopt({"root": str(tmp_path), "path": str(path), "port": 18789})
