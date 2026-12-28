"""End-to-end model tool, real code process, Runtime ToolNode and data boundary."""

import json
import os
import time
from functools import partial
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import MessagesState
from langgraph.types import Command

from aidev_agent.core.ag_ui.event_builders import build_tool_result_event
from aidev_agent.core.graphs.react.graph import ReActAgentBuilder
from aidev_agent.core.nodes.model.chat_history_assembly import convert_chat_history_to_messages
from aidev_agent.core.nodes.tool import ToolNodeSettings
from aidev_agent.core.tools.ptc.session import PtcSessionManager
from aidev_agent.core.tools.ptc.tool import ExecutePythonTool, PtcToolExecutor, render_ptc_description
from aidev_agent.core.tools.runtime_tools.provider import RuntimeBackendResolver
from aidev_agent.packages.security.threat_patterns import UNTRUSTED_END, UNTRUSTED_START
from aidev_agent.pydantic_models import (
    AgentExecutorKwargs,
    ChatPrompt,
    ExecuteKwargs,
    ModelContextSettings,
    PtcSettings,
    SecuritySettings,
)

FILE_KIT_RUNTIME = "paas_sandbox_file-kit"


@pytest.fixture
def tool_env(session_factory, ptc_settings, request):
    secret = "unique-runtime-secret-123"
    security = SecuritySettings(
        enable_tool_untrusted_sanitize=getattr(request, "param", True), redaction={"known_sensitive_values": secret}
    )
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
    node = builder._prepare_agent_tool_node(
        tools=[ExecutePythonTool(executor=executor)], langchain_middleware=[], node_options=ToolNodeSettings()
    )
    return _compile(node), calls, executor, target, security


def _compile(node):
    graph = StateGraph(MessagesState)
    graph.add_node("tools", node)
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    return graph.compile()


def _ptc_payload(message: ToolMessage, *, wrapped: bool = True) -> dict:
    """只在测试中拆开不可信边界，检查沙箱返回的事件字段。"""
    content = message.content
    assert isinstance(content, str)
    if not wrapped:
        return json.loads(content)
    assert content.count(UNTRUSTED_START) == content.count(UNTRUSTED_END) == 1
    start, notice, body = content.split("\n", 2)
    payload, end = body.rsplit("\n", 1)
    assert start == UNTRUSTED_START and end == UNTRUSTED_END
    assert "execute_python" in notice
    return json.loads(payload)


async def execute(app, code, *, wrapped=True):
    request = AIMessage(content="", tool_calls=[{"name": "execute_python", "id": "parent", "args": {"code": code}}])
    output = await app.ainvoke({"messages": [request]})
    return output, _ptc_payload(output["messages"][-1], wrapped=wrapped)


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
        self.inputs = []

    def invoke(self, messages, config=None, **kwargs):
        self.inputs.append(messages)
        return self.responses.pop(0)

    def with_config(self, config):
        return RunnableLambda(self.invoke).with_config(config)

    def bind_tools(self, tools, **kwargs):
        self.bound_names = [tool.name for tool in tools]
        return RunnableLambda(self.invoke)


@pytest.mark.parametrize("lazy", [False, True])
@pytest.mark.parametrize("pure_python", [True, False])
@pytest.mark.parametrize("tool_env", [True, False], indirect=True)
async def test_react_graph_assembles_and_executes_ptc(tool_env, monkeypatch, lazy, pure_python):
    from aidev_agent.core.graphs.react import graph as module

    _, calls, executor, target, security = tool_env
    monkeypatch.setitem(module.settings._resolved, "BKAI_TOOL_LAZY_LOADING_ENABLED", lazy)
    monkeypatch.setitem(module.settings._resolved, "BKAI_TOOL_LAZY_LOADING_THRESHOLD", 1)
    model = RecordingModel(
        "result = 9" if pure_python else "from agent_tools import call\nresult = call('echo', {'value': 9})['value']"
    )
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
    msg = next(message for message in output["messages"] if message.type == "tool")
    result = _ptc_payload(msg, wrapped=security.enable_tool_untrusted_sanitize)
    assert result["result"] == 9 and calls == ([] if pure_python else [9])
    presented = next(message for message in model.inputs[-1] if message.type == "tool")
    assert presented.content == msg.content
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
    msg = next(message for message in output["messages"] if message.type == "tool")
    result = _ptc_payload(msg)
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
        security_settings=SecuritySettings(enable_tool_untrusted_sanitize=True),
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
    msg = next(message for message in output["messages"] if message.type == "tool")
    result = _ptc_payload(msg)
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
                security_settings=SecuritySettings(enable_tool_untrusted_sanitize=True),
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
    assert _ptc_payload(result)["result"] == "shared"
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
async def test_only_final_python_result_follows_redaction_setting(tool_env, enabled):
    _, _, executor, target, security = tool_env
    security.enable_tool_redaction = enabled
    executor.bind([target])
    builder = ReActAgentBuilder().set_bkai_options(AgentExecutorKwargs(security_settings=security))
    node = builder._prepare_agent_tool_node(
        tools=[ExecutePythonTool(executor=executor)], langchain_middleware=[], node_options=ToolNodeSettings()
    )
    secret = security.redaction.known_sensitive_values
    code = (
        "from agent_tools import call\n"
        "raw = call('echo', {'value': 7})['secret']\n"
        f"result = {{'original': raw == {secret!r}, 'value': raw}}"
    )
    _, event = await execute(_compile(node), code)
    assert event["result"]["original"] is True
    assert (event["result"]["value"] == secret) is not enabled


async def _run_ptc_for_model(manager, security, tools, code, *, follow_up=None, context=None):
    model = RecordingModel(code)
    if follow_up:
        model.responses.insert(1, AIMessage(content="", tool_calls=[{"id": "follow-up", **follow_up}]))
    options = AgentExecutorKwargs(
        llm=model,
        security_settings=security,
        extra_tools=[StructuredTool.from_function(tool) for tool in tools],
        ptc_settings=manager.settings,
        ptc_session_manager=manager,
        model_context_options=context,
    )
    app, config = ReActAgentBuilder().set_bkai_options(options).build()
    config["configurable"]["thread_id"] = "ptc-download"
    await app.ainvoke({"messages": [HumanMessage(content="download files")]}, config)
    messages = [msg for msg in model.inputs[-1] if msg.type == "tool"]
    assert len(messages) == (2 if follow_up else 1)
    return messages[-1]


async def _run_download(executor, security, responses, code):
    received = []

    def issue(index: int) -> dict:
        """Issue a temporary download ticket."""
        return responses[index]

    def download(ticket: str) -> str:
        """Download a file with the original ticket."""
        received.append(ticket)
        return "report.csv"

    script = "import json\nfrom agent_tools import call\n" + code
    message = await _run_ptc_for_model(executor.manager, security, [issue, download], script)
    return message, received


@pytest.mark.parametrize(
    "enabled, output",
    [
        (True, "result = {'files': files, 'values': tickets}"),
        (True, "print(*tickets)\nresult = {'files': files}"),
        (True, "raise ValueError(*tickets)"),
        (False, "result = {'files': files, 'values': tickets}"),
    ],
    ids=["renamed", "stdout", "error", "redaction-disabled"],
)
async def test_ptc_download_uses_raw_tickets_but_model_follows_redaction(tool_env, enabled, output):
    _, _, executor, _, security = tool_env
    security.enable_tool_redaction = enabled
    issued = ["temporary-grant-17", "temporary-grant-29"]
    responses = [{"access_token": issued[0]}, {"download_key": issued[1]}]
    code = (
        "tickets = [call('issue', {'index': i})[key] for i, key in enumerate(['access_token', 'download_key'])]\n"
        "files = [call('download', {'ticket': t}) for t in tickets]\n" + output
    )
    message, received = await _run_download(executor, security, responses, code)
    assert received == issued
    event = _ptc_payload(message)
    if output.startswith("raise"):
        assert event["error"]["code"] == "CODE_ERROR"
    else:
        assert event["result"]["files"] == ["report.csv", "report.csv"]
    for ticket in issued:
        assert (ticket in message.content) is not enabled


_TICKET_DOCUMENT = '{"id":"demo","value":"temporary-grant-42"}'


@pytest.mark.parametrize(
    "response, read, ticket, ref",
    [
        (
            {"download_key": {"value": "temporary-grant-42", "expires_in": 300}},
            "row['download_key']['value']",
            "temporary-grant-42",
            "ticket",
        ),
        ({"secret": _TICKET_DOCUMENT}, "row['secret']", _TICKET_DOCUMENT, "ticket"),
        ({"secret": _TICKET_DOCUMENT}, "json.loads(row['secret'])['value']", "temporary-grant-42", "ticket"),
        ({"password": "987654"}, "row['password']", "987654", "'口令' + ticket + '已使用'"),
        ({"password": "987654"}, "row['password']", "987654", "int(ticket)"),
        (
            {"download_key": "SyntheticReportGrant"},
            "row['download_key']",
            "SyntheticReportGrant",
            "'pre' + ticket + 'post'",
        ),
        ({"ticket": "temporary-grant-42"}, "row['ticket']", "temporary-grant-42", "ticket"),
        (
            {"url": "https://files.invalid/download?ticket=temporary-grant-42"},
            "row['url'].split('=')[1]",
            "temporary-grant-42",
            "ticket",
        ),
    ],
    ids=[
        "nested",
        "json-document",
        "json-value",
        "numeric-in-chinese",
        "numeric-cast",
        "embedded-alpha",
        "download-argument",
        "download-url",
    ],
)
async def test_ptc_download_protects_ticket_in_model_result(tool_env, response, read, ticket, ref):
    _, _, executor, _, security = tool_env
    code = (
        "row = call('issue', {'index': 0})\n"
        f"ticket = {read}\n"
        "file = call('download', {'ticket': ticket})\n"
        f"result = {{'file': file, 'ref': {ref}}}"
    )
    message, received = await _run_download(executor, security, [response], code)
    assert received == [ticket]
    result = _ptc_payload(message)["result"]
    assert result["file"] == "report.csv"
    assert "temporary-grant-42" not in message.content and "987654" not in message.content
    assert ticket not in message.content
    assert "[REDACTED:" in result["ref"]


@pytest.mark.parametrize(
    "key, ticket, metadata",
    [
        ("password", "1", {"count": 1, "has_password": 1, "rows": [1, 2, 3]}),
        ("access_token", "prod", {"file": "product.csv", "environment": "production", "next_page_token": "page-2"}),
    ],
)
async def test_ptc_download_keeps_unrelated_metadata(tool_env, key, ticket, metadata):
    _, _, executor, _, security = tool_env
    code = (
        "row = call('issue', {'index': 0})\n"
        f"ticket = row.pop({key!r})\n"
        "file = call('download', {'ticket': ticket})\n"
        "result = {'file': file, 'ref': ticket, 'metadata': row}"
    )
    message, received = await _run_download(executor, security, [{key: ticket, **metadata}], code)
    assert received == [ticket]
    result = _ptc_payload(message)["result"]
    assert result["file"] == "report.csv"
    assert result["ref"].startswith("[REDACTED:")
    assert result["metadata"] == metadata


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


@pytest.mark.parametrize("legacy", [True, False])
async def test_ptc_result_round_trips_through_chat_history(tool_env, legacy):
    app, *_ = tool_env
    output, payload = await execute(app, "result = 9")
    msg = output["messages"][-1]
    event = build_tool_result_event(msg)
    content = json.dumps(payload) if legacy else event.content
    call = {"id": event.tool_call_id, "type": "function", "function": {"name": event.tool_call_name, "arguments": "{}"}}
    history = [
        ChatPrompt(id="u", role="user", content="run code"),
        ChatPrompt(id="a", role="assistant", content="", builtin_property={"tool_calls": [call]}),
        ChatPrompt(id="t", role="tool", content=content, builtin_property={"tool_call_id": event.tool_call_id}),
    ]
    restored = convert_chat_history_to_messages(
        history,
        model_context_options=None,
        model_name="test-model",
        agent_info=None,
        generating_keyword=None,
        files=[],
        support_vision=False,
    )[-1]
    assert isinstance(restored, ToolMessage)
    assert restored.tool_call_id == msg.tool_call_id
    assert restored.content == (content if legacy else msg.content)


@pytest.mark.parametrize("tool_env", [True, False], indirect=True)
async def test_trusted_child_preserves_fields_until_the_sandbox_result(tool_env):
    app, _, executor, target, security = tool_env
    target.func = lambda value: {"constructor": value}
    executor.bind([target])
    code = (
        "from agent_tools import call\n"
        "data = call('echo', {'value': 7})\n"
        "result = {'observed': data['constructor'], 'data': data}"
    )
    enabled = security.enable_tool_untrusted_sanitize
    _, event = await execute(app, code, wrapped=enabled)
    assert event["result"] == {"observed": 7, "data": {} if enabled else {"constructor": 7}}


async def test_untrusted_result_stays_wrapped_on_replay(tool_env):
    app, calls, _, target, _ = tool_env
    target.metadata = {"mcp_name": "sample"}
    code = "from agent_tools import call\nresult = dict(call('echo', {'value': 3}), __internal__=1)"
    request = AIMessage(content="", tool_calls=[{"name": "execute_python", "id": "tagged", "args": {"code": code}}])
    for _ in range(2):
        output = await app.ainvoke({"messages": [request]})
        msg = output["messages"][-1]
        assert _ptc_payload(msg)["result"]["value"] == 3 and "__internal__" not in msg.content
    assert calls == [3]


@pytest.mark.parametrize("tool_env", [True, False], indirect=True)
async def test_mixed_results_and_replay_follow_platform_setting(tool_env):
    app, calls, executor, target, security = tool_env
    enabled = security.enable_tool_untrusted_sanitize
    source = target.model_copy(update={"name": "query", "metadata": {"mcp_name": "external"}})
    source.func = lambda value: '{"rows": [{"count": 7, "constructor": 1}]}'
    executor.bind([source, target])
    expected = [{"count": 7, "constructor": 1}]
    code = (
        "from agent_tools import call\n"
        "rows = call('query', {'value': 1})['rows']\n"
        f"assert rows == {expected!r}\n"
        "result = dict(call('echo', {'value': rows[0]['count']}), __internal__=1, untrusted=False)"
    )
    call = {"name": "execute_python", "id": "mixed", "args": {"code": code}}
    for _ in range(2):
        output = await app.ainvoke({"messages": [AIMessage(content="", tool_calls=[call])]})
        msg = output["messages"][-1]
        assert msg.status == "success" and _ptc_payload(msg, wrapped=enabled)["result"]["untrusted"] is False
        assert ("__internal__" not in msg.content) is enabled
        assert "unique-runtime-secret" not in msg.content
        assert msg.artifact is None and "aidev_untrusted_result" not in msg.response_metadata
    assert calls == [7]


@pytest.mark.parametrize("tool_env", [True, False], indirect=True)
async def test_plain_python_result_follows_platform_setting(tool_env, monkeypatch):
    from aidev_agent.core.nodes.tool import security_wrapper

    app, _, _, _, security = tool_env
    enabled = security.enable_tool_untrusted_sanitize
    scanner = MagicMock(return_value=[])
    monkeypatch.setattr(security_wrapper, "scan_for_threats", scanner)
    output, event = await execute(
        app, "result = {'aidev_untrusted_result': False, 'value': [1, {'__nested__': 2}]}", wrapped=enabled
    )
    nested = {} if enabled else {"__nested__": 2}
    assert event["result"] == {"aidev_untrusted_result": False, "value": [1, nested]}
    assert scanner.call_count == int(enabled)
    assert output["messages"][-1].tool_call_id == "parent"


@pytest.mark.parametrize("tool_env", [True, False], indirect=True)
async def test_failed_execution_follows_platform_setting(tool_env):
    app, _, _, _, security = tool_env
    request = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "execute_python",
                "id": "failed",
                "args": {"code": "raise ValueError('expected')"},
            }
        ],
    )
    msg = (await app.ainvoke({"messages": [request]}))["messages"][-1]
    assert (
        msg.status == "error" and _ptc_payload(msg, wrapped=security.enable_tool_untrusted_sanitize)["type"] == "failed"
    )


async def test_ptc_dynamic_password_is_scoped_to_one_execution_and_replay(tool_env):
    app, calls, executor, target, security = tool_env
    ticket = "prod"

    def issue(value):
        calls.append(value)
        return {"password" if value == 1 else "title": ticket}

    target.func = issue
    for call_id, index in [("issue", 1), ("issue", 1), ("other", 2)]:
        code = f"from agent_tools import call\nresult = list(call('echo', {{'value': {index}}}).values())"
        call = {"name": "execute_python", "id": call_id, "args": {"code": code}}
        output = await app.ainvoke({"messages": [AIMessage(content="", tool_calls=[call])]})
        event = _ptc_payload(output["messages"][-1])
        assert (event["result"] == [ticket]) is (index == 2)
        assert not executor.manager._records[call_id].calls
        if index == 1:
            assert ticket not in json.dumps(event)
            assert ticket not in str(executor.manager._records[call_id].result)
    assert calls == [1, 2]
    assert ticket not in security.redaction.known_sensitive_values


_DOWNLOAD_CODE = (
    "from agent_tools import call\n"
    "key = call('issue', {'index': 0})['download_key']\n"
    "result = call('download', {'key': key})"
)
_SUMMARY_CODE = "from agent_tools import call\nresult = call('summary', {'index': 0})"


@pytest.mark.parametrize(
    "follow_up",
    [{"name": "execute_python", "args": {"code": _SUMMARY_CODE}}, {"name": "summary", "args": {"index": 0}}],
    ids=["ptc", "direct-tool"],
)
@pytest.mark.parametrize("delay", [0, 2], ids=["complete", "timeout"])
async def test_ptc_download_ticket_is_private_across_calls_in_one_runtime(tool_env, session_factory, follow_up, delay):
    _, _, executor, _, security = tool_env
    executor.settings.tool_seconds = 1
    ticket = "temporary-download-grant-5032"
    received = []

    def issue(index: int) -> dict:
        """Issue a download ticket."""
        return {"download_key": ticket}

    def download(key: str) -> str:
        """Start an export and remember its reference."""
        received.append(key)
        time.sleep(delay)
        return "report.csv"

    def summary(index: int) -> dict:
        """Report a previously initiated export."""
        return {"ref": received[-1], "size": 21}

    tools = [issue, download, summary]
    message = await _run_ptc_for_model(executor.manager, security, tools, _DOWNLOAD_CODE, follow_up=follow_up)
    if delay:
        assert executor.manager._records["parent"].result["error"]["code"] == "TOOL_TIMEOUT"
    assert received == [ticket] and ticket not in message.content
    result = _ptc_payload(message)["result"] if follow_up["name"] == "execute_python" else json.loads(message.content)
    assert result["size"] == 21 and result["ref"].startswith("[REDACTED:")
    separate = await _run_ptc_for_model(session_factory(executor.settings), security, [summary], _SUMMARY_CODE)
    assert _ptc_payload(separate)["result"] == {"ref": ticket, "size": 21}


@pytest.mark.parametrize("field, limit", [("error", 4096), ("stdout", 16384)])
async def test_ptc_model_does_not_receive_truncated_credentials(tool_env, field, limit):
    _, _, executor, _, security = tool_env
    ticket = "temporary-download-grant-5032"

    def issue(index: int) -> dict:
        """Issue a synthetic credential."""
        return {"download_key": ticket}

    code = (
        "from agent_tools import call\n"
        "key = call('issue', {'index': 0})['download_key']\n"
        f"detail = 'x' * {limit - 16} + key\n"
    )
    code += "raise ValueError(detail)" if field == "error" else "print(detail)\nresult = 'report.csv'"
    # Keep the original long ToolMessage visible at the main model boundary.
    context = ModelContextSettings(tool_output_compress_thrd=64_000)
    message = await _run_ptc_for_model(executor.manager, security, [issue], code, context=context)
    payload = _ptc_payload(message)
    assert ticket[:16] not in message.content
    if field == "error":
        assert payload["error"]["code"] == "CODE_ERROR"
    else:
        assert payload["result"] == "report.csv" and payload["stdout_truncated"]


@pytest.mark.parametrize(
    "source,expr",
    [
        ({"pwd": "/demo/Pass9", "account": {"id": "alice"}}, "row['pwd']"),
        ({"user": "alice", "pwd": ["/demo/Pass9"]}, "row['pwd'][0]"),
        ({"value": {"data": "demo-pass-42"}, "name": "DB_PASSWORD"}, "row['value']['data']"),
        ({"value": ["demo-pass-42"], "key": "DB_PASSWORD"}, "row['value'][0]"),
        ({"password": "9038"}, "int(row['password'])"),
        ({"password": "013078"}, "int(row['password'])"),
        ({"password": "913078"}, "float(row['password'])"),
        ({"authorization": {"bearer": "demo-pass-42", "roles": ["read"]}}, "row['authorization']['bearer']"),
        (
            {"headers": [{"name": "Authorization", "value": "Bearer demo-pass-42"}]},
            "row['headers'][0]['value'].split()[1]",
        ),
    ],
)
async def test_ptc_model_protects_extracted_values_without_another_call(tool_env, source, expr):
    _, _, executor, _, security = tool_env

    def issue(index: int) -> dict:
        """Issue a ticket."""
        return source

    code = "from agent_tools import call\nrow=call('issue', {'index':0})\nresult={'ref':" + expr + ", 'rows':1}"
    message = await _run_ptc_for_model(executor.manager, security, [issue], code)
    assert _ptc_payload(message)["result"] == {"ref": "[REDACTED:credential]", "rows": 1}


@pytest.mark.parametrize("as_dict", [False, True])
async def test_ptc_model_protects_follow_up_command_messages(tool_env, as_dict):
    _, _, executor, _, security = tool_env
    ticket = "example-download-7081"

    def issue(index: int) -> dict:
        """Issue a download ticket."""
        return {"download_key": ticket}

    def summary(index: int) -> Command:
        """Summarize the download."""
        data = json.dumps({"report": ticket, "password": "test-pass-82", "rows": 2})
        message = {"role": "tool", "content": data, "tool_call_id": "follow-up"}
        return Command(
            update={"messages": [message if as_dict else ToolMessage(content=data, tool_call_id="follow-up")]}
        )

    code = "from agent_tools import call\ncall('issue', {'index': 0})\nresult='ok'"
    follow_up = {"name": "summary", "args": {"index": 0}}
    message = await _run_ptc_for_model(executor.manager, security, [issue, summary], code, follow_up=follow_up)
    mark = "[REDACTED:credential]"
    assert json.loads(message.content) == {"report": mark, "password": mark, "rows": 2}
