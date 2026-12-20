# -*- coding: utf-8 -*-
from unittest.mock import MagicMock

import pytest
from aidev_agent.core.graphs.react.graph import ReActAgentBuilder
from aidev_agent.enums import AGENT_CAPABILITY_KEYS, AgentBuildType, AgentCapability, AgentType
from aidev_agent.packages.interrupt_manager import ASK_USER_QUESTION_TOOL_NAME
from aidev_agent.pydantic_models import AgentConfig, AgentExecutorKwargs, ExecuteKwargs
from aidev_agent.services.agent import AgentInstanceFactory
from aidev_agent.services.agent.chat import ChatCompletionAgent
from aidev_agent.services.agent.registry import ChatBuildExtras
from langgraph.checkpoint.memory import MemorySaver

EXPECTED_11_KEYS = (
    "session_steer",
    "msg_edit",
    "msg_delete",
    "msg_rebuild",
    "session_fork",
    "tool_approval",
    "tool_approval_run_as_approver",
    "memory_personal",
    "agent_sub_link",
    "prompt_collection",
    "ask_user_question",
)


def test_agent_capability_enum_keys():
    assert AGENT_CAPABILITY_KEYS == EXPECTED_11_KEYS
    assert len(AGENT_CAPABILITY_KEYS) == 11


def test_react_builder_disables_ask_user_question_orthogonal_to_mode_default():
    options = AgentExecutorKwargs(
        execute_kwargs=ExecuteKwargs(mode="default"),
        disabled_capabilities=(AgentCapability.ASK_USER_QUESTION,),
    )
    builder = ReActAgentBuilder().set_bkai_options(options)
    assert builder._enable_ask_user_question_tool is False

    model_tools, node_tools, _ = builder._prepare_agent_tools(langchain_middleware=())
    assert ASK_USER_QUESTION_TOOL_NAME not in [tool.name for tool in model_tools]
    assert ASK_USER_QUESTION_TOOL_NAME not in [tool.name for tool in node_tools]


def test_react_builder_keeps_ask_user_question_when_not_disabled():
    options = AgentExecutorKwargs(
        execute_kwargs=ExecuteKwargs(mode="default"),
        disabled_capabilities=(),
    )
    builder = ReActAgentBuilder().set_bkai_options(options)
    assert builder._enable_ask_user_question_tool is True

    model_tools, node_tools, _ = builder._prepare_agent_tools(langchain_middleware=())
    assert ASK_USER_QUESTION_TOOL_NAME in [tool.name for tool in model_tools]
    assert ASK_USER_QUESTION_TOOL_NAME in [tool.name for tool in node_tools]


@pytest.mark.parametrize(
    "disabled", [(AgentCapability.ASK_USER_QUESTION,), AgentCapability.ASK_USER_QUESTION, "ask_user_question"]
)
def test_factory_propagates_disabled_capabilities_to_chat_agent_and_executor(monkeypatch, disabled):
    agent_cls = MagicMock()
    agent_cls.get_agent_executor.return_value = (MagicMock(), {})
    rm = MagicMock()
    rm.get_agent_config.return_value = AgentConfig(
        agent_code="demo",
        agent_name="demo",
        chat_model="mock-llm",
        non_thinking_llm="mock-non-thinking",
    )

    monkeypatch.setattr(
        "aidev_agent.services.agent.chat.ChatAgentBuilder.build_chat_model",
        lambda self: MagicMock(),
    )
    monkeypatch.setattr(
        "aidev_agent.services.agent.chat.ChatAgentBuilder.build_chat_model_non_thinking",
        lambda self: MagicMock(),
    )
    monkeypatch.setattr(
        "aidev_agent.services.agent.chat.ChatAgentBuilder.build_chat_model_fast",
        lambda self: None,
    )
    monkeypatch.setattr(
        "aidev_agent.services.agent.chat.ChatAgentBuilder.build_chat_model_vision",
        lambda self: None,
    )
    monkeypatch.setattr(
        "aidev_agent.services.agent.chat.ChatAgentBuilder.build_tools",
        lambda self: [],
    )
    monkeypatch.setattr(
        "aidev_agent.services.agent.chat.ChatAgentBuilder.build_skills",
        lambda self: [],
    )
    monkeypatch.setattr(
        "aidev_agent.services.agent.chat.ChatAgentBuilder.build_subagents",
        lambda self, agent_code: [],
    )

    agent = AgentInstanceFactory.build_agent(
        agent_code="demo",
        agent_type=AgentType.CHAT,
        build_type=AgentBuildType.DIRECT,
        session_context_data=[],
        agent_cls=agent_cls,
        resource_manager=rm,
        checkpointer=MemorySaver(),
        disabled_capabilities=disabled,
    )
    assert isinstance(agent, ChatCompletionAgent)
    assert agent.disabled_capabilities == ("ask_user_question",)

    agent._get_agent([], execute_kwargs=ExecuteKwargs(mode="default"))
    assert agent_cls.get_agent_executor.call_args.kwargs["disabled_capabilities"] == ("ask_user_question",)


@pytest.mark.parametrize("value", ["ask_user_question", AgentCapability.ASK_USER_QUESTION, ["ask_user_question"]])
def test_direct_construction_keeps_whole_capability_name(value):
    assert ChatBuildExtras(disabled_capabilities=value).disabled_capabilities == ("ask_user_question",)
    assert ChatCompletionAgent(disabled_capabilities=value).disabled_capabilities == ("ask_user_question",)
    options = AgentExecutorKwargs(execute_kwargs=ExecuteKwargs(mode="default"), disabled_capabilities=value)
    assert options.disabled_capabilities == ("ask_user_question",)


def test_missing_disabled_capabilities_are_empty():
    assert ChatBuildExtras(disabled_capabilities=None).disabled_capabilities == ()


def test_chat_agent_merges_platform_disabled_capabilities():
    agent_cls = MagicMock()
    agent_cls.get_agent_executor.return_value = (MagicMock(), {})
    agent = ChatCompletionAgent(
        agent_cls=agent_cls,
        agent_info={
            "capabilities": {
                "ask_user_question": False,
                "session_fork": True,
                "msg_edit": "false",
            }
        },
        disabled_capabilities=("session_steer", "ask_user_question"),
    )

    agent._get_agent([], execute_kwargs=ExecuteKwargs(mode="default"))
    assert agent_cls.get_agent_executor.call_args.kwargs["disabled_capabilities"] == (
        "session_steer",
        "ask_user_question",
    )


def test_chat_agent_respects_platform_ask_user_question_false_without_channel_override():
    agent_cls = MagicMock()
    agent_cls.get_agent_executor.return_value = (MagicMock(), {})
    agent = ChatCompletionAgent(
        agent_cls=agent_cls,
        agent_info={"capabilities": {"ask_user_question": False}},
    )

    agent._get_agent([], execute_kwargs=ExecuteKwargs(mode="default"))
    assert agent_cls.get_agent_executor.call_args.kwargs["disabled_capabilities"] == ("ask_user_question",)
