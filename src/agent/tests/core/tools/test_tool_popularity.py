from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from aidev_agent.config import settings
from aidev_agent.core.graphs.react.graph import ReActAgentBuilder
from aidev_agent.core.tools.ptc.tool import PTC_TOOL_NAME
from aidev_agent.core.tools.tool_lazy_loading.popularity import ToolUsage
from aidev_agent.pydantic_models import AgentExecutorKwargs, ExecuteKwargs, PtcSettings, SecuritySettings
from aidev_agent.services.agent.chat import ChatCompletionAgent
from tests.core.interrupt.test_ask_user_question_interrupt_trigger import (
    _ask_user_question_tool_call,
    _FakeToolCallingLLM,
)


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setitem(settings._resolved, "BKAI_TOOL_POPULARITY_ENABLED", True)
    monkeypatch.setitem(settings._resolved, "BKAI_TOOL_LAZY_LOADING_ENABLED", True)
    monkeypatch.setitem(settings._resolved, "BKAI_TOOL_LAZY_LOADING_THRESHOLD", 5)


@pytest.mark.parametrize("winner", ["TaskCreate", "business"])
@pytest.mark.parametrize("deny_ask", [True, False])
def test_remaining_tools_share_budget_after_pinning(enabled, winner, deny_ask):
    store = Mock()
    store.get_scores.return_value = {"denied": 100, PTC_TOOL_NAME: 80, winner: 5, "other": 1}
    usage = ToolUsage(store, "demo")
    options = AgentExecutorKwargs(
        security_settings=SecuritySettings(),
        tool_usage=usage,
        execute_kwargs=ExecuteKwargs(tool_deny=["ask_user_question"] if deny_ask else []),
    )
    builder = ReActAgentBuilder().set_bkai_options(options).enable_task()
    builder._ptc_settings = PtcSettings(enabled=True)
    external = [StructuredTool.from_function(lambda: "ok", name=n, description=n) for n in ("business", "other")]
    tools, _, catalog = builder._prepare_agent_tools(extra_tools=external, langchain_middleware=[])
    bound = {t.name for t in tools if not catalog.is_deferred(t.name)}
    assert bound == {winner, "other" if deny_ask else "ask_user_question", PTC_TOOL_NAME, "tool_describe", "tool_call"}
    assert catalog.executable(winner).name == winner
    assert "error" in catalog.describe([winner])[0]
    assert catalog.executable(PTC_TOOL_NAME) is catalog.executable("denied") is None


@pytest.mark.parametrize("budget, expected", [(4, {"business", "other"}), (7, {"other"}), (8, set())])
def test_pinned_tools_reserve_slots_and_skip_usage(budget, expected):
    pinned = {"execute_python", "ask_user_question", "activate_skill", "read_file", "execute", "knowledge_retrieval"}
    store = Mock()
    store.get_scores.return_value = {"execute": 100, "business": 5, "other": 1}
    usage = ToolUsage(store, "demo")
    builtin = [SimpleNamespace(name=n) for n in pinned]
    external = [SimpleNamespace(name=n) for n in ("business", "other")]
    catalog = usage.select(external, builtin, budget)
    assert {t.name for t in catalog.deferred()} == expected
    for name in pinned:
        assert catalog.executable(name) is None
        assert "error" in catalog.describe([name])[0]
        usage.wrap(
            SimpleNamespace(tool_call={"name": name}), Mock(return_value=ToolMessage(content="ok", tool_call_id=name))
        )
    usage.flush()
    store.record_usage.assert_not_called()


@pytest.mark.parametrize("abort", [False, True])
def test_count_once_at_release(abort):
    store = Mock()
    store.get_scores.return_value = {}
    agent = ChatCompletionAgent()
    usage = agent._tool_usage = ToolUsage(store, "demo")
    usage.select([SimpleNamespace(name=n) for n in ("ok", "failed", "TaskCreate")], [], 3)
    for name in ("ok", "failed", "ok", "tool_describe", "TaskCreate"):
        status = "error" if name == "failed" else "success"
        result = ToolMessage(content="result", tool_call_id=name, status=status)
        if name == "TaskCreate":
            result = Command(update={"messages": [result]})
        usage.wrap(SimpleNamespace(tool_call={"name": name}), Mock(return_value=result))
    store.record_usage.assert_not_called()
    if abort:
        agent.event_handler = Mock()
        agent.event_handler.set_streaming_finished.side_effect = RuntimeError()
        with pytest.raises(RuntimeError):
            agent._on_complete()
    else:
        agent.release_resources()
    agent.release_resources()
    assert agent._tool_usage is None
    store.record_usage.assert_called_once_with("demo", {"ok", "TaskCreate"})


@pytest.mark.asyncio
async def test_pinned_ask_user_resumes_after_ranking_changes(enabled):
    saver, store = MemorySaver(), Mock()
    config = {"configurable": {"thread_id": "proxy-question"}}

    def build(hot, response):
        store.get_scores.return_value = {hot: 5}
        usage = ToolUsage(store, "demo")
        options = AgentExecutorKwargs(security_settings=SecuritySettings(), tool_usage=usage)
        builder = ReActAgentBuilder().set_llm(_FakeToolCallingLLM([response])).set_bkai_options(options)
        graph, _ = builder.enable_task().set_checkpointer(saver).build()
        return graph, usage

    graph, _ = build("TaskCreate", _ask_user_question_tool_call())
    await graph.ainvoke({"messages": [HumanMessage(content="请选择环境")]}, config)
    assert (await graph.aget_state(config)).next == ("tools",)
    resumed, usage = build("TaskList", AIMessage(content="done"))
    result = await resumed.ainvoke(
        Command(resume={"answers": [{"question": "请选择部署环境", "answer": [{"label": "生产环境"}]}]}), config
    )
    answer = next(m for m in result["messages"] if m.type == "tool")
    assert answer.name == "ask_user_question" and "生产环境" in str(answer.content)
    usage.flush()
    store.record_usage.assert_not_called()


@pytest.mark.asyncio
async def test_pinned_skill_and_proxy_task_update(enabled, tmp_path):
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo/SKILL.md").write_text("---\nname: demo\ndescription: demo\n---\nRead these instructions.")
    store = Mock()
    store.get_scores.return_value = {"TaskList": 8}
    usage = ToolUsage(store, "demo")
    response = AIMessage(
        content="",
        tool_calls=[
            {"name": "activate_skill", "id": "skill", "args": {"skill_name": "demo"}},
            {
                "name": "tool_call",
                "id": "create",
                "args": {"name": "TaskCreate", "arguments": {"subject": "test", "description": "create task"}},
            },
        ],
    )
    options = AgentExecutorKwargs(security_settings=SecuritySettings(), tool_usage=usage)
    builder = ReActAgentBuilder().set_llm(_FakeToolCallingLLM([response])).set_bkai_options(options)
    graph, cfg = builder.enable_task().set_enable_skills(True).set_skill_sources([str(tmp_path)]).build()
    result = await graph.ainvoke({"messages": [HumanMessage(content="demo")]}, cfg)
    assert result["task_list"][0].subject == "test"
    assert any("Read these instructions" in str(m.content) for m in result["messages"] if m.type == "tool")
    usage.flush()
    store.record_usage.assert_called_once_with("demo", {"TaskCreate"})


@pytest.mark.parametrize("retained", [False, True])
def test_removed_tool_is_neither_described_nor_executable(retained):
    store = Mock()
    store.get_scores.return_value = {"removed": 100, "kept": 1}
    current = [SimpleNamespace(name="added")]
    if retained:
        current.append(SimpleNamespace(name="kept"))
    catalog = ToolUsage(store, "demo").select(current, [], budget=1)
    assert [t.name for t in catalog.deferred()] == ["added"]
    assert catalog.executable("removed") is None
    assert "error" in catalog.describe(["removed"])[0]
    assert catalog.executable("added") is current[0]
    assert catalog.is_deferred("added")


def test_preload_construction_failure_falls_back_to_builtins():
    from aidev_agent.core.tools.tool_lazy_loading.catalog import LazyToolCatalog

    store = Mock()
    store.get_scores.return_value = {"hot": 10}
    usage = ToolUsage(store, "demo")

    def build(**kwargs):
        if "hot" in kwargs["preloaded_names"]:
            raise RuntimeError("cannot preload")
        return LazyToolCatalog(**kwargs)

    with patch("aidev_agent.core.tools.tool_lazy_loading.popularity.LazyToolCatalog", side_effect=build):
        catalog = usage.select([SimpleNamespace(name="hot")], [SimpleNamespace(name="builtin")], budget=1)
    assert catalog.is_deferred("hot") and not catalog.is_deferred("builtin")
    usage.wrap(
        SimpleNamespace(tool_call={"name": "hot"}), Mock(return_value=ToolMessage(content="ok", tool_call_id="id"))
    )
    usage.flush()
    store.record_usage.assert_not_called()


@pytest.mark.parametrize("collect", [False, True])
@pytest.mark.parametrize("early_close", [False, True])
def test_producer_exit_does_not_release_session_resources(collect, early_close):
    ptc, resolver, usage = Mock(), Mock(), Mock()
    agent = ChatCompletionAgent(ptc_session_manager=ptc, runtime_backend_resolver=resolver)
    agent._tool_usage = usage if collect else None
    with patch("aidev_agent.services.agent.chat.async_to_sync_generator", return_value=iter(["chunk"])):
        producer = agent._build_resume_aware_producer(Mock(), Mock(), agent_e=None, cfg=None, resume=False)
        assert next(producer) == "chunk"
        usage.flush.assert_not_called()
        if early_close:
            producer.close()
        else:
            assert list(producer) == []

    assert agent._tool_usage is None
    assert usage.flush.call_count == int(collect)
    ptc.close.assert_not_called()
    resolver.close.assert_not_called()
    agent._on_complete()
    ptc.close.assert_called_once_with()
    resolver.close.assert_called_once_with()
    assert usage.flush.call_count == int(collect)
