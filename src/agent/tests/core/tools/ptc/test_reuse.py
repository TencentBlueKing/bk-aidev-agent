"""Assembly binds a logical PTC target; only the Resolver owns Runtime resources."""

from unittest.mock import MagicMock

import pytest

from aidev_agent.core.graphs.react.graph import ReActAgentBuilder
from aidev_agent.core.tools.ptc.protocol import PtcError
from aidev_agent.core.tools.ptc.sandbox_assets.runner import socket_path_for
from aidev_agent.core.tools.ptc.session import PtcSessionManager
from aidev_agent.core.tools.runtime_tools.paas_backend import PaasSandboxBackend
from aidev_agent.core.tools.runtime_tools.provider import RuntimeBackendResolver
from aidev_agent.core.tools.runtime_tools.types import ExecuteResult, RuntimeBackend, WriteResult
from aidev_agent.pydantic_models import AgentExecutorKwargs, ModelContextSettings, PtcSettings, SecuritySettings
from aidev_agent.services.agent.chat import ChatCompletionAgent

FILE_KIT_RUNTIME = "paas_sandbox_file-kit"


@pytest.fixture
def file_kit_backend():
    backend = PaasSandboxBackend(
        client=MagicMock(),
        snapshot="file-kit-image",
        snapshot_entrypoint=[],
        env_vars={"ACCESS_TOKEN": "skill-only-token"},
        sandbox_id="file-kit-sandbox",
    )
    backend.write = MagicMock(return_value=WriteResult())
    backend.execute = MagicMock(return_value=ExecuteResult(output='{"type":"running"}', exit_code=0, truncated=False))
    backend.close = MagicMock()
    return backend


def assemble(resolver, settings):
    manager = PtcSessionManager(resolver, settings)
    builder = ReActAgentBuilder().set_bkai_options(
        AgentExecutorKwargs(
            security_settings=SecuritySettings(),
            ptc_settings=settings,
            ptc_session_manager=manager,
            runtime_backend_resolver=resolver,
        )
    )
    builder._prepare_ptc()
    return manager


@pytest.mark.parametrize("runtime_name", [FILE_KIT_RUNTIME, "chosen-filesystem"])
def test_assembly_binds_configured_runtime(file_kit_backend, runtime_name):
    resolver = RuntimeBackendResolver().register_runtime(runtime_name, file_kit_backend)
    manager = assemble(resolver, PtcSettings(enabled=True, runtime_name=runtime_name))
    assert resolver.canonical_runtime("ptc") == runtime_name
    assert resolver.resolve_backend("ptc") is file_kit_backend
    manager._prepare()
    assert manager.backend is file_kit_backend
    assert file_kit_backend._env_vars["ACCESS_TOKEN"] == "skill-only-token"
    manager.close()
    file_kit_backend.close.assert_not_called()
    resolver.close()
    file_kit_backend.close.assert_called_once()


async def test_lazy_binding_preserves_pv_and_initializes_once(local_file_kit):
    backend, _, _ = local_file_kit
    backend.write = MagicMock(wraps=backend.write)
    backend.execute = MagicMock(wraps=backend.execute)
    resolver = RuntimeBackendResolver()
    factory = MagicMock(side_effect=lambda: resolver.register_runtime(FILE_KIT_RUNTIME, backend))
    resolver.register_lazy_backend(FILE_KIT_RUNTIME, factory)
    manager = assemble(resolver, PtcSettings(enabled=True, wait_seconds=1))
    factory.assert_not_called()
    pv = {"type": "paas-sbx-pv", "volume_id": "volume", "mount_path": "session"}
    state = {"runtime_paas_sbx_pv": [pv.copy()], "messages": ["private"]}
    try:
        await manager.execute("first", "result = 1", {}, None, runtime_state=state)
        state["runtime_paas_sbx_pv"][0]["volume_id"] = "changed"
        await manager.execute("second", "result = 2", {}, None)
    finally:
        manager.close()
        resolver.close()
    factory.assert_called_once()
    backend.write.assert_called_once()
    assert backend.write.call_args.kwargs["state"] == {"runtime_paas_sbx_pv": [pv]}
    assert all(call.kwargs["state"] == {"runtime_paas_sbx_pv": [pv]} for call in backend.execute.call_args_list)


def test_manager_can_precede_skill_registration(file_kit_backend):
    resolver = RuntimeBackendResolver()
    chat = ChatCompletionAgent(ptc_settings=PtcSettings(enabled=True), runtime_backend_resolver=resolver)
    manager = chat._get_ptc_session_manager()
    resolver.register_runtime(FILE_KIT_RUNTIME, file_kit_backend)
    builder = ReActAgentBuilder().set_bkai_options(
        AgentExecutorKwargs(
            security_settings=SecuritySettings(),
            ptc_settings=chat.ptc_settings,
            ptc_session_manager=manager,
            runtime_backend_resolver=resolver,
        )
    )
    builder._prepare_ptc()
    manager._prepare()
    assert manager.backend is file_kit_backend
    chat.release_resources()
    file_kit_backend.close.assert_called_once()


@pytest.mark.parametrize(
    "agent_type, with_manager, with_resolver",
    [("deepseek-chat", True, True), (None, False, True), (None, False, False)],
)
def test_incompatible_mode_disables_ptc_instead_of_failing(file_kit_backend, agent_type, with_manager, with_resolver):
    resolver = RuntimeBackendResolver().register_runtime(FILE_KIT_RUNTIME, file_kit_backend)
    settings = PtcSettings(enabled=True)
    builder = ReActAgentBuilder().set_bkai_options(
        AgentExecutorKwargs(
            security_settings=SecuritySettings(),
            ptc_settings=settings,
            ptc_session_manager=PtcSessionManager(resolver, settings) if with_manager else None,
            runtime_backend_resolver=resolver if with_resolver else None,
            model_context_options=ModelContextSettings(llm_code_agent_type=agent_type),
        )
    )
    builder._prepare_ptc()
    _, builtin_tools, _ = builder._prepare_agent_tools(
        extra_tools=[], ignore_errors=agent_type is not None, langchain_middleware=[]
    )
    assert builder._ptc_settings is None and not resolver.has_runtime("ptc")
    assert all(tool.name != "execute_python" for tool in builtin_tools)


def test_missing_runtime_disables_ptc():
    resolver = RuntimeBackendResolver()
    builder = ReActAgentBuilder().set_bkai_options(
        AgentExecutorKwargs(
            security_settings=SecuritySettings(),
            ptc_settings=PtcSettings(enabled=True),
            runtime_backend_resolver=resolver,
        )
    )
    builder._prepare_ptc()
    assert builder._ptc_settings is None
    assert not resolver.has_runtime("ptc")


async def test_unsupported_backend_fails_without_switching_type():
    resolver = RuntimeBackendResolver().register_runtime("chosen", RuntimeBackend())
    resolver.register_alias("ptc", "chosen")
    manager = assemble(resolver, PtcSettings(enabled=True, runtime_name="chosen"))
    with pytest.raises(PtcError, match="must implement write and execute"):
        await manager.execute("parent", "result = 1", {}, None)
    assert resolver.canonical_runtime("ptc") == "chosen"
    manager.close()
    resolver.close()


def test_unused_close_does_not_load_skill(file_kit_backend, monkeypatch):
    resource = MagicMock()
    monkeypatch.setattr("aidev_agent.core.tools.ptc.session.files", resource)
    resolver = RuntimeBackendResolver()
    factory = MagicMock(side_effect=lambda: resolver.register_runtime(FILE_KIT_RUNTIME, file_kit_backend))
    resolver.register_lazy_backend(FILE_KIT_RUNTIME, factory)
    manager = assemble(resolver, PtcSettings(enabled=True))
    manager.close()
    resolver.close()
    factory.assert_not_called()
    resource.assert_not_called()
    assert manager.backend is None
    assert manager._runner_digest is None


async def test_shared_cleanup_only_stops_ptc_and_is_idempotent(file_kit_backend):
    resolver = RuntimeBackendResolver().register_runtime(FILE_KIT_RUNTIME, file_kit_backend)
    manager = assemble(resolver, PtcSettings(enabled=True))
    await manager.exchange({"protocol_version": 1, "execution_id": "execution", "op": "start"})
    manager.close()
    calls = list(file_kit_backend.execute.call_args_list)
    manager.close()
    assert file_kit_backend.execute.call_args_list == calls
    file_kit_backend.close.assert_not_called()
    resolver.close()
    file_kit_backend.close.assert_called_once()


async def test_reused_sandbox_reads_skill_files_and_survives_ptc_close(local_file_kit):
    backend, storage, roots = local_file_kit
    artifact = storage / "file-kit.txt"
    artifact.write_text("file-kit artifact")
    resolver = RuntimeBackendResolver().register_runtime(FILE_KIT_RUNTIME, backend)
    manager = assemble(resolver, PtcSettings(enabled=True, wait_seconds=1))
    code = (
        "import os\nfrom pathlib import Path\n"
        "result = {'artifact': Path(os.environ['STORAGE_PATH'], 'file-kit.txt').read_text(), "
        "'token': os.environ.get('ACCESS_TOKEN')}"
    )
    event = await manager.execute("parent", code, {}, None)
    assert event["result"] == {"artifact": "file-kit artifact", "token": None}
    manager.close()
    backend.close.assert_not_called()
    assert artifact.read_text() == "file-kit artifact"
    assert all(not socket_path_for(root).exists() and not (root / "input.json").exists() for root in roots)
    resolver.close()
