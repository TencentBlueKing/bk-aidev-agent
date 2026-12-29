"""托管 Gateway 必须跨代复用，并在无法证明所有权或配置兼容时停止。"""

import asyncio
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aidev_agent_adapter.packages import handoff_v1
from aidev_agent_adapter.runtimes.hermes import resident
from aidev_agent_adapter.telemetry.hermes_model import hermes_model_receiver


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    history = []
    snapshot = SimpleNamespace(path=tmp_path, skill_versions=(), mcp_routes={})
    (tmp_path / "config.yaml").write_text("model: a")
    (tmp_path / "state.db").touch()
    refresh = AsyncMock()
    check = AsyncMock()

    @asynccontextmanager
    async def managed(*args, **kwargs):
        proc = SimpleNamespace(pid=100 + len(history), returncode=None)
        history.append(("start", proc.pid))
        try:
            yield proc
        finally:
            proc.returncode = 0
            history.append(("close", proc.pid))

    monkeypatch.setattr(resident, "managed_gateway", managed)
    monkeypatch.setattr(resident, "refresh_prompts", refresh)
    monkeypatch.setattr(resident, "_wait_ready", check)
    obj = resident.HermesGateway()
    return obj, (["hermes"], tmp_path, tmp_path, {}, snapshot), history, refresh, check


async def test_prompt_update_reuses_gateway_and_refreshes_existing_sessions(runtime):
    obj, args, history, refresh, check = runtime
    first = await obj.prepare(*args)
    (args[1] / "SOUL.md").write_text("new")
    assert await obj.prepare(*args) is first
    assert await obj.prepare(*args) is first
    (args[1] / "SOUL.md").unlink()
    assert await obj.prepare(*args) is first
    assert refresh.await_count == check.await_count == 3
    assert len(history) == 1
    await obj.close()
    assert history == [("start", 100), ("close", 100)]


@pytest.mark.parametrize("change", ["model", "catalog", "mcp", "skills", "environment", "dead", "timeout"])
async def test_incompatible_gateway_reaped_before_start(runtime, change):
    obj, args, history, _, check = runtime
    first = await obj.prepare(*args)
    if change == "model":
        (args[1] / "config.yaml").write_text("model: b")
    elif change == "catalog":
        (args[1] / "config.yaml").write_text("model: a\nmodel_catalog: {enabled: false}")
    elif change == "mcp":
        args[-1].mcp_routes = {"server": {}}
    elif change == "skills":
        args[-1].skill_versions = (("1", "test", "1.1"),)
    elif change == "environment":
        args[3]["FRESH"] = "value"
    elif change == "dead":
        first.returncode = 42
    else:
        check.side_effect = TimeoutError
    assert await obj.prepare(*args) is not first
    assert history == [("start", 100), ("close", 100), ("start", 102)]
    await obj.close()


async def test_failed_refresh_cannot_reuse_uncertain_process(runtime):
    obj, args, history, refresh, _ = runtime
    await obj.prepare(*args)
    (args[1] / "SOUL.md").write_text("new")
    refresh.side_effect = RuntimeError
    with pytest.raises(RuntimeError):
        await obj.prepare(*args)
    assert not obj.live
    assert history[-1] == ("close", 100)


async def _exec_test():
    async with handoff_v1.lifetime() as (state, incoming):
        with hermes_model_receiver(Mock(), Mock()) as receiver:
            address = str(receiver.pathname)
        if incoming:
            assert address == os.environ["OBSERVER"]
            gateway = resident.HermesGateway.adopt(incoming)
            assert gateway.live and gateway.adopted
            assert gateway.process.pid == int(os.environ["CHILD"])
            await gateway.close()
            assert not gateway.live
            return
        child = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time;time.sleep(10)")
        state.gateway = resident.HermesGateway()
        state.gateway.process = child
        with state.transfer(dict(os.environ, CHILD=str(child.pid), OBSERVER=address)) as env:
            os.execve(sys.executable, [sys.executable, __file__], env)


def test_exec_preserves_child_and_observer_address():
    env = dict(os.environ, SANDBOX_ID="test", PYTHONPATH=str(Path(__file__).resolve().parents[3]))
    subprocess.run([sys.executable, __file__], env=env, check=True, timeout=15)


if __name__ == "__main__":
    asyncio.run(_exec_test())
