import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aidev_agent_adapter.services import adapter as adapter_module


async def test_concurrent_sessions_keep_project_cwd_and_receive_their_own_artifact_path(adapter, tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    instructions = project / "AGENTS.md"
    instructions.write_text("Project conventions\n")
    artifact_volume = tmp_path / "sessions"
    monkeypatch.setattr(adapter_module, "PROJECT_WORKSPACE", project)
    monkeypatch.setattr(adapter_module, "SESSION_VOLUME", artifact_volume)
    adapter.settings.mounted_storage = True
    connection = AsyncMock()
    connection.new_session.side_effect = [SimpleNamespace(session_id="one"), SimpleNamespace(session_id="two")]
    connection.prompt.return_value = SimpleNamespace(stop_reason="end_turn")
    adapter._connection = connection

    async def run(thread, run_id):
        await adapter.submit(run_id, thread, "Generate a report")
        events = [entry async for entry in adapter.events(run_id)]
        assert events[-1]["event"]["type"] == "RUN_FINISHED"

    await asyncio.gather(run("alpha", "r1"), run("beta", "r2"))
    await run("alpha", "r3")

    assert connection.new_session.await_count == 2
    assert all(call.kwargs["cwd"] == str(project) for call in connection.new_session.await_args_list)
    for thread, other, turns in (("alpha", "beta", 2), ("beta", "alpha", 1)):
        artifact_dir = artifact_volume / thread
        assert artifact_dir.is_dir()
        prompts = [
            call.kwargs["prompt"][0].text
            for call in connection.prompt.await_args_list
            if call.kwargs["session_id"] == adapter._sessions[thread]
        ]
        assert len(prompts) == turns
        for prompt in prompts:
            assert str(artifact_dir) in prompt
            assert str(artifact_volume / other) not in prompt
            assert prompt.endswith("Generate a report")
    assert instructions.read_text() == "Project conventions\n"


async def test_standby_session_is_single_use_and_existing_thread_keeps_its_handle(adapter):
    connection = AsyncMock()
    connection.new_session.side_effect = [SimpleNamespace(session_id=value) for value in ("one", "two", "three")]
    connection.prompt.return_value = SimpleNamespace(stop_reason="end_turn")
    adapter._connection = connection
    await adapter.ready(prewarm_sessions=True)
    await asyncio.shield(adapter._standby_session)

    for thread, run in (("alpha", "r1"), ("alpha", "r2"), ("beta", "r3")):
        await adapter.submit(run, thread, "hello")
        events = [entry async for entry in adapter.events(run)]
        assert events[-1]["event"]["type"] == "RUN_FINISHED"

    assert [call.kwargs["session_id"] for call in connection.prompt.await_args_list] == ["one", "one", "two"]
