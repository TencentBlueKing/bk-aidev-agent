"""End-to-end model tool, real code process, Runtime ToolNode and data boundary."""

import json
import os
from functools import partial
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import MessagesState

from aidev_agent.core.graphs.react.graph import ReActAgentBuilder
from aidev_agent.core.nodes.tool import ToolNodeSettings, build_tool_node
from aidev_agent.core.tools.ptc.session import PtcSessionManager
from aidev_agent.core.tools.ptc.tool import ExecutePythonTool, PtcToolExecutor, render_ptc_description
from aidev_agent.core.tools.runtime_tools.provider import RuntimeBackendResolver
from aidev_agent.pydantic_models import AgentExecutorKwargs, ExecuteKwargs, PtcSettings, SecuritySettings

FILE_KIT_RUNTIME = "paas_sandbox_file-kit"


@pytest.fixture
def tool_env(session_factory, ptc_settings):
    secret = "unique-runtime-secret-123"
    security = SecuritySettings(redaction={"known_sensitive_values": secret})
    calls = []

    def echo(value: int) -> dict:
        """Return structured data in the Runtime process."""
        calls.append(value)
        return {"value": value, "pid": os.getpid(), "secret": secret}

    target = StructuredTool.from_function(echo)
    builder = ReActAgentBuilder().set_bkai_options(AgentExecutorKwargs(security_settings=security))
    executor = PtcToolExecutor(
        session_factory(ptc_settings),
        ptc_settings,
        tool_node_factory=partial(
            builder._prepare_agent_tool_node,
            langchain_middleware=[],
            node_options=ToolNodeSettings(),
            programmatic=True,
        ),
    )
    executor.bind([target])
    node = build_tool_node([ExecutePythonTool(executor=executor)], security_settings=security)
    graph = StateGraph(MessagesState)
    graph.add_node("tools", node)
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    return graph.compile(), calls, executor, target, security


async def execute(app, code):
    request = AIMessage(content="", tool_calls=[{"name": "execute_python", "id": "parent", "args": {"code": code}}])
    output = await app.ainvoke({"messages": [request]})
    return output, json.loads(output["messages"][-1].content)


class TestPtcTool:
    async def test_structured_data_and_runtime_identity(self, tool_env):
        app, calls, _, _, security = tool_env
        output, event = await execute(app, "from agent_tools import call\nresult = call('echo', {'value': 7})")
        assert event["type"] == "finished"
        assert event["result"]["value"] == 7
        assert event["result"]["pid"] == os.getpid() != event["worker_pid"]
        assert "unique-runtime-secret-123" not in event["result"]["secret"]
        assert calls == [7]
        assert len(output["messages"]) == 2

    @pytest.mark.parametrize(
        "call, code",
        [
            ("call('missing', {})", "TOOL_NOT_ALLOWED"),
            ("call('echo', {'value': 'wrong type'})", "INVALID_ARGUMENTS"),
            ("call('echo', {'value': 1, 'config': {}})", "INVALID_ARGUMENTS"),
        ],
    )
    async def test_rejects_before_real_tool_execution(self, tool_env, call, code):
        app, calls, _, _, security = tool_env
        program = f"from agent_tools import call, ToolCallError\ntry:\n    {call}\nexcept ToolCallError as e:\n    result = e.code"
        _, event = await execute(app, program)
        assert event["result"] == code
        assert calls == []

    @pytest.mark.parametrize("changes", [{"metadata": {"approval": {"enabled": True}}}, {"return_direct": True}])
    def test_unsupported_tools_never_enter_ptc_catalog(self, tool_env, changes):
        _, _, executor, target, security = tool_env
        executor.bind([target.model_copy(update=changes)])
        assert executor.tools == {}
        assert executor.validators == {}

    @pytest.mark.parametrize(
        "response, expected",
        [
            ('{"value": 9}', {"value": 9}),
            ("ordinary text", "ordinary text"),
            ("1764648687", 1764648687),
            ("true", True),
            ("null", None),
            ([1, 2], [1, 2]),
            ([{"type": "text", "text": "MCP result"}], [{"type": "text", "text": "MCP result"}]),
        ],
    )
    async def test_returns_are_adapted_without_codec_configuration(self, tool_env, response, expected):
        app, _, executor, target, security = tool_env
        target.func = lambda value: response
        _, event = await execute(app, "from agent_tools import call\nresult = call('echo', {'value': 9})")
        assert event["result"] == expected

    async def test_different_agent_tools_are_automatically_available(self, tool_env):
        app, calls, executor, target, security = tool_env
        other = target.model_copy(update={"name": "get-component", "func": lambda value: "button"})
        executor.bind([target, other])
        code = (
            "from agent_tools import call\n"
            "result = [call('echo', {'value': 9})['value'], call('get-component', {'value': 9})]"
        )
        _, event = await execute(app, code)
        assert event["result"] == [9, "button"] and calls == [9]

    @pytest.mark.parametrize("lazy_loading", [False, True])
    def test_render_ptc_description(self, tool_env, lazy_loading):
        _, _, executor, _, _ = tool_env
        description = render_ptc_description(executor, lazy_loading=lazy_loading)
        assert "沙箱内可调用的工具：echo" in description
        assert f"最多 {executor.settings.max_tool_calls} 次工具调用" in description
        assert ("tool_describe" in description) is lazy_loading

    def test_runtime_is_not_in_model_schema(self, tool_env):
        _, _, executor, _, security = tool_env
        schema = ExecutePythonTool(executor=executor).tool_call_schema.model_json_schema()
        assert set(schema["properties"]) == {"code", "inputs"}


class RecordingModel:
    model_name = "gpt-4o"

    def __init__(self, code):
        self.responses = [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "execute_python",
                        "id": "parent",
                        "args": {"code": code},
                    }
                ],
            ),
            AIMessage(content="done"),
        ]
        self.bound_names = []

    def invoke(self, messages, config=None, **kwargs):
        return self.responses.pop(0)

    def with_config(self, config):
        return RunnableLambda(self.invoke).with_config(config)

    def bind_tools(self, tools, **kwargs):
        self.bound_names = [tool.name for tool in tools]
        return RunnableLambda(self.invoke)


@pytest.mark.parametrize("lazy", [False, True])
async def test_react_graph_assembles_and_executes_ptc(tool_env, monkeypatch, lazy):
    from aidev_agent.core.graphs.react import graph as module

    _, calls, executor, target, security = tool_env
    monkeypatch.setitem(module.settings._resolved, "BKAI_TOOL_LAZY_LOADING_ENABLED", lazy)
    monkeypatch.setitem(module.settings._resolved, "BKAI_TOOL_LAZY_LOADING_THRESHOLD", 1)
    model = RecordingModel("from agent_tools import call\nresult = call('echo', {'value': 9})['value']")
    options = AgentExecutorKwargs(
        llm=model,
        security_settings=security,
        extra_tools=[target],
        ptc_settings=executor.settings,
        ptc_session_manager=executor.manager,
    )
    app, config = ReActAgentBuilder().set_bkai_options(options).build()
    config["configurable"]["thread_id"] = "ptc-test"
    output = await app.ainvoke({"messages": [HumanMessage(content="run code")]}, config)
    result = json.loads(next(message.content for message in output["messages"] if message.type == "tool"))
    assert result["result"] == 9 and calls == [9]
    assert "execute_python" in model.bound_names
    assert ("echo" in model.bound_names) is not lazy


@pytest.mark.parametrize("filters", [{"tool_deny": ["echo"]}, {"tool_allow": ["execute_python"]}])
async def test_agent_request_filters_still_limit_ptc_tools(tool_env, filters):
    _, calls, executor, target, security = tool_env
    code = (
        "from agent_tools import call, ToolCallError\n"
        "try:\n    result = call('echo', {'value': 9})\nexcept ToolCallError as e:\n    result = e.code"
    )
    options = AgentExecutorKwargs(
        llm=RecordingModel(code),
        security_settings=security,
        extra_tools=[target],
        ptc_settings=executor.settings,
        ptc_session_manager=executor.manager,
        execute_kwargs=ExecuteKwargs(**filters),
    )
    app, config = ReActAgentBuilder().set_bkai_options(options).build()
    config["configurable"]["thread_id"] = "ptc-filtered"
    output = await app.ainvoke({"messages": [HumanMessage(content="run code")]}, config)
    result = json.loads(next(message.content for message in output["messages"] if message.type == "tool"))
    assert result["result"] == "TOOL_NOT_ALLOWED" and calls == []


async def test_react_ptc_reuses_file_kit_and_passes_pv(local_file_kit):
    backend, storage, _ = local_file_kit
    (storage / "artifact.txt").write_text("from file-kit")
    backend._ensure_sandbox = MagicMock(wraps=backend._ensure_sandbox)
    resolver = RuntimeBackendResolver()
    resolver.register_runtime(FILE_KIT_RUNTIME, backend)
    resolver.register_alias("ptc", FILE_KIT_RUNTIME)
    settings = PtcSettings(enabled=True, wait_seconds=1)
    manager = PtcSessionManager(resolver, settings)
    code = "import os\nfrom pathlib import Path\nresult = Path(os.environ['STORAGE_PATH'], 'artifact.txt').read_text()"
    options = AgentExecutorKwargs(
        llm=RecordingModel(code),
        security_settings=SecuritySettings(),
        ptc_settings=settings,
        ptc_session_manager=manager,
        runtime_backend_resolver=resolver,
    )
    app, config = ReActAgentBuilder().set_bkai_options(options).build()
    config["configurable"]["thread_id"] = "shared-ptc"
    pv = [{"type": "paas-sbx-pv", "volume_id": "volume", "mount_path": "session"}]
    try:
        output = await app.ainvoke({"messages": [HumanMessage(content="run code")], "runtime_paas_sbx_pv": pv}, config)
    finally:
        manager.close()
    result = json.loads(next(message.content for message in output["messages"] if message.type == "tool"))
    assert result["result"] == "from file-kit"
    assert backend._ensure_sandbox.call_count > 0
    assert all(call.kwargs["state"] == {"runtime_paas_sbx_pv": pv} for call in backend._ensure_sandbox.call_args_list)
    backend.close.assert_not_called()


@pytest.fixture
def fresh_ptc_graph(fresh_file_kit, ptc_first, execute_target):
    backend, storage = fresh_file_kit
    resolver = RuntimeBackendResolver().register_runtime(FILE_KIT_RUNTIME, backend)
    settings = PtcSettings(enabled=True, wait_seconds=1)
    manager = PtcSessionManager(resolver, settings)
    resource_manager = MagicMock()
    resource_manager.get_paas_sbx_client.return_value = backend.client
    code = (
        "import os\nfrom pathlib import Path\np=Path(os.environ['STORAGE_PATH'],'shared.txt')\n"
        "result=p.read_text() if p.exists() else 'shared'\np.write_text('shared')"
    )
    model = RecordingModel(code)
    ordinary = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "execute",
                "id": "file-kit",
                "args": {
                    "target_runtime": execute_target,
                    "command": 'printf shared > "$STORAGE_PATH/shared.txt"',
                },
            }
        ],
    )
    model.responses.insert(1 if ptc_first else 0, ordinary)
    builder = (
        ReActAgentBuilder()
        .set_bkai_options(
            AgentExecutorKwargs(
                llm=model,
                security_settings=SecuritySettings(),
                ptc_settings=settings,
                ptc_session_manager=manager,
                runtime_backend_resolver=resolver,
                resource_manager=resource_manager,
                executor_info={"app_code": "original-app"},
            )
        )
        .set_enable_runtime_tool(True)
        .enable_runtime_paas(True)
        .enable_security_runtime(False)
    )
    app, config = builder.build()
    config["configurable"]["thread_id"] = "fresh-shared"
    try:
        yield app, config, backend, storage
    finally:
        manager.close()
        resolver.close()


@pytest.mark.parametrize("ptc_first", [True, False])
@pytest.mark.parametrize("execute_target", [FILE_KIT_RUNTIME, "ptc"])
async def test_first_tool_creates_pv_before_shared_sandbox(fresh_ptc_graph):
    app, config, backend, storage = fresh_ptc_graph
    output = await app.ainvoke({"messages": [HumanMessage(content="run code")]}, config)
    result = next(m for m in output["messages"] if m.type == "tool" and m.name == "execute_python")
    assert json.loads(result.content)["result"] == "shared"
    assert (storage / "shared.txt").read_text() == "shared"
    backend.client.create_agent_sandbox_volume.request.assert_called_once()
    assert (
        backend.client.create_agent_sandbox_volume.request.call_args.kwargs["path_params"]["app_code"] == "original-app"
    )
    backend.client.create_sandbox.request.assert_called_once()
    assert backend.client.create_sandbox.request.call_args.kwargs["json"]["volume_mounts"] == [
        {"volume_id": "session-volume", "mount_path": "/app/storage/session"}
    ]


@pytest.mark.parametrize("event_type", ["on_tool_end", "on_custom_event", "on_chain_end"])
async def test_internal_events_do_not_become_ui_or_history(event_type):
    from aidev_agent.core.ag_ui.agent import LangGraphAgent

    agent = LangGraphAgent.__new__(LangGraphAgent)
    event = {"event": event_type, "metadata": {"ptc_internal": True}, "data": {"output": "private data"}}
    assert [value async for value in agent._handle_single_event(event, {})] == []


async def test_code_failure_has_error_tool_status(tool_env):
    app, _, _, _, security = tool_env
    output, event = await execute(app, "raise ValueError('expected')")
    assert event["type"] == "failed"
    assert output["messages"][-1].status == "error"


@pytest.mark.parametrize("enabled", [False, True])
async def test_python_tool_results_follow_shared_redaction_setting(tool_env, enabled):
    app, _, executor, target, security = tool_env
    security.enable_tool_redaction = enabled
    executor.bind([target])
    secret = security.redaction.known_sensitive_values
    code = f"from agent_tools import call\nresult = call('echo', {{'value': 7}})['secret'] == {secret!r}"
    _, event = await execute(app, code)
    assert event["result"] is (not enabled)


async def test_python_receives_full_data_before_model_display_limits(tool_env):
    app, _, executor, target, _ = tool_env
    target.func = lambda value: {"records": list(range(15000))}
    _, event = await execute(app, "from agent_tools import call\nresult = len(call('echo', {'value': 7})['records'])")
    assert event["result"] == 15000


def test_builder_override_constructs_both_ptc_and_outer_tool_nodes(tool_env):
    _, _, executor, target, security = tool_env
    calls = []

    class Builder(ReActAgentBuilder):
        def _prepare_agent_tool_node(self, tools, **kwargs):
            calls.append((tools, kwargs.get("programmatic", False)))
            return super()._prepare_agent_tool_node(tools, **kwargs)

    Builder().set_bkai_options(
        AgentExecutorKwargs(
            llm=RecordingModel("result = 1"),
            security_settings=security,
            extra_tools=[target],
            ptc_settings=executor.settings,
            ptc_session_manager=executor.manager,
        )
    ).build()
    assert len(calls) == 2 and [programmatic for _, programmatic in calls] == [True, False]
    assert any(tool is target for tool in calls[0][0])
