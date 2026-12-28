import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aidev_agent_adapter.packages.framework_prompt import apply_framework_prompt, prompt_context
from aidev_agent_adapter.services import adapter as adapter_module
from opentelemetry import context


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
    captured = {}

    async def capture(session_id, prompt, **kwargs):
        messages = [{"role": "system", "content": "Custom"}, {"role": "user", "content": prompt[0].text}]
        await asyncio.sleep(0)
        apply_framework_prompt(messages, context.get_current())
        captured.setdefault(session_id, []).append(messages)
        return SimpleNamespace(stop_reason="end_turn")

    connection.prompt.side_effect = capture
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
            assert prompt == "Generate a report"
        for system, user in captured[adapter._sessions[thread]]:
            assert system == {"role": "system", "content": f"当前会话文件目录为 {artifact_dir}。\n\nCustom"}
            assert user["content"] == "Generate a report"
            assert str(artifact_volume / other) not in system["content"]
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


async def test_framework_prompt_unmounted_and_disabled(adapter, tmp_path):
    messages = [{"role": "user", "content": "{session_dir}"}]
    apply_framework_prompt(messages, prompt_context(adapter.settings, adapter.snapshot, tmp_path))
    assert messages == [{"role": "user", "content": "{session_dir}"}]
    adapter.settings.mounted_storage = True
    adapter.settings.include_prompt = False
    apply_framework_prompt(messages, prompt_context(adapter.settings, adapter.snapshot, tmp_path))
    assert len(messages) == 1


async def test_configured_framework_prompt(settings, tmp_path):
    settings.mounted_storage = True
    messages = [{"role": "user", "content": "hi"}]
    apply_framework_prompt(
        messages, prompt_context(settings, SimpleNamespace(framework_system_prompt="路径 {session_dir}"), tmp_path)
    )
    assert messages[0] == {"role": "system", "content": f"路径 {tmp_path}"}


@pytest.mark.parametrize("role", ["system", "developer"])
async def test_preserve_structured_prompt(role, settings, tmp_path):
    settings.mounted_storage = True
    original = {"role": role, "content": [{"type": "text", "text": "custom"}]}
    messages = [original, {"role": "user", "content": "hi"}]
    apply_framework_prompt(
        messages, prompt_context(settings, SimpleNamespace(framework_system_prompt="目录 {session_dir}"), tmp_path)
    )
    assert len(messages) == 2
    assert messages[0]["role"] == role
    assert messages[0]["content"] == [{"type": "text", "text": f"目录 {tmp_path}"}, {"type": "text", "text": "custom"}]
    assert original["content"] == [{"type": "text", "text": "custom"}]
