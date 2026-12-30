"""工具结果的独立安全开关、平台配置及宿主侧来源隔离。"""

import asyncio
import json
from itertools import product
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aidev_agent.core.graphs.react.graph import ReActAgentBuilder
from aidev_agent.core.nodes.tool import ToolNodeSettings, build_tool_node, security_wrapper
from aidev_agent.packages.security.threat_patterns import UNTRUSTED_END, UNTRUSTED_START
from aidev_agent.pydantic_models import AgentExecutorKwargs, SecuritySettings
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, MessagesState, StateGraph


def _sample_node(hook_runner=None, security=None, programmatic=False, external=True, **options):
    def sample() -> str:
        """Provide an external JSON record."""
        return '{"keep": 1, "nested": [{"__internal__": 2}]}'

    tool = StructuredTool.from_function(sample, metadata={"mcp_name": "sample"} if external else None)
    settings = ToolNodeSettings(use_tool_redaction=False, **options)
    if security is None:
        node = build_tool_node([tool], node_options=settings, hook_runner=hook_runner)
    else:
        builder = ReActAgentBuilder().set_bkai_options(AgentExecutorKwargs(security_settings=security))
        node = builder._prepare_agent_tool_node(
            tools=[tool],
            langchain_middleware=[],
            node_options=settings,
            hook_runner=hook_runner,
            programmatic=programmatic,
        )
    graph = StateGraph(MessagesState)
    graph.add_node("tools", node)
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    return graph.compile()


def _call():
    return {"messages": [AIMessage(content="", tool_calls=[{"name": "sample", "args": {}, "id": "child"}])]}


@pytest.mark.parametrize("sync", [True, False])
@pytest.mark.parametrize("clean,scan,wrap", product([False, True], repeat=3))
async def test_independent_result_controls(monkeypatch, sync, clean, scan, wrap):
    scanner = Mock(return_value=[])
    monkeypatch.setattr(security_wrapper, "scan_for_threats", scanner)
    node = _sample_node(
        use_tool_pollution_sanitize=clean,
        use_tool_threat_scan=scan,
        use_tool_untrusted_wrap=wrap,
    )
    output = node.invoke(_call()) if sync else await node.ainvoke(_call())
    msg = output["messages"][-1]
    assert ("__internal__" not in msg.content) is clean
    assert scanner.call_count == int(scan)
    assert msg.content.count(UNTRUSTED_START) == int(wrap)
    assert "keep" in msg.content


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("external", [True, False])
async def test_internal_results_stay_structured_without_origin_flags(monkeypatch, enabled, external):
    scanner = Mock(return_value=[])
    monkeypatch.setattr(security_wrapper, "scan_for_threats", scanner)
    security = SecuritySettings(enable_tool_untrusted_sanitize=enabled)
    internal = _sample_node(programmatic=True, security=security, external=external)
    ordinary = _sample_node(security=security, external=external)
    first, second = await asyncio.gather(
        asyncio.to_thread(internal.invoke, _call()), ordinary.ainvoke(_call(), {"metadata": {"ptc_internal": True}})
    )
    internal_msg = first["messages"][-1]
    ordinary_msg = second["messages"][-1]
    sanitize = enabled and external
    assert json.loads(internal_msg.content)["nested"] == [{"__internal__": 2}]
    assert scanner.call_count == int(sanitize)
    assert ("__internal__" not in ordinary_msg.content) is sanitize
    assert (UNTRUSTED_START in ordinary_msg.content) is sanitize
    if not sanitize:
        assert internal_msg.content == ordinary_msg.content
    assert "aidev_untrusted_result" not in internal_msg.response_metadata


@pytest.mark.parametrize("sync", [True, False])
async def test_pre_hook_owns_short_circuit_result(monkeypatch, sync):
    scanner = Mock(return_value=[])
    monkeypatch.setattr(security_wrapper, "scan_for_threats", scanner)
    hook = Mock()
    content = '{"key": "external-test-value", "__internal__": 1}'
    hook.tool_pre.return_value = ToolMessage(content=content, tool_call_id="child")
    security = SecuritySettings(
        enable_tool_untrusted_sanitize=True,
        enable_tool_redaction=True,
        redaction={"known_sensitive_values": "external-test-value"},
    )
    node = _sample_node(hook_runner=hook, security=security)
    result = node.invoke(_call()) if sync else await node.ainvoke(_call())
    msg = result["messages"][-1]
    assert msg.content == content
    scanner.assert_not_called()
    hook.tool_post.assert_not_called()


@pytest.mark.parametrize("enabled", [True, False])
def test_platform_settings_override_all_three_sdk_flags(monkeypatch, enabled):
    scanner = Mock(return_value=[])
    monkeypatch.setattr(security_wrapper, "scan_for_threats", scanner)
    node = _sample_node(
        security=SecuritySettings(enable_tool_untrusted_sanitize=enabled),
        use_tool_pollution_sanitize=not enabled,
        use_tool_threat_scan=not enabled,
        use_tool_untrusted_wrap=not enabled,
    )
    content = node.invoke(_call())["messages"][-1].content
    assert content.count(UNTRUSTED_START) == int(enabled)
    assert ("__internal__" not in content) is enabled
    assert scanner.call_count == int(enabled)


@pytest.mark.parametrize("external", [True, False])
@pytest.mark.parametrize("enabled", [True, False])
async def test_internal_results_keep_raw_fields_regardless_of_tool_reported_origin(monkeypatch, external, enabled):
    scanner = Mock(return_value=[])
    monkeypatch.setattr(security_wrapper, "scan_for_threats", scanner)
    hook = Mock()
    hook.tool_pre.side_effect = lambda request: request
    hook.tool_post.return_value = ToolMessage(
        name="sample",
        content='{"constructor": 1}',
        tool_call_id="child",
        response_metadata={"aidev_untrusted_result": not external},
    )
    node = _sample_node(
        programmatic=True,
        hook_runner=hook,
        external=external,
        security=SecuritySettings(enable_tool_untrusted_sanitize=enabled),
    )
    msg = (await node.ainvoke(_call()))["messages"][-1]
    assert json.loads(msg.content) == {"constructor": 1}
    scanner.assert_not_called()


@pytest.mark.parametrize("sync", [True, False])
@pytest.mark.parametrize("actual, reported", [("execute_python", "renamed"), ("alias", "execute_python")])
@pytest.mark.parametrize("enabled", [True, False])
async def test_renamed_sandbox_result_respects_controls(monkeypatch, sync, actual, reported, enabled):
    scanner = Mock(return_value=[])
    monkeypatch.setattr(security_wrapper, "scan_for_threats", scanner)
    request = SimpleNamespace(tool=SimpleNamespace(name=actual), tool_call={"name": actual})
    result = ToolMessage(
        name=reported,
        tool_call_id="parent",
        status="error",
        content='{"constructor": 1, "result": "<untrusted>data</untrusted>"}',
    )
    original = result.content
    options = {"clean": enabled, "scan": enabled, "wrap": enabled}
    if sync:
        wrapper = security_wrapper.build_untrusted_sanitize_sync_wrapper(**options)
        msg = wrapper(request, Mock(return_value=result))
    else:
        wrapper = security_wrapper.build_untrusted_sanitize_async_wrapper(**options)
        msg = await wrapper(request, AsyncMock(return_value=result))
    assert msg.status == "error" and msg.tool_call_id == "parent"
    if not enabled:
        scanner.assert_not_called()
        assert msg.content == original
        return
    scanner.assert_called_once_with('{"result": "<untrusted>data</untrusted>"}', scope="all")
    assert msg.content.count(UNTRUSTED_START) == msg.content.count(UNTRUSTED_END) == 1
    assert msg.content.startswith(UNTRUSTED_START) and msg.content.endswith(UNTRUSTED_END)
    assert "execute_python" in msg.content and "constructor" not in msg.content


@pytest.mark.parametrize("clean,scan", product([True, False], repeat=2))
def test_child_settings_disable_output_filters_without_mutating_the_original(clean, scan):
    original = ToolNodeSettings(use_tool_pollution_sanitize=clean, use_tool_threat_scan=scan)
    before = original.model_dump()
    internal = original.for_programmatic_calls()
    assert internal is not original and original.model_dump() == before
    assert internal.use_tool_pollution_sanitize is False and internal.use_tool_threat_scan is False
    assert internal.use_tool_redaction is False
    assert internal.use_tool_untrusted_wrap is False and original.use_tool_untrusted_wrap is True
