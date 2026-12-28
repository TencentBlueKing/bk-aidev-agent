"""Real processes share the execute tool's existing FilesystemBackend workspace."""

import os
import shlex
import sys
from unittest.mock import MagicMock

import pytest

from aidev_agent.core.graphs.react.graph import ReActAgentBuilder
from aidev_agent.core.tools.ptc.protocol import PtcError
from aidev_agent.core.tools.ptc.session import PtcSessionManager
from aidev_agent.core.tools.runtime_tools.local_backend import FilesystemBackend
from aidev_agent.core.tools.runtime_tools.provider import RuntimeBackendResolver, get_execute_tool
from aidev_agent.pydantic_models import AgentExecutorKwargs, PtcSettings, SecuritySettings


@pytest.fixture
def filesystem_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("ACCESS_TOKEN", "host-only-token")
    backend = FilesystemBackend(root_dir=tmp_path, virtual_mode=True)
    resolver = RuntimeBackendResolver(default_runtime="local", security_settings=SecuritySettings())
    resolver.register_runtime("local", backend)
    resolver.register_alias("ptc", "local")
    settings = PtcSettings(enabled=True, wait_seconds=1)
    manager = PtcSessionManager(resolver, settings)
    try:
        yield backend, resolver, manager
    finally:
        manager.close()
        resolver.close()


async def test_new_execution_succeeds_after_sandbox_rebuild(filesystem_runtime, tmp_path):
    import shutil

    _, _, manager = filesystem_runtime
    first = await manager.execute("first", "result = 1", {}, None)
    old_asset = manager.asset
    shutil.rmtree(tmp_path / ".ptc")  # A rebuilt sandbox no longer has the deployed Runner.

    async def invoke(event):
        return {"ok": True, "value": 2}

    code = "from agent_tools import call\nresult = call('echo', {})"
    with pytest.raises(PtcError, match="no longer exists"):
        await manager.execute("lost", code, {}, invoke)
    assert (await manager.execute("lost", code, {}, invoke))["type"] == "failed"
    assert (await manager.execute("second", "result = 3", {}, None))["result"] == 3
    assert manager.asset != old_asset
    assert await manager.execute("first", "result = 1", {}, None) == first


async def test_execute_and_ptc_share_workspace_and_tool_identity(filesystem_runtime):
    backend, resolver, manager = filesystem_runtime
    execute = get_execute_tool(resolver, enable_security=False)
    await execute.ainvoke({"target_runtime": "ptc", "command": "printf shared > artifact.txt"})
    calls = []

    async def invoke(event):
        calls.append(os.getpid())
        return {"ok": True, "value": 7}

    code = (
        "import os\nfrom pathlib import Path\nfrom agent_tools import call\n"
        "p=Path('artifact.txt')\n"
        "result=[p.read_text(), call('echo', {}), call('echo', {}), os.environ.get('ACCESS_TOKEN')]"
    )
    event = await manager.execute("parent", code, {}, invoke)
    assert event["result"] == ["shared", 7, 7, None]
    assert calls == [os.getpid(), os.getpid()] and event["worker_pid"] != os.getpid()
    assert resolver.resolve_backend("ptc") is backend
    directory = backend.cwd / manager.directory
    manager.close()
    assert (backend.cwd / "artifact.txt").read_text() == "shared"
    assert (directory / ".closed").exists()
    assert not (backend.cwd / manager.asset).exists()


async def test_manager_close_stops_pending_worker_and_preserves_workspace(filesystem_runtime):
    backend, _, manager = filesystem_runtime
    event = await manager.exchange(
        {
            "protocol_version": 1,
            "execution_id": "close-test",
            "op": "start",
            "wait_seconds": 0,
            "code": "import time\ntime.sleep(30)",
            "inputs": {},
            "limits": {"execution_seconds": 60, "max_tool_calls": 1, "max_log_bytes": 100},
        }
    )
    assert event["type"] == "running"
    manager.close()
    with pytest.raises(ProcessLookupError):
        os.kill(event["worker_pid"], 0)
    assert backend.cwd.exists()


async def test_interrupted_execution_is_not_redeployed(filesystem_runtime):
    backend, _, manager = filesystem_runtime
    await manager.execute("first", "result = 1", {}, None)
    (backend.cwd / manager.asset).unlink()
    with pytest.raises(PtcError, match="original PTC Runner"):
        await manager.execute("next", "result = 2", {}, None)
    # Even the cleanup cancel must not redeploy for the interrupted execution.
    assert not (backend.cwd / manager.asset).exists()


def test_execute_keeps_complete_separate_streams(filesystem_runtime):
    backend, _, _ = filesystem_runtime
    code = "import sys; sys.stdout.write('x'*120000); sys.stderr.write('diagnostic'); sys.exit(7)"
    result = backend.execute(shlex.join([sys.executable, "-c", code]), timeout=5)
    assert result.stdout == "x" * 120000
    assert result.stderr == "diagnostic" and result.exit_code == 7
    assert result.truncated and len(result.output) == 100000


async def test_closed_manager_cannot_replay_cached_results(filesystem_runtime):
    _, resolver, manager = filesystem_runtime
    await manager.execute("parent", "result = 1", {}, None)
    manager.close()
    resolver.close()
    with pytest.raises(PtcError, match="Runtime has ended"):
        await manager.execute("parent", "result = 1", {}, None)


def test_default_filesystem_target_is_bound_by_assembly(tmp_path):
    resolver = RuntimeBackendResolver(default_runtime="local")
    backend = FilesystemBackend(root_dir=tmp_path)
    resolver.register_runtime("local", backend)
    settings = PtcSettings(enabled=True, runtime_name="local")
    builder = ReActAgentBuilder().set_bkai_options(
        AgentExecutorKwargs(
            security_settings=SecuritySettings(),
            ptc_settings=settings,
            ptc_session_manager=PtcSessionManager(resolver, settings),
            runtime_backend_resolver=resolver,
        )
    )
    builder._prepare_ptc()
    assert resolver.resolve_backend("ptc") is backend
    resolver.close()


async def test_runner_is_deployed_once_for_multiple_code_executions(filesystem_runtime):
    backend, _, manager = filesystem_runtime
    backend.write = MagicMock(wraps=backend.write)
    first = await manager.execute("first", "result = 1", {}, None)
    asset = manager.asset
    second = await manager.execute("second", "result = 2", {}, None)
    assert first["result"] == 1 and second["result"] == 2
    assert first["execution_id"] != second["execution_id"]
    assert manager.asset == asset
    backend.write.assert_called_once()


async def test_changed_runner_is_rejected(filesystem_runtime):
    backend, _, manager = filesystem_runtime
    await manager.execute("first", "result = 1", {}, None)
    (backend.cwd / manager.asset).write_text("# replaced")
    with pytest.raises(PtcError, match="original PTC Runner"):
        await manager.exchange({"execution_id": "next", "op": "start"})
