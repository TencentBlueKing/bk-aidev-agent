"""Runtime owns backends; Chat and SDK PTC sessions share the same resolver."""

from unittest.mock import MagicMock

from langchain_core.messages import AIMessage

from aidev_agent.core.graphs.react.graph import ReActAgentBuilder
from aidev_agent.core.tools.runtime_tools.paas_backend import PaasSandboxBackend
from aidev_agent.core.tools.runtime_tools.provider import RuntimeBackendResolver
from aidev_agent.core.tools.runtime_tools.types import RuntimeBackend
from aidev_agent.pydantic_models import AgentExecutorKwargs, PtcSettings, SecuritySettings
from aidev_agent.services.agent.chat import ChatCompletionAgent


def test_bound_backend_remains_owned_by_resolver(ptc_settings):
    backend = RuntimeBackend()
    backend.close = MagicMock()
    resolver = RuntimeBackendResolver().register_runtime(ptc_settings.runtime_name, backend)
    chat = ChatCompletionAgent(ptc_settings=ptc_settings, runtime_backend_resolver=resolver)
    manager = chat._get_ptc_session_manager()
    builder = ReActAgentBuilder().set_bkai_options(
        AgentExecutorKwargs(
            ptc_settings=ptc_settings,
            ptc_session_manager=manager,
            runtime_backend_resolver=resolver,
            security_settings=SecuritySettings(),
        )
    )
    builder._prepare_ptc()
    assert manager.backend is None
    assert resolver.resolve_backend("ptc") is backend
    manager.close()
    backend.close.assert_not_called()
    chat.release_resources()
    backend.close.assert_called_once()


def test_disabled_ptc_does_not_construct_backend(monkeypatch):
    monkeypatch.delenv("BKAI_TOOL_PTC_ENABLED", raising=False)
    assert ChatCompletionAgent()._get_ptc_session_manager() is None


def test_ptc_alone_uses_original_pv_client_and_app_code():
    backend = PaasSandboxBackend(
        client=MagicMock(), app_code="backend-app", snapshot="test", snapshot_entrypoint=[], env_vars={}
    )
    resolver = RuntimeBackendResolver()
    # Lazy platform skill: graph assembly must not load its details.
    factory = MagicMock(side_effect=lambda: resolver.register_runtime("paas_sandbox_file-kit", backend))
    resolver.register_lazy_backend("paas_sandbox_file-kit", factory)
    resolver.register_alias("ptc", "paas_sandbox_file-kit")
    resources = MagicMock()
    client = resources.get_paas_sbx_client.return_value
    client.create_agent_sandbox_volume.request.return_value.json.return_value = {"uuid": "volume"}
    builder = ReActAgentBuilder().set_bkai_options(
        AgentExecutorKwargs(
            ptc_settings=PtcSettings(enabled=True),
            runtime_backend_resolver=resolver,
            resource_manager=resources,
            executor_info={"app_code": "original-app"},
            security_settings=SecuritySettings(),
        )
    )
    node = builder._prepare_agent_pv_node()
    factory.assert_not_called()
    message = AIMessage(content="", tool_calls=[{"name": "execute_python", "id": "ptc", "args": {"code": "pass"}}])
    assert node({"messages": [message]}, {"configurable": {"thread_id": "session"}})["runtime_paas_sbx_pv"]
    assert client.create_agent_sandbox_volume.request.call_args.kwargs["path_params"] == {"app_code": "original-app"}
    backend.client.create_agent_sandbox_volume.request.assert_not_called()
    backend.client.create_sandbox.request.assert_not_called()
