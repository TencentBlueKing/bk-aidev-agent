import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from ag_ui.core import (
    CustomEvent,
    EventType,
    RunErrorEvent,
    RunFinishedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import ToolException, tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph.message import add_messages
from openai import RateLimitError

from aidev_agent.config import settings
from aidev_agent.core.ag_ui.aidev_agent import AidevAGUIAgent
from aidev_agent.core.ag_ui.events import ExtendToolCallResultEvent
from aidev_agent.core.ag_ui.types import CustomMessageType, SessionPersistenceEventNames
from aidev_agent.core.nodes.model.chat_history_assembly import (
    _filter_unmatched_tool_calls,
    _remove_reference_doc,
    convert_chat_history_to_messages,
    inject_role_system,
)
from aidev_agent.enums import AgentBuildType, PromptRole
from aidev_agent.enums import AgentType as AT
from aidev_agent.packages.interrupt_manager import (
    ASK_USER_QUESTION_REASON,
    ASK_USER_QUESTION_SKIPPED_CONTENT,
    TOOL_APPROVAL_REASON,
    AskUserQuestionHandler,
    InterruptReason,
)
from aidev_agent.packages.interrupt_manager.processor import InterruptProcessor
from aidev_agent.packages.langchain_core.models.llm_gateway import ChatModel
from aidev_agent.packages.langchain_core.models.mock import MockChatModel, MockResponse
from aidev_agent.packages.langchain_core.retrievers.bk_retriever import BkRetriever
from aidev_agent.packages.resource_manager.base import BaseResourceManager
from aidev_agent.pydantic_models import (
    AgentConfig,
    ChatPrompt,
    ExecuteKwargs,
    KnowledgeSettings,
    ModelContextSettings,
)
from aidev_agent.services.agent import ChatCompletionAgent
from aidev_agent.services.agent.chat import ChatAgentBuilder, _session_pv_mounts
from aidev_agent.services.agent.factory import AgentInstanceFactory
from aidev_agent.services.agent.registry import AgentBuildContext, ChatBuildExtras
from aidev_agent.services.event_handlers.base import BaseSessionWriter
from aidev_agent.services.messages_handler.streaming_helper import GeneratorStreamingHelper
from aidev_agent.services.sandbox_pv_files import SandboxFileServerError
from aidev_agent.utils.event import RunId


class _ConcreteWriter(BaseSessionWriter):
    """可实例化的测试用 Writer，记录回写内容以便断言"""

    def __init__(self, session_code: str = "test_session", **kwargs):
        super().__init__(session_code=session_code, **kwargs)
        self._created_contents: list[dict] = []

    @property
    def is_cancelled(self) -> bool:
        """返回是否已被取消（只读）"""
        return self._is_cancelled

    @property
    def created_contents(self) -> tuple[dict, ...]:
        """返回已创建内容的只读副本"""
        return tuple(self._created_contents)

    def _do_create_content(self, payload: dict, headers: dict) -> int | None:
        self._created_contents.append(payload)
        return len(self._created_contents)

    def _do_update_content(self, content_id: int, payload: dict, headers: dict) -> None:
        pass


class _RecordingEventWriter(BaseSessionWriter):
    """记录收到的所有事件的测试 writer。"""

    def __init__(self, session_code: str = "test_session", **kwargs):
        super().__init__(session_code=session_code, **kwargs)
        self.events: list[CustomEvent] = []

    def __call__(self, event, **kwargs):
        self.events.append(event)

    def _do_create_content(self, payload: dict, headers: dict) -> int | None:
        return 1

    def _do_update_content(self, content_id: int, payload: dict, headers: dict) -> None:
        pass


class _FailOnceCancelledWriter(_ConcreteWriter):
    """首次取消消息写入失败，用于验证终态写入可重试。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._failed_once = False

    def _do_create_content(self, payload: dict, headers: dict) -> int | None:
        if not self._failed_once:
            self._failed_once = True
            raise RuntimeError("transient persistence failure")
        return super()._do_create_content(payload, headers)


@pytest.mark.parametrize("spawned_by, expected", [(None, 0), ("parent", 3)])
def test_spawn_limit_is_final_before_graph_assembly(monkeypatch, spawned_by, expected):
    agent = ChatCompletionAgent(max_spawn_depth=0)
    execute_kwargs = ExecuteKwargs(spawned_by=spawned_by, max_spawn_depth=3)
    sentinel = RuntimeError("stop after checking assembly parameters")

    def capture_build(self, messages, *, execute_kwargs):
        assert execute_kwargs.max_spawn_depth == expected
        assert execute_kwargs.tool_allow == execute_kwargs.tool_deny == []
        raise sentinel

    monkeypatch.setattr(ChatCompletionAgent, "_update_aidev_agent_header", lambda *args: None)
    monkeypatch.setattr(ChatCompletionAgent, "_get_agent", capture_build)
    with pytest.raises(RuntimeError) as caught:
        agent._execute([HumanMessage(content="hi")], execute_kwargs)
    assert caught.value is sentinel


def test_cancelled_message_write_retries_after_transient_failure():
    writer = _FailOnceCancelledWriter()

    writer._write_cancelled_messages("")

    assert writer._cancelled_messages_written is False
    writer._write_cancelled_messages("")

    assert writer._cancelled_messages_written is True
    assert [content["content"] for content in writer.created_contents] == [writer.PAUSED_CONTENT_MESSAGE]


def assert_content_type_equal(results: list[dict], event_type: EventType, content: str):
    contents = []
    for each in results:
        if each["type"] == event_type:
            contents.append(each["delta"])
    assert "".join(contents) == content


def assert_custom_event_exists(results: list[dict], custom_message_type: CustomMessageType) -> dict:
    """断言指定的自定义消息类型存在于 results 中并返回该事件

    Args:
        results: 事件结果列表
        custom_message_type: 自定义消息类型枚举

    Returns:
        找到的第一个匹配事件

    Raises:
        AssertionError: 如果未找到匹配的事件
    """
    matched_events = [
        e for e in results if e.get("type") == EventType.CUSTOM and e.get("name") == custom_message_type.value
    ]
    assert len(matched_events) > 0, f"应该有 {custom_message_type.value} 事件"
    return matched_events[0]


@tool
def get_weather(location: str) -> str:
    """获取指定地点的天气预报"""
    return f"天气预报：{location}, 多云，25度，湿度60%。"


@tool
def get_weather_error(location: str) -> str:
    """获取指定地点的天气预报"""
    raise ToolException("天气预报获取失败")


@tool
def slow_task(seconds: float = 1.0) -> str:
    """模拟耗时任务，用于主动停止测试"""
    time.sleep(seconds)
    return "任务执行完毕"


class TestCommonAgentChatStreaming:
    """测试聊天代理的流式响应功能"""

    def test_basic_chat(self):
        """case 1: 基础聊天测试"""
        llm = MockChatModel(
            responses=["你好\n我可以帮你什么?"],
            reasoning_contents=["用户希望我帮他复述一下上下文"],
            stream_chunk_size=2,
        )
        agent = ChatCompletionAgent(
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[
                ChatPrompt(
                    id="1",
                    role="system",
                    content="You are a professional translator, please help translate the user input to English.",
                ),
                ChatPrompt(id="2", role="user", content="안녕하세요"),
                ChatPrompt(id="3", role="assistant", content="Hello, how can I help you?"),
                ChatPrompt(id="4", role="user", content="复述一下上下文的内容"),
            ],
        )
        results = []
        for each in agent.execute(ExecuteKwargs(stream=True)):
            _each = json.loads(each[6:])
            results.append(_each)
        assert_content_type_equal(results, EventType.THINKING_TEXT_MESSAGE_CONTENT, "用户希望我帮他复述一下上下文")
        assert_content_type_equal(results, EventType.TEXT_MESSAGE_CONTENT, "你好\n我可以帮你什么?")

    def test_tool_calling(self):
        """case 2: 工具调用

        测试使用MockResponse按顺序返回不同类型的响应：
        1. 第一次返回工具调用
        2. 第二次返回工具结果的总结（不再有工具调用，agent自动结束）
        """
        llm = MockChatModel(
            mock_responses=[
                # 第一个响应：返回工具调用
                MockResponse(
                    content="",
                    tool_calls=[{"name": "get_weather", "args": {"location": "广州"}, "id": "call_1"}],
                ),
                # 第二个响应：返回工具结果的总结（不再有工具调用，agent会自动结束）
                MockResponse(content="根据天气预报，广州今天多云，温度25度，湿度60%。"),
            ],
            stream_chunk_size=2,
            loop=False,  # 不循环使用响应，避免无限循环
        )
        agent = ChatCompletionAgent(
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[
                ChatPrompt(id="1", role="user", content="今天广州天气怎么样？"),
            ],
            tools=[get_weather],
        )

        results = []
        for each in agent.execute(ExecuteKwargs(stream=True)):
            _each = json.loads(each[6:])
            results.append(_each)

        # 验证1：工具调用开始事件
        tool_call_start_events = [r for r in results if r.get("type") == EventType.TOOL_CALL_START]
        assert len(tool_call_start_events) == 1, "应该有工具调用开始事件"

        # 验证2：工具名称正确
        tool_names = [e.get("toolCallName") for e in tool_call_start_events]
        assert "get_weather" in tool_names, f"应该调用了get_weather工具，实际: {tool_names}"

        # 验证3：工具调用结束事件
        tool_call_end_events = [r for r in results if r.get("type") == EventType.TOOL_CALL_END]
        assert len(tool_call_end_events) == 1, "应该有工具调用结束事件"

        # 验证4：工具执行结果事件
        tool_result_events = [r for r in results if r.get("type") == EventType.TOOL_CALL_RESULT]
        assert len(tool_result_events) == 1, "应该有工具执行结果事件"

        # 验证5：工具结果内容包含天气信息
        tool_results = [e.get("content", "") for e in tool_result_events]
        tool_result_text = "".join(tool_results)
        assert "天气预报" in tool_result_text and "广州" in tool_result_text, (
            f"工具结果应该包含天气信息，实际: {tool_result_text[:100]}"
        )

    def test_parallel_tool_calls(self):
        """case 2b: 并行工具调用

        测试当 LLM 返回多个并行工具调用时，agent 正确处理：
        1. 两个工具同时被调用
        2. 两个工具的结果都被收集
        3. 最终汇总两个工具的结果
        """
        llm = MockChatModel(
            mock_responses=[
                # 第一个响应：返回两个并行工具调用（不同 index 表示并行）
                MockResponse(
                    content="",
                    tool_calls=[
                        {"name": "get_weather", "args": {"location": "广州"}, "id": "call_1", "index": 0},
                        {"name": "get_weather", "args": {"location": "深圳"}, "id": "call_2", "index": 1},
                    ],
                ),
                # 第二个响应：返回工具结果的总结
                MockResponse(content="根据查询结果，广州今天多云25度，深圳晴朗28度。"),
            ],
            stream_chunk_size=2,
            loop=False,
        )
        agent = ChatCompletionAgent(
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[
                ChatPrompt(id="1", role="user", content="今天广州和深圳的天气怎么样？"),
            ],
            tools=[get_weather],
        )

        results = []
        for each in agent.execute(ExecuteKwargs(stream=True)):
            _each = json.loads(each[6:])
            results.append(_each)

        # 验证1：有两个工具调用开始事件
        tool_call_start_events = [r for r in results if r.get("type") == EventType.TOOL_CALL_START]
        assert len(tool_call_start_events) == 2, f"应该有两个工具调用开始事件，实际: {len(tool_call_start_events)}"

        # 验证2：两个工具都被调用
        tool_names = [e.get("toolCallName") for e in tool_call_start_events]
        assert tool_names.count("get_weather") == 2, f"应该调用了两次 get_weather 工具，实际: {tool_names}"

        # 验证3：验证两个工具调用的参数
        tool_call_args_events = [r for r in results if r.get("type") == EventType.TOOL_CALL_ARGS]
        assert len(tool_call_args_events) == 2, f"应该有两个工具调用参数事件，实际: {len(tool_call_args_events)}"

        # 验证参数内容
        args_list = [json.loads(e.get("delta", "{}")) for e in tool_call_args_events]
        locations = [args.get("location", "") for args in args_list]
        assert "广州" in locations, f"应该包含广州，实际: {locations}"
        assert "深圳" in locations, f"应该包含深圳，实际: {locations}"

        # 验证4：有两个工具调用结束事件
        tool_call_end_events = [r for r in results if r.get("type") == EventType.TOOL_CALL_END]
        assert len(tool_call_end_events) == 2, f"应该有两个工具调用结束事件，实际: {len(tool_call_end_events)}"

        # 验证5：有两个工具执行结果事件
        tool_result_events = [r for r in results if r.get("type") == EventType.TOOL_CALL_RESULT]
        assert len(tool_result_events) == 2, f"应该有两个工具执行结果事件，实际: {len(tool_result_events)}"

        # 验证6：工具结果内容包含两个城市的天气信息
        tool_results = [e.get("content", "") for e in tool_result_events]
        tool_result_text = "".join(tool_results)
        assert "广州" in tool_result_text, f"工具结果应该包含广州，实际: {tool_result_text}"
        assert "深圳" in tool_result_text, f"工具结果应该包含深圳，实际: {tool_result_text}"

        # 验证7：最终文本响应包含汇总结果
        assert_content_type_equal(
            results, EventType.TEXT_MESSAGE_CONTENT, "根据查询结果，广州今天多云25度，深圳晴朗28度。"
        )

    def test_tool_call_after_reasoning_emits_model_stream_events(self):
        llm = MockChatModel(
            mock_responses=[
                MockResponse(
                    content="\n\n",
                    reasoning_content="我需要先思考，再调用天气工具。",
                    tool_calls=[{"name": "get_weather", "args": {"location": "广州"}, "id": "call_1"}],
                ),
                MockResponse(content="广州今天多云，温度25度。"),
            ],
            stream_chunk_size=2,
            loop=False,
        )
        agent = ChatCompletionAgent(
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[ChatPrompt(id="1", role="user", content="今天广州天气怎么样？")],
            tools=[get_weather],
        )
        results = [json.loads(each[6:]) for each in agent.execute(ExecuteKwargs(stream=True))]
        tool_start = next(e for e in results if e.get("type") == EventType.TOOL_CALL_START)
        tool_args = next(e for e in results if e.get("type") == EventType.TOOL_CALL_ARGS)
        tool_result_index = next(i for i, e in enumerate(results) if e.get("type") == EventType.TOOL_CALL_RESULT)
        tool_args_index = next(i for i, e in enumerate(results) if e.get("type") == EventType.TOOL_CALL_ARGS)
        assert tool_start["rawEvent"]["event"] == "on_chat_model_stream"
        assert tool_args["rawEvent"]["event"] == "on_chat_model_stream"
        assert json.loads(tool_args["delta"]) == {"location": "广州"}
        assert tool_args_index < tool_result_index

    def test_mcp_tool_calling(self):
        """case 3: MCP工具调用

        测试使用MockResponse模拟MCP工具调用流程：
        1. 第一次返回MCP工具调用
        2. 第二次返回MCP工具结果的总结

        使用mock避免依赖外部MCP服务器配置
        """
        from langchain_core.tools import StructuredTool

        # 创建一个mock的MCP工具（模拟从MCP服务器获取的工具）
        async def mock_mcp_get_time(timezone: str = "UTC") -> str:
            """获取指定时区的当前时间"""
            return f"当前{timezone}时区的时间是: 2024-01-28 12:00:00"

        mock_mcp_tool = StructuredTool.from_function(
            coroutine=mock_mcp_get_time,
            name="get_current_time",
            description="获取指定时区的当前时间",
        )
        # 添加metadata标记这是MCP工具
        mock_mcp_tool.metadata = {"mcp_name": "time-server"}

        # 创建MockChatModel，模拟工具调用流程
        llm = MockChatModel(
            mock_responses=[
                # 第一个响应：返回MCP工具调用
                MockResponse(
                    content="",
                    tool_calls=[
                        {"name": "get_current_time", "args": {"timezone": "Asia/Shanghai"}, "id": "call_mcp_1"}
                    ],
                ),
                # 第二个响应：返回工具结果的总结（不再有工具调用，agent会自动结束）
                MockResponse(content="根据查询结果，Asia/Shanghai时区的当前时间是2024-01-28 12:00:00。"),
            ],
            stream_chunk_size=2,
            loop=False,  # 不循环使用响应，避免无限循环
        )

        # 创建Agent，直接传入mock的MCP工具
        agent = ChatCompletionAgent(
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[
                ChatPrompt(id="1", role="user", content="现在上海是几点？"),
            ],
            tools=[mock_mcp_tool],  # 直接传入mock的MCP工具
        )

        results = []
        for each in agent.execute(ExecuteKwargs(stream=True)):
            _each = json.loads(each[6:])
            results.append(_each)

        # 验证1：工具调用开始事件
        tool_call_start_events = [r for r in results if r.get("type") == EventType.TOOL_CALL_START]
        assert len(tool_call_start_events) > 0, "应该有工具调用开始事件"
        assert tool_call_start_events[0]["mcpName"] == "time-server"
        # MCP 路径不经 function_type 区分（仍靠 mcpName 兜底），不得被 skill 标记污染。
        # 非 skill 工具该键为 None，EventEncoder 序列化时剔除（缺键），前端
        # ``l?.function_type == null`` 判空回落 —— 若写成空串则会吞掉 mcpName 分支。
        assert "functionType" not in tool_call_start_events[0]

        # 验证2：MCP工具名称正确
        tool_names = [e.get("toolCallName") for e in tool_call_start_events]
        assert "get_current_time" in tool_names, f"应该调用了get_current_time工具，实际: {tool_names}"

        # 验证3：工具调用结束事件
        tool_call_end_events = [r for r in results if r.get("type") == EventType.TOOL_CALL_END]
        assert len(tool_call_end_events) > 0, "应该有工具调用结束事件"

        # 验证4：工具执行结果事件
        tool_result_events = [r for r in results if r.get("type") == EventType.TOOL_CALL_RESULT]
        assert len(tool_result_events) > 0, "应该有工具执行结果事件"

        # 验证5：工具结果内容包含时间信息
        tool_results = [e.get("content", "") for e in tool_result_events]
        tool_result_text = "".join(tool_results)
        assert "Asia/Shanghai" in tool_result_text and "时间" in tool_result_text, (
            f"工具结果应该包含时间信息，实际: {tool_result_text[:100]}"
        )

    def test_skill_tool_calling_emits_function_type(self):
        """case 3b: skill 工具调用 → TOOL_CALL_START 携带 function_type="skill"。

        前端据 toolCall.function.function_type 区分「读取 Skill」/「调用工具」，
        普通工具不带该键（取不到时不写入事件）。
        """
        from langchain_core.tools import StructuredTool

        def load_skill(skill_name: str = "") -> str:
            """加载技能说明"""
            return f"已加载技能: {skill_name}"

        skill_tool = StructuredTool.from_function(
            func=load_skill,
            name="activate_skill",
            description="Activate a skill by name",
            metadata={"function_type": "skill"},
        )

        llm = MockChatModel(
            mock_responses=[
                MockResponse(
                    content="",
                    tool_calls=[{"name": "activate_skill", "args": {"skill_name": "pdf-create"}, "id": "call_sk_1"}],
                ),
                MockResponse(content="已为你加载 pdf-create 技能。"),
            ],
            stream_chunk_size=2,
            loop=False,
        )
        agent = ChatCompletionAgent(
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[ChatPrompt(id="1", role="user", content="帮我加载 pdf 技能")],
            tools=[skill_tool],
        )

        results = [json.loads(each[6:]) for each in agent.execute(ExecuteKwargs(stream=True))]
        tool_call_start_events = [r for r in results if r.get("type") == EventType.TOOL_CALL_START]
        assert len(tool_call_start_events) > 0, "应该有工具调用开始事件"
        assert tool_call_start_events[0]["function_type"] == "skill"

    @pytest.mark.skip(reason="待修复：从 checkpoint 恢复的用例暂时跳过")
    def test_resume_from_checkpoint(self):
        """case 4: 从checkpoint恢复

        测试使用MockResponse模拟MCP工具调用流程：
        1. 第一次返回MCP工具调用
        2. 第二次从checkpoint恢复并继续响应

        """
        llm = MockChatModel(
            responses=["你好\n我可以帮你什么?"],
            reasoning_contents=["用户希望我帮他复述一下上下文"],
            stream_chunk_size=2,
        )
        thread_id = "onlyfortest"
        agent = ChatCompletionAgent(
            thread_id=thread_id,
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[
                ChatPrompt(
                    id="1",
                    role="system",
                    content="You are a professional translator, please help translate the user input to English.",
                ),
                ChatPrompt(id="2", role="user", content="안녕하세요"),
                ChatPrompt(id="3", role="assistant", content="Hello, how can I help you?"),
                ChatPrompt(id="4", role="user", content="复述一下上下文的内容"),
            ],
        )
        results = []
        for idx, each in enumerate(agent.execute(ExecuteKwargs(stream=True))):
            _each = json.loads(each[6:])
            results.append(_each)
            if idx == 10:
                break

        agent2 = ChatCompletionAgent(
            thread_id=thread_id,
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[
                ChatPrompt(
                    id="1",
                    role="system",
                    content="You are a professional translator, please help translate the user input to English.",
                ),
                ChatPrompt(id="2", role="user", content="안녕하세요"),
                ChatPrompt(id="3", role="assistant", content="Hello, how can I help you?"),
                ChatPrompt(id="4", role="user", content="复述一下上下文的内容"),
            ],
        )
        for idx, each in enumerate(agent2.execute(ExecuteKwargs(stream=True))):
            _each = json.loads(each[6:])
            results.append(_each)

        assert_content_type_equal(results, EventType.THINKING_TEXT_MESSAGE_CONTENT, "用户希望我帮他复述一下上下文")
        assert_content_type_equal(results, EventType.TEXT_MESSAGE_CONTENT, "你好\n我可以帮你什么?")

    def test_model_error_case(self):
        """case 5: 模型错误处理

        测试当使用无权限的模型时，错误信息能够被正确捕获并返回给消费者。
        使用MockChatModel模拟模型调用异常。
        错误响应格式: data: {"event": "error", "code": "UNKNOWN", "message": "模型调用异常: ..."}
        """

        llm = MockChatModel(
            responses=[""],  # 空响应
            sleep_time=0,
        )

        # Mock _astream方法使其抛出异常（agent使用的是异步流式调用）
        with patch.object(llm, "_astream", side_effect=Exception("Authentication failed for model gptoss-999b")):
            agent = ChatCompletionAgent(
                chat_model=llm,
                checkpointer=MemorySaver(),
                chat_history=[
                    ChatPrompt(role="user", content="nonono"),
                ],
            )
            result_content = []
            result = agent.execute(ExecuteKwargs(stream=True))
            result_content = list(result)

            # 验证错误消息被正确捕获
            # 当前实现：RUN_ERROR 后跟 RUN_FINISHED 作为结束信号
            error_events = [
                c for c in result_content if c.startswith("data: ") and json.loads(c[6:]).get("type") == "RUN_ERROR"
            ]
            assert len(error_events) >= 1
            error_payload = json.loads(error_events[0][6:])
            assert error_payload["message"].startswith("模型调用异常: Authentication failed for model gptoss-999b")
            # 最后一条事件应为 RUN_FINISHED
            last_content = result_content[-1]
            assert last_content.startswith("data: ")
            assert json.loads(last_content[6:])["type"] == "RUN_FINISHED"

    def test_tool_call_error_case(self):
        """case 6: 工具调用错误处理

        测试工具执行时抛出异常的情况，验证错误能被正确捕获并继续执行。
        使用MockResponse模拟工具调用流程：
        1. 第一次返回工具调用
        2. 工具执行抛出异常
        3. 第二次返回对错误的处理结果
        """
        llm = MockChatModel(
            mock_responses=[
                # 第一个响应：返回工具调用
                MockResponse(
                    content="",
                    tool_calls=[{"name": "get_weather_error", "args": {"location": "深圳"}, "id": "call_1"}],
                ),
                # 第二个响应：返回对工具错误的处理（agent会收到工具错误并继续）
                MockResponse(content="抱歉，获取天气信息时出现错误，请稍后再试。"),
            ],
            stream_chunk_size=2,
            loop=False,  # 不循环使用响应
        )
        agent = ChatCompletionAgent(
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[
                ChatPrompt(role="user", content="今天深圳天气"),
            ],
            tools=[get_weather_error],
        )

        results = []
        for each in agent.execute(ExecuteKwargs(stream=True)):
            _each = json.loads(each[6:])
            results.append(_each)

        # 验证1：工具调用开始事件
        tool_call_start_events = [r for r in results if r.get("type") == EventType.TOOL_CALL_START]
        assert len(tool_call_start_events) > 0, "应该有工具调用开始事件"

        # 验证2：工具名称正确
        tool_names = [e.get("toolCallName") for e in tool_call_start_events]
        assert "get_weather_error" in tool_names, f"应该调用了get_weather_error工具，实际: {tool_names}"

        # 验证3：最终文本响应应该是第二个MockResponse的内容
        assert_content_type_equal(results, EventType.TEXT_MESSAGE_CONTENT, "抱歉，获取天气信息时出现错误，请稍后再试。")

        # 验证4：工具调用结果事件
        tool_call_result_events = [r for r in results if r.get("type") == EventType.TOOL_CALL_RESULT]
        assert len(tool_call_result_events) > 0, "应该有工具调用结果事件"
        assert tool_call_result_events[0].get("isError") is True, "工具调用结果事件应该包含错误信息"

    def test_mcp_tool_fetch_failed_event(self):
        """case 7: MCP工具拉取失败事件

        测试 make_mcp_tools 在流开始前即失败时，错误能通过自定义事件返回事件流：
        1. 传入 mcp_fetch_failures 模拟拉取失败
        2. 流式执行后断言出现 mcp_tool_fetch_failed 自定义事件
        3. 断言事件 payload 含 server_name、message，且流正常继续输出模型内容
        """
        mcp_failures = [
            {
                "server_name": "test-mcp-server",
                "message": "获取MCP工具列表失败: Connection refused",
                "error_type": "ConnectionError",
            }
        ]
        llm = MockChatModel(responses=["你好，我可以帮你。"], stream_chunk_size=2)
        agent = ChatCompletionAgent(
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[ChatPrompt(role="user", content="你好")],
            mcp_fetch_failures=mcp_failures,
        )
        results = [json.loads(each[6:]) for each in agent.execute(ExecuteKwargs(stream=True))]
        # 首条事件为 MESSAGES_SNAPSHOT（AidevAGUIAgent.run 每次 SSE 先下发消息快照）
        assert results[0].get("type") == EventType.MESSAGES_SNAPSHOT.value, "首条事件应为 MESSAGES_SNAPSHOT"
        assert results[1].get("type") == EventType.RUN_STARTED.value, "第二条事件应为 RUN_STARTED"
        run_finished_indices = [i for i, e in enumerate(results) if e.get("type") == EventType.RUN_FINISHED.value]
        mcp_ev_indices = [
            i
            for i, e in enumerate(results)
            if e.get("type") == EventType.CUSTOM and e.get("name") == CustomMessageType.TEMP_MESSAGE.value
        ]
        assert mcp_ev_indices, "应有 temp_message 事件"
        assert run_finished_indices, "应有 RUN_FINISHED 事件"
        assert mcp_ev_indices[0] == 2, "temp_message 应紧跟在 RUN_STARTED 后"
        assert max(mcp_ev_indices) < min(run_finished_indices), "temp_message 应在 RUN_FINISHED 前"
        old_events = [
            e
            for e in results
            if e.get("type") == EventType.CUSTOM and e.get("name") == CustomMessageType.MCP_TOOL_FETCH_FAILED.value
        ]
        assert not old_events, "不应再返回 mcp_tool_fetch_failed 事件"
        ev = assert_custom_event_exists(results, CustomMessageType.TEMP_MESSAGE)
        value = ev.get("value") or {}
        assert value.get("status") == "error"
        assert "test-mcp-server" in (value.get("message") or "")
        assert "获取MCP工具列表失败" in (value.get("message") or "")
        assert_content_type_equal(results, EventType.TEXT_MESSAGE_CONTENT, "你好，我可以帮你。")

    def test_mcp_tool_fetch_failed_event_merged(self):
        """case 7b: 多条 MCP 拉取失败合并为一条 temp_message 事件"""
        mcp_failures = [
            {
                "server_name": "mcp-a",
                "message": "获取MCP工具列表失败: Connection refused",
                "error_type": "ConnectionError",
            },
            {"server_name": "mcp-b", "message": "获取MCP工具列表失败: Timeout", "error_type": "TimeoutError"},
        ]
        llm = MockChatModel(responses=["收到。"], stream_chunk_size=2)
        agent = ChatCompletionAgent(
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[ChatPrompt(role="user", content="hi")],
            mcp_fetch_failures=mcp_failures,
        )
        results = [json.loads(each[6:]) for each in agent.execute(ExecuteKwargs(stream=True))]
        mcp_events = [
            e
            for e in results
            if e.get("type") == EventType.CUSTOM and e.get("name") == CustomMessageType.TEMP_MESSAGE.value
        ]
        assert len(mcp_events) == 1, "多条失败应合并为一条 CUSTOM 事件"
        temp_message_index = next(
            i
            for i, e in enumerate(results)
            if e.get("type") == EventType.CUSTOM and e.get("name") == CustomMessageType.TEMP_MESSAGE.value
        )
        assert temp_message_index == 2, "合并后的 temp_message 应在 MESSAGES_SNAPSHOT + RUN_STARTED 后"
        value = mcp_events[0].get("value") or {}
        assert value.get("status") == "error"
        assert "mcp-a" in (value.get("message") or "")
        assert "Connection refused" in (value.get("message") or "")
        assert "mcp-b" in (value.get("message") or "")
        assert "Timeout" in (value.get("message") or "")

    def test_knowledge_base(self):
        """case 8: 知识库"""
        with open("tests/mock_data/knowledgebase.json", encoding="utf-8") as fi:
            knowledgebase = json.load(fi)
        with open("tests/mock_data/knowledge_query.json", encoding="utf-8") as fi:
            knowledge_query_result = json.load(fi)

        # Mock _query_instance 属性以返回固定的知识库查询结果
        with patch.object(BkRetriever, "_query_instance", return_value=knowledge_query_result) as mocked_query_instance:
            agent = ChatCompletionAgent(
                chat_model=MockChatModel(responses=["根据知识库，云桌面黑屏的处理方法是重启"]),
                checkpointer=MemorySaver(),
                chat_history=[
                    ChatPrompt(role="user", content="云桌面黑屏怎么处理?"),
                ],
                knowledge_query_options=KnowledgeSettings(
                    enable_knowledge_node=True,
                    knowledge_bases=[knowledgebase],
                ),
            )
            results = []
            for each in agent.execute(ExecuteKwargs(stream=True)):
                _each = json.loads(each[6:])
                results.append(_each)
            assert_content_type_equal(results, EventType.TEXT_MESSAGE_CONTENT, "根据知识库，云桌面黑屏的处理方法是重启")
            mocked_query_instance.assert_called_once()

            # 验证知识库相关的自定义消息类型
            assert_custom_event_exists(results, CustomMessageType.KNOWLEDGE_RAG_START)
            assert_custom_event_exists(results, CustomMessageType.KNOWLEDGE_RAG_END)
            assert_custom_event_exists(results, CustomMessageType.KNOWLEDGE_RAG_TEXT_CONTENT)
            assert_custom_event_exists(results, CustomMessageType.KNOWLEDGE_RAG_RESULT)

    def test_stop_during_long_tool_streaming(self):
        """case 9: 耗时工具执行中主动停止，验证流式输出在停止后正常结束且为部分结果

        流程：先触发耗时工具调用，在工具执行期间调用 stop()，
        断言流式输出包含工具调用开始事件，且未包含完整最终文本（或流已结束）。
        """
        thread_id = "test_stop_during_tool"
        llm = MockChatModel(
            mock_responses=[
                MockResponse(
                    content="",
                    tool_calls=[{"name": "slow_task", "args": {"seconds": 1.5}, "id": "call_slow"}],
                ),
                MockResponse(content="根据结果，耗时任务已完成。"),
            ],
            stream_chunk_size=2,
            loop=False,
        )
        agent = ChatCompletionAgent(
            thread_id=thread_id,
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[ChatPrompt(role="user", content="执行一个慢任务")],
            tools=[slow_task],
        )
        results = []
        stream_done = threading.Event()

        def consume():
            nonlocal results
            for each in agent.execute(ExecuteKwargs(stream=True)):
                _each = json.loads(each[6:])
                results.append(_each)
            stream_done.set()

        t = threading.Thread(target=consume)
        t.start()
        time.sleep(0.5)
        agent.stop()
        stream_done.wait(timeout=5.0)
        t.join(timeout=3.0)
        assert not t.is_alive(), "消费线程应在超时内结束"

        tool_start_events = [r for r in results if r.get("type") == EventType.TOOL_CALL_START]
        assert len(tool_start_events) >= 1, "流式输出应包含工具调用开始事件"
        assert any(e.get("toolCallName") == "slow_task" for e in tool_start_events), "应调用了 slow_task 工具"
        # 主动停止后流应正常结束；可能收到工具结果或部分最终回复（取决于取消检查时机）
        assert stream_done.is_set(), "流式消费应在超时内结束"

    def test_with_system_prompt(self):
        """case 10: 系统提示词（mock）"""
        llm = MockChatModel(responses=["<result>云桌面黑屏处理步骤</result>"], stream_chunk_size=3)
        agent = ChatCompletionAgent(
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[
                ChatPrompt(
                    role="system",
                    content="Please return the output in below format:\nresponse format: <result>...</result>",
                ),
                ChatPrompt(role="user", content="云桌面黑屏怎么处理?"),
            ],
        )
        results = []
        for each in agent.execute(ExecuteKwargs(stream=True)):
            _each = json.loads(each[6:])
            results.append(_each)

        text_deltas = [e.get("delta", "") for e in results if e.get("type") == EventType.TEXT_MESSAGE_CONTENT]
        final_text = "".join(text_deltas).strip()
        assert final_text == "<result>云桌面黑屏处理步骤</result>"


class TestOnComplete:
    """测试 _on_complete 回调：流结束时通知 event_handler 更新会话状态"""

    @pytest.mark.parametrize(
        "event_handler, should_call",
        [
            pytest.param(None, False, id="no_handler"),
            pytest.param(lambda e: None, False, id="plain_callable_without_method"),
        ],
    )
    def test_on_complete_noop(self, event_handler, should_call):
        """event_handler 为 None 或不含 set_streaming_finished 时不报错"""
        agent = ChatCompletionAgent(
            chat_model=MockChatModel(responses=["ok"]),
            checkpointer=MemorySaver(),
            chat_history=[ChatPrompt(role="user", content="hi")],
            event_handler=event_handler,
        )
        agent._on_complete()

    def test_on_complete_calls_set_streaming_finished(self):
        """event_handler 拥有 set_streaming_finished 时应被调用"""
        mock_handler = MagicMock(spec=BaseSessionWriter)
        agent = ChatCompletionAgent(
            chat_model=MockChatModel(responses=["ok"]),
            checkpointer=MemorySaver(),
            chat_history=[ChatPrompt(role="user", content="hi")],
            event_handler=mock_handler,
        )
        agent._on_complete()
        mock_handler.set_streaming_finished.assert_called_once()

    def test_background_stream_sets_finished_after_producer_commit(self):
        """后台流由 producer 在 EOD 提交后写会话终态。"""
        mock_handler = MagicMock(spec=BaseSessionWriter)
        agent = ChatCompletionAgent(
            chat_model=MockChatModel(responses=["ok"], stream_chunk_size=2),
            checkpointer=MemorySaver(),
            chat_history=[ChatPrompt(role="user", content="hi")],
            event_handler=mock_handler,
        )

        list(agent.execute(ExecuteKwargs(stream=True, background_only=True)))

        mock_handler.set_streaming_finished.assert_called_once()

    def test_on_complete_invoked_during_stream(self):
        """端到端验证：流式执行结束后 on_complete 被触发"""
        mock_handler = MagicMock(spec=BaseSessionWriter)
        llm = MockChatModel(responses=["hello"], stream_chunk_size=2)
        agent = ChatCompletionAgent(
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[ChatPrompt(role="user", content="hi")],
            event_handler=mock_handler,
        )
        list(agent.execute(ExecuteKwargs(stream=True)))
        mock_handler.set_streaming_finished.assert_called_once()


class TestChatModelClientCleanup:
    @pytest.mark.asyncio
    async def test_owned_client_is_closed_once(self):
        model = ChatModel.get_setup_instance(
            model="primary",
            base_url="https://llm-gateway.example.com/v1",
        )
        client = model.http_async_client
        close_spy = AsyncMock(wraps=client.aclose)
        agent = ChatCompletionAgent(chat_model=model, chat_model_non_thinking=model)

        with patch.object(client, "aclose", close_spy):
            await agent._aclose_chat_models()

        close_spy.assert_awaited_once()
        assert client.is_closed
        assert model._owns_http_async_client is False

    def test_non_streaming_execute_closes_owned_client(self):
        model = ChatModel.get_setup_instance(
            model="primary",
            base_url="https://llm-gateway.example.com/v1",
        )
        client = model.http_async_client
        close_spy = AsyncMock(wraps=client.aclose)
        agent = ChatCompletionAgent(chat_model=model)
        agent_e = MagicMock()
        agent_e.ainvoke = AsyncMock(return_value={"messages": [AIMessage(content="done", id="message-id")]})

        with (
            patch.object(agent, "_update_aidev_agent_header"),
            patch.object(agent, "_get_agent", return_value=(agent_e, {})),
            patch.object(agent, "_sync_checkpoint_messages"),
            patch.object(client, "aclose", close_spy),
        ):
            # U-06（48）：_execute 恢复双参签名（agent 构建在 _execute 内部 _get_agent），
            # 不再显式传 agent_e/cfg。
            result = agent._execute(
                [HumanMessage(content="hello")],
                ExecuteKwargs(stream=False),
            )

        assert result["choices"][0]["delta"]["content"] == "done"
        close_spy.assert_awaited_once()
        assert client.is_closed

    def test_invoke_rejects_resume_with_agent_exception(self):
        """D-03：非流式 _invoke 遇 resume 显式抛 AgentException（消除静默忽略歧义）。"""
        from aidev_agent.exceptions import AgentException

        agent = ChatCompletionAgent(chat_model=MockChatModel(responses=["ok"]))
        agent_e = MagicMock()
        with pytest.raises(AgentException) as exc_info:
            agent._invoke(
                agent_e,
                {},
                {},
                [HumanMessage(content="hi")],
                ExecuteKwargs(stream=False, resume={"interruptId": "i1", "status": "resolved"}),
            )
        assert "非流式调用不支持 resume 续流" in str(exc_info.value)
        agent_e.ainvoke.assert_not_called()

    def test_invoke_preserves_rate_limit_status_fields(self):
        from aidev_agent.exceptions import AgentException

        body = {"code": 1642903, "code_name": "RATE_LIMIT_RESTRICTION", "message": "limited"}
        response = httpx.Response(429, request=httpx.Request("POST", "https://example.com/v1"), json=body)
        agent = ChatCompletionAgent(chat_model=MockChatModel(responses=["ok"]))
        agent_e = MagicMock()
        agent_e.ainvoke = AsyncMock(side_effect=RateLimitError("limited", response=response, body=body))
        with pytest.raises(AgentException) as exc_info:
            agent._invoke(agent_e, {}, {}, [HumanMessage(content="hi")], ExecuteKwargs(stream=False))
        wrapped = exc_info.value
        assert wrapped.__cause__ is not None
        assert (wrapped.status_code, wrapped.code, wrapped.code_name) == (429, 1642903, "RATE_LIMIT_RESTRICTION")

    def test_execute_builds_agent_once_and_reuses_in_execute(self):
        """U-06：_get_agent 在 _execute 内构建且仅调用一次（回滚 294ff5d55，双参签名）。"""
        agent = ChatCompletionAgent(
            chat_model=MockChatModel(responses=["ok"]),
            checkpointer=MemorySaver(),
            chat_history=[ChatPrompt(role="user", content="hi")],
            event_handler=_RecordingEventWriter(),
        )
        agent_e = MagicMock()
        # get_state 返回空 tasks，_invoke 由 _execute 分派（无 resume 走正常 invoke）
        agent_e.get_state.return_value = MagicMock(tasks=[])
        agent_e.ainvoke = AsyncMock(
            return_value={"messages": [AIMessage(content="done", id="message-id")], "reference_doc": []}
        )
        with (
            patch.object(agent, "_get_agent", return_value=(agent_e, {})) as mock_get_agent,
            patch.object(agent, "_update_aidev_agent_header"),
            patch.object(agent, "_sync_checkpoint_messages"),
        ):
            result = agent.execute(ExecuteKwargs(stream=False))

        mock_get_agent.assert_called_once()
        assert result["choices"][0]["delta"]["content"] == "done"


class TestStreamResumeAgentState:
    """48 回归：流式 resume 路径 agent_state 无条件现取（生产 0000400）。"""

    def test_stream_resume_fetches_agent_state_and_emits_not_ready_sse(self):
        """回归：U-07 删除 Phase 47 resume 分支现场 resolve 块后，agent_state 若仅在
        非 resume 分支赋值，流式 resume（ask_user 续流）进入 _prepare_stream_input
        前即 UnboundLocalError（"cannot access local variable 'agent_state'"）。

        lw4：未就绪 resume 不再 hand-roll SSE（`_build_not_ready_sse` 已删），并入
        父类 prepare_stream 快照-结束通道（events_to_dispatch，经 _stream_with_queue
        队列生产者）。本测试经
        _stream 全链路：agent_state 现取 → _prepare_stream_input → get_resume_input
        （tasks 数据源正是 agent_state.tasks）→ 未就绪 → AidevAGUIAgent.run 快照-结束
        （首帧快照 → RUN_STARTED → RUN_FINISHED 携带 next_interrupt）。生产者路径的
        `_build_terminal_resume_replay`（scheme B）会二次 get_state 探测终态；因
        agent_state.next 非空（有 pending task → 非终态），其返回 None 落回正常 run。
        """
        agent = ChatCompletionAgent(
            chat_model=MockChatModel(responses=["ok"]),
            checkpointer=MemorySaver(),
            chat_history=[ChatPrompt(role="user", content="hi")],
            event_handler=_RecordingEventWriter(),
        )
        # chat.py execute 入口同形 handlers dict（键 = reason 值字符串，D-03）
        agent.interrupt_processor = InterruptProcessor(
            handlers={
                InterruptReason.USER_QUESTION.value: AskUserQuestionHandler(
                    dispatch_skip=agent._dispatch_ask_user_skip,
                    dispatch_answer=agent._dispatch_ask_user_answer,
                    resource_manager=None,
                ),
            }
        )
        # graph state：一个未终态 ask_user pending（id 不在 chat_history 终态集合 → not ready）
        pending_value = {
            "questions": [{"question": "继续吗？", "header": "确认", "multiSelect": False}],
            "interrupt_reason": ASK_USER_QUESTION_REASON,
            "message": "需要用户回答：继续吗？",
            "toolCallId": "call-auq-1",
        }
        pending = SimpleNamespace(id="int-auq-1", value=pending_value)
        task = SimpleNamespace(interrupts=[pending])
        # next=["tools"]：有未处理 task → 图非终态，_build_terminal_resume_replay 返回 None
        agent_state = SimpleNamespace(values={"messages": []}, tasks=[task], next=["tools"])
        agent_e = MagicMock()
        agent_e.get_state.return_value = agent_state
        # 未就绪路径现走父类 _handle_stream_events（快照-结束经 events_to_dispatch 通道），
        # 其会真实 await graph.aget_state（只读 checkpoint）——桩需可 await。
        agent_e.aget_state = AsyncMock(return_value=agent_state)

        chunks = list(
            agent._stream(
                agent_e,
                {},
                {},
                [HumanMessage(content="hi", id="m1")],
                ExecuteKwargs(stream=True, resume=[{"interruptId": "int-auq-1", "status": "resolved"}]),
            )
        )
        # U-07：resume 分支 agent_state 必须被取到（否则 UnboundLocalError）；生产者路径
        # 的 _build_terminal_resume_replay 会二次 get_state 探测终态（scheme B 兜底入口）。
        assert agent_e.get_state.call_count >= 1, "resume 分支应现取 agent_state（防 U-07 UnboundLocalError）"

        # 快照-结束 SSE（协议完整序列，对齐 294ff5d55 好基线）：
        # MESSAGES_SNAPSHOT 首帧 → RUN_STARTED → RUN_FINISHED 携带下一张 ask_user 卡。
        # RUN_STARTED 是前端 RUN_FINISHED 的 run 关联前提（缺卡片渲染回归）。
        events = [json.loads(c[6:]) for c in chunks if isinstance(c, str) and c.startswith("data:")]
        assert events and events[0]["type"] == EventType.MESSAGES_SNAPSHOT.value
        assert any(e["type"] == EventType.RUN_STARTED.value for e in events)
        rf = [e for e in events if e["type"] == EventType.RUN_FINISHED.value and e["outcome"]["type"] == "interrupt"]
        assert rf, "未就绪 resume 应发出 interrupt RUN_FINISHED（携带下一张卡）"
        card = rf[-1]["outcome"]["interrupts"][0]
        assert "继续吗" in card["metadata"]["questions"][0]["question"], "next_interrupt 应经 prepare enrich 携带卡片"


@pytest.mark.skipif(
    not all([settings.APP_CODE, settings.SECRET_KEY]),
    reason="没有配置足够的环境变量,跳过该测试",
)
@pytest.mark.slow
class TestCommonAgentChatStreamingReal:
    """测试聊天代理的流式响应功能"""

    def setup_method(self):
        self.llm = ChatModel.get_setup_instance(model="dsv32-reasoner")

    def test_knowledge_base(self):
        """case 1: 知识库"""
        with open("tests/mock_data/knowledgebase.json", encoding="utf-8") as fi:
            knowledgebase = json.load(fi)
        agent = ChatCompletionAgent(
            chat_model=self.llm,
            checkpointer=MemorySaver(),
            chat_history=[
                ChatPrompt(role="user", content="云桌面黑屏怎么处理?"),
            ],
            knowledge_query_options=KnowledgeSettings(knowledge_bases=[knowledgebase]),
        )
        with open("text.log", "w") as fo:
            result = agent.execute(ExecuteKwargs(stream=True))
            for each in result:
                fo.write(each)

    def test_tool_call_legacy(self):
        """case 2: 工具调用 legacy streaming"""
        agent = ChatCompletionAgent(
            chat_model=self.llm,
            checkpointer=MemorySaver(),
            chat_history=[
                ChatPrompt(role="user", content="今天广州天气怎么样?"),
            ],
            tools=[get_weather],
        )
        with open("text.log", "w") as fo:
            result = agent.execute(ExecuteKwargs(stream=True, legacy_streaming=True))
            for each in result:
                try:
                    each = json.dumps(json.loads(each[6:]), ensure_ascii=False) + "\n"
                except json.JSONDecodeError:
                    fo.write(each)
                    continue
                fo.write(each)

    def test_knowledge_base_legacy(self):
        """case 3: 知识库 legacy streaming"""
        with open("tests/mock_data/knowledgebase.json", encoding="utf-8") as fi:
            knowledgebase = json.load(fi)
        agent = ChatCompletionAgent(
            chat_model=self.llm,
            checkpointer=MemorySaver(),
            chat_history=[
                ChatPrompt(role="user", content="云桌面黑屏怎么处理?"),
            ],
            knowledge_query_options=KnowledgeSettings(knowledge_bases=[knowledgebase]),
        )
        with open("text.log", "w") as fo:
            result = agent.execute(ExecuteKwargs(stream=True, legacy_streaming=True))
            for each in result:
                fo.write(each)

    def test_tool_call_new(self):
        """case 4: 工具调用 new streaming"""
        agent = ChatCompletionAgent(
            chat_model=self.llm,
            checkpointer=MemorySaver(),
            chat_history=[
                ChatPrompt(role="user", content="今天广州天气怎么样?"),
            ],
            tools=[get_weather],
        )
        with open("text.log", "w") as fo:
            result = agent.execute(ExecuteKwargs(stream=True))
            for each in result:
                try:
                    each = json.dumps(json.loads(each[6:]), ensure_ascii=False) + "\n"
                except json.JSONDecodeError:
                    fo.write(each)
                    continue
                fo.write(each)


class TestCommonAgentChatStreamingWithAgentLegacyStreaming:
    """测试聊天代理的流式响应功能"""

    def test_basic_chat_openai(self):
        """case 1: 基础聊天测试"""
        llm = MockChatModel(
            responses=["你好\n我可以帮你什么?"],
            reasoning_contents=["用户希望我帮他复述一下上下文"],
            stream_chunk_size=2,
        )
        agent = ChatCompletionAgent(
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[
                ChatPrompt(
                    id="1",
                    role="system",
                    content="You are a professional translator, please help translate the user input to English.",
                ),
                ChatPrompt(id="2", role="user", content="안녕하세요"),
                ChatPrompt(id="3", role="assistant", content="Hello, how can I help you?"),
                ChatPrompt(id="4", role="user", content="复述一下上下文的内容"),
            ],
        )
        results = []
        for each in agent.execute(ExecuteKwargs(stream=True, legacy_streaming=True)):
            if each == "data: [DONE]\n\n":
                continue
            _each = json.loads(each[6:])
            results.append(_each)
        # Legacy stream uses "event": "think" / "text" and "content"
        think_contents = [e.get("content", "") for e in results if e.get("event") == "think"]
        text_contents = [e.get("content", "") for e in results if e.get("event") == "text"]
        assert "".join(think_contents) == "用户希望我帮他复述一下上下文\n"
        assert "".join(text_contents) == "你好\n我可以帮你什么?"

    def test_basic_chat_deepseek(self):
        """case 2: 基础聊天测试"""
        llm = MockChatModel(
            responses=['```json\n{\n  "action": "Final Answer",\n  "action_input": "你好\\n我可以帮你什么?"\n}\n```'],
            reasoning_contents=["用户希望我帮他复述一下上下文"],
            stream_chunk_size=2,
        )
        agent = ChatCompletionAgent(
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[
                ChatPrompt(
                    id="1",
                    role="system",
                    content="You are a professional translator, please help translate the user input to English.",
                ),
                ChatPrompt(id="2", role="user", content="안녕하세요"),
                ChatPrompt(id="3", role="assistant", content="Hello, how can I help you?"),
                ChatPrompt(id="4", role="user", content="复述一下上下文的内容"),
            ],
            model_context_options=ModelContextSettings(llm_code_agent_type="deepseek"),
        )
        results = []
        for each in agent.execute(ExecuteKwargs(stream=True, legacy_streaming=True)):
            if each == "data: [DONE]\n\n":
                continue
            _each = json.loads(each[6:])
            results.append(_each)
        # Legacy stream uses "event": "think" / "text" and "content"
        think_contents = [e.get("content", "") for e in results if e.get("event") == "think"]
        text_contents = [e.get("content", "") for e in results if e.get("event") == "text"]
        assert "用户希望我帮他复述一下上下文" in "".join(think_contents)
        normalized_text = "".join(text_contents).strip().strip('"')
        assert normalized_text == "你好\n我可以帮你什么?"


def _make_dummy_chat_ctx():
    """构造仅满足 ``ChatAgentBuilder.__init__`` 的最小化 ctx
    （``_handle_last_human_message`` 在 ``session_context_data=[]`` 时直接 return）。
    """
    from aidev_agent.services.agent import AgentBuildContext

    ctx = MagicMock(spec=AgentBuildContext)
    ctx.session_context_data = []
    return ctx


def test_chat_agent_builder_ignores_none_extra_in_last_user_message():
    """最后一条 user 消息 extra=None 时，应按无指定资源处理。"""
    from aidev_agent.services.agent.chat import ChatAgentBuilder

    ctx = _make_dummy_chat_ctx()
    ctx.session_context_data = [{"role": PromptRole.USER.value, "content": "hi", "extra": None}]

    builder = ChatAgentBuilder(ctx)

    assert builder._specific_resources == []


def _make_file_resource_chat_ctx(resources: list[dict]):
    ctx = _make_dummy_chat_ctx()
    ctx.session_context_data = [
        {
            "role": PromptRole.USER.value,
            "content": "请分析这些文件",
            "extra": {"resources": resources},
        }
    ]
    return ctx


def test_chat_agent_builder_separates_file_resources_from_config_resources():
    ctx = _make_file_resource_chat_ctx(
        [
            {"type": "file", "path": "files/report.pdf", "name": "report.pdf"},
            {"type": "tool", "code": "search"},
        ]
    )

    builder = ChatAgentBuilder(ctx)

    assert builder.file_resources == [{"type": "file", "path": "files/report.pdf", "name": "report.pdf"}]
    assert builder._specific_resources == [{"type": "tool", "code": "search"}]


def _make_doc_schema_chat_ctx(doc_schema, resources: list[dict]):
    ctx = _make_dummy_chat_ctx()
    ctx.session_context_data = [
        {
            "role": PromptRole.USER.value,
            "content": "请分析这些文件",
            "docSchema": doc_schema,
            "extra": {"resources": resources},
        }
    ]
    return ctx


def _tag(tag_type: str, value: str) -> dict:
    return {"type": "tag", "data": {"label": value, "value": value, "type": tag_type}}


@pytest.mark.parametrize(
    "doc_schema, expected_specific, expected_files",
    [
        # docSchema 优先于 extra.resources；text / skill 不收窄；file 与 artifact 同等映射
        (
            [
                [
                    _tag("tool", "weather_query"),
                    {"type": "text", "text": " "},
                    _tag("mcp", "bk-itsm-prod-ticket"),
                    _tag("skill", "file-kit"),
                    _tag("file", "files/legacy.pdf"),
                    _tag("doc", "259"),
                    _tag("knowledgebase", "260"),
                    _tag("artifact", "outputs/report.pdf"),
                ]
            ],
            [
                {"type": "tool", "code": "weather_query"},
                {"type": "mcp", "code": "bk-itsm-prod-ticket"},
                {"type": "knowledgebase", "id": 259},
                {"type": "knowledgebase", "id": 260},
            ],
            [
                {"type": "file", "path": "files/legacy.pdf"},
                {"type": "file", "path": "outputs/report.pdf"},
            ],
        ),
        # 空数组代表本轮未通过 tag 引用资源，不回退 extra.resources 的 tag 类资源
        ([], [], []),
        ([[]], [], []),
        # shortcut 是 prompt 模板，与 skill 一样识别但不收窄
        (
            [[_tag("shortcut", "daily-report"), _tag("tool", "weather_query")]],
            [{"type": "tool", "code": "weather_query"}],
            [],
        ),
    ],
)
def test_chat_agent_builder_prefers_doc_schema_over_extra_resources(doc_schema, expected_specific, expected_files):
    from aidev_agent.services.agent.chat import ChatAgentBuilder

    ctx = _make_doc_schema_chat_ctx(doc_schema, [{"type": "tool", "code": "legacy"}])

    builder = ChatAgentBuilder(ctx)

    assert builder._specific_resources == expected_specific
    assert builder.file_resources == expected_files


def test_chat_agent_builder_reads_doc_schema_from_property():
    from aidev_agent.services.agent.chat import ChatAgentBuilder

    ctx = _make_dummy_chat_ctx()
    ctx.session_context_data = [
        {
            "role": PromptRole.USER.value,
            "content": "请生成文件",
            "property": {"docSchema": [[_tag("tool", "weather_query")]]},
            "extra": {"resources": [{"type": "tool", "code": "legacy"}]},
        }
    ]

    builder = ChatAgentBuilder(ctx)

    assert builder._specific_resources == [{"type": "tool", "code": "weather_query"}]


def test_chat_agent_builder_keeps_attachments_when_doc_schema_present():
    """附件不进 docSchema tag，docSchema 存在时也必须继续从 extra.resources 取文件。"""
    from aidev_agent.services.agent.chat import ChatAgentBuilder

    attachment = {"type": "file", "path": "files/report.pdf", "mime_type": "application/pdf"}
    ctx = _make_doc_schema_chat_ctx(
        [[_tag("tool", "weather_query")]],
        [attachment, {"type": "tool", "code": "legacy"}],
    )

    builder = ChatAgentBuilder(ctx)

    # 附件保留（含 mime_type），但旧的 tag 类资源仍被 docSchema 收窄掉
    assert builder.file_resources == [attachment]
    assert builder._specific_resources == [{"type": "tool", "code": "weather_query"}]


@pytest.mark.parametrize(
    "doc_schema, match",
    [
        ({"type": "tag"}, "二维数组"),
        ("not-a-list", "二维数组"),
        ([[_tag("doc", "kb-foo")]], "数字 id"),
        ([[{"type": "tag", "data": "not-a-dict"}]], "data 必须是对象"),
        ([[_tag("unknown", "x")]], "tag type 非法"),
        ([[_tag("tool", "")]], "缺少 label 或 value"),
    ],
)
def test_chat_agent_builder_raises_on_invalid_doc_schema(doc_schema, match):
    from aidev_agent.exceptions import AgentException
    from aidev_agent.services.agent.chat import ChatAgentBuilder

    ctx = _make_doc_schema_chat_ctx(doc_schema, [{"type": "tool", "code": "legacy"}])

    with pytest.raises(AgentException, match=match):
        ChatAgentBuilder(ctx)


def test_chat_agent_builder_skips_unknown_doc_schema_node_types():
    """非 tag 节点不声明资源，前端新增富文本节点类型不应该让整轮装配失败。"""
    from aidev_agent.services.agent.chat import ChatAgentBuilder

    doc_schema = [[{"type": "image", "src": "x.png"}, {"type": "text", "text": "看这个"}, _tag("tool", "weather")]]
    ctx = _make_doc_schema_chat_ctx(doc_schema, [{"type": "tool", "code": "legacy"}])

    builder = ChatAgentBuilder(ctx)

    assert builder._specific_resources == [{"type": "tool", "code": "weather"}]


def test_agent_builds_llm_history_with_exact_non_image_file_references():
    agent = ChatCompletionAgent(
        chat_history=[
            ChatPrompt(role=PromptRole.USER.value, content="请分析最新产物"),
            ChatPrompt(
                role=PromptRole.USER.value,
                content="请对比这两个文件",
                extra={
                    "resources": [
                        {"type": "file", "outputId": "outputs/report.pdf", "name": "报告.pdf"},
                        {"type": "file", "path": "outputs/report.pdf", "name": "重复报告.pdf"},
                        {"type": "file", "id": "files/data.csv", "name": "数据.csv"},
                    ]
                },
            ),
        ],
        file_resources=[
            {"type": "file", "outputId": "outputs/report.pdf", "name": "报告.pdf"},
            {"type": "file", "path": "outputs/report.pdf", "name": "重复报告.pdf"},
            {"type": "file", "id": "files/data.csv", "name": "数据.csv"},
        ],
    )

    history = agent._build_llm_history()

    assert history[-1].content == [
        {"type": "text", "text": "请对比这两个文件"},
        {
            "type": "text",
            "text": "用户本轮引用了以下会话文件，请优先基于这些精确路径处理：\n"
            "- $STORAGE_PATH/session/outputs/report.pdf\n"
            "- $STORAGE_PATH/session/files/data.csv",
        },
    ]
    assert agent.chat_history[-1].content == "请对比这两个文件"


def test_agent_recognizes_camel_case_image_mime_type():
    assert ChatCompletionAgent._is_image_resource(
        {"type": "file", "mimeType": " image/png "},
        "files/image",
    )


def test_agent_does_not_attach_previous_file_reference_to_new_input():
    agent = ChatCompletionAgent(
        chat_history=[
            ChatPrompt(
                role=PromptRole.USER.value,
                content="分析这个文件",
                extra={"resources": [{"type": "file", "path": "files/report.pdf"}]},
            ),
            ChatPrompt(role=PromptRole.USER.value, content="继续解释上面的结论"),
        ],
        file_resources=[],
    )

    history = agent._build_llm_history()

    assert len(history) == 2
    assert history[0].content == "分析这个文件"
    assert history[1].content == "继续解释上面的结论"


def test_agent_builds_llm_history_without_image_urls():
    """非多模态主模型（support_vision 缺省 False）：LLM 历史不签发 download_url、
    不追加 image_url，只留路径引用文本，图片内容由模型自行调用 read_image 识别。

    多模态主模型下会重签 URL 并内联，见 test_agent_refreshes_llm_history_image_urls_with_vision。
    快照副本仍会重签 URL，见 test_snapshot_refreshes_*。
    """
    with patch("aidev_agent.services.agent.chat.SandboxPvFileService.get_download_url") as mock_get_download_url:
        agent = ChatCompletionAgent(
            thread_id="session-1",
            chat_history=[
                ChatPrompt(
                    role=PromptRole.USER.value,
                    content=[
                        {
                            "type": "binary",
                            "id": "files/image.png",
                            "url": "https://example.test/expired-image.png",
                            "mime_type": "image/png",
                        },
                        {"type": "text", "text": "描述这张图片"},
                    ],
                )
            ],
            file_resources=[{"type": "file", "path": "files/image.png", "mime_type": "image/png"}],
            resource_manager=MagicMock(),
            executor_info={"app_code": "app", "executor": "luka"},
        )

        history = agent._build_llm_history()

    assert not any(item.get("type") == "image_url" for item in history[0].content)
    # 过期 URL 原样留在副本里：既然不送模型，就没有重签的必要
    assert history[0].content[0]["url"] == "https://example.test/expired-image.png"
    assert history[0].content[2] == {
        "type": "text",
        "text": "用户本轮引用了以下会话文件，请优先基于这些精确路径处理：\n- $STORAGE_PATH/session/files/image.png",
    }
    mock_get_download_url.assert_not_called()


def _vision_agent_with_historical_image(expired: str) -> ChatCompletionAgent:
    """带一条历史图片记录、主模型支持多模态的 agent。"""
    return ChatCompletionAgent(
        thread_id="session-1",
        support_vision=True,
        chat_history=[
            ChatPrompt(
                role=PromptRole.USER.value,
                content=[
                    {"type": "binary", "id": "files/old.png", "url": expired, "mime_type": "image/png"},
                    {"type": "text", "text": "上一轮的图"},
                ],
            ),
            ChatPrompt(role=PromptRole.ASSISTANT.value, content="上一轮回答"),
            ChatPrompt(role=PromptRole.USER.value, content="它和刚才那张有什么区别"),
        ],
        resource_manager=MagicMock(),
        executor_info={"app_code": "app", "executor": "luka"},
    )


def test_history_image_resolves_volume_after_empty_running_response():
    agent = _vision_agent_with_historical_image("https://example.test/stale")
    kwargs = ExecuteKwargs(stream=True, session_code=agent.thread_id)
    kwargs.remember_running_session({"session_code": agent.thread_id, "session_property": {}})
    agent._sync_session_caller_context(kwargs)
    retrieve = agent.resource_manager.retrieve_chat_session
    retrieve.assert_not_called()
    retrieve.return_value = {"session_property": {"sandbox_pv_id": "uploaded"}}
    signer = agent.resource_manager.get_paas_sbx_client.return_value.get_download_url.request
    signer.return_value.json.return_value = {"download_url": "https://example.test/fresh"}
    assert agent._build_llm_history()[0].content[0]["url"] == "https://example.test/fresh"
    assert agent._build_snapshot_agui_messages()[0]["content"][0]["url"] == "https://example.test/fresh"
    assert agent.pv_file_service.cached_volume_id(agent.thread_id) == "uploaded"
    assert signer.call_args.kwargs["path_params"]["volume_id"] == "uploaded"
    retrieve.assert_called_once_with(agent.thread_id)


@patch(
    "aidev_agent.services.agent.chat.SandboxPvFileService.get_download_url",
    return_value={"download_url": "https://example.test/download/fresh.png"},
)
def test_agent_refreshes_llm_history_image_urls_with_vision(mock_get_download_url):
    """多模态主模型：历史图片要内联，账本里的过期 URL 必须在模型输入副本上重签。

    不重签等于把死链送进模型输入，图片照样看不见。
    """
    expired = "https://example.test/expired-old.png"
    agent = _vision_agent_with_historical_image(expired)

    history = agent._build_llm_history()

    assert history[0].content[0]["url"] == "https://example.test/download/fresh.png"
    mock_get_download_url.assert_called_once()
    # 账本本体不受影响，避免前端看到被模型输入改过的历史
    assert agent.chat_history[0].content[0]["url"] == expired


@patch(
    "aidev_agent.services.agent.chat.SandboxPvFileService.get_download_url",
    side_effect=SandboxFileServerError("签发失败"),
)
def test_agent_drops_image_url_when_refresh_fails_with_vision(mock_get_download_url):
    """重签失败时去掉 URL：网关据此退回 read_image 路径文本，不发必然 404 的链接。"""
    agent = _vision_agent_with_historical_image("https://example.test/expired-old.png")

    history = agent._build_llm_history()

    assert "url" not in history[0].content[0]
    mock_get_download_url.assert_called_once()


@patch("aidev_agent.services.agent.chat.SandboxPvFileService.get_download_url")
def test_agent_skips_image_url_refresh_without_vision(mock_get_download_url):
    """非多模态主模型：图片本就降级成路径文本，URL 用不上，不白签一轮。"""
    agent = _vision_agent_with_historical_image("https://example.test/expired-old.png")
    agent.support_vision = False

    agent._build_llm_history()

    mock_get_download_url.assert_not_called()


@patch(
    "aidev_agent.services.agent.chat.SandboxPvFileService.get_download_url",
    return_value={"download_url": "https://example.test/download/old.png"},
)
def test_snapshot_refreshes_historical_pv_image_url(mock_get_download_url):
    expired = "https://example.test/expired-old.png"
    agent = ChatCompletionAgent(
        thread_id="session-1",
        chat_history=[
            ChatPrompt(
                role=PromptRole.USER.value,
                content=[
                    {
                        "type": "binary",
                        "id": "files/old.png",
                        "url": expired,
                        "mime_type": "image/png",
                    },
                    {"type": "text", "text": "看这张图"},
                ],
            )
        ],
        resource_manager=MagicMock(),
        executor_info={"app_code": "app", "executor": "luka"},
    )

    snapshot = agent._build_snapshot_agui_messages()

    assert snapshot[0]["content"][0]["url"] == "https://example.test/download/old.png"
    assert agent.chat_history[0].content[0]["url"] == expired
    mock_get_download_url.assert_called_once_with(
        session_code="session-1",
        path="files/old.png",
        expires_in=3600,
    )


@patch(
    "aidev_agent.services.agent.chat.SandboxPvFileService.get_download_url",
    side_effect=SandboxFileServerError("gone"),
)
def test_snapshot_keeps_stale_image_url_when_refresh_fails(mock_get_download_url):
    expired = "https://example.test/expired-old.png"
    agent = ChatCompletionAgent(
        thread_id="session-1",
        chat_history=[
            ChatPrompt(
                role=PromptRole.USER.value,
                content=[
                    {
                        "type": "binary",
                        "id": "files/old.png",
                        "url": expired,
                        "mime_type": "image/png",
                    },
                    {"type": "text", "text": "看这张图"},
                ],
            )
        ],
        resource_manager=MagicMock(),
        executor_info={"app_code": "app", "executor": "luka"},
    )

    snapshot = agent._build_snapshot_agui_messages()

    assert snapshot[0]["content"][0]["url"] == expired
    assert agent.chat_history[0].content[0]["url"] == expired
    mock_get_download_url.assert_called_once()


_SESSION_PV_STATE = {"runtime_paas_sbx_pv": [{"type": "paas-sbx-pv", "mount_path": "session", "volume_id": "vol-1"}]}


@patch(
    "aidev_agent.services.agent.chat.SandboxPvFileService.get_download_url",
    return_value={"download_url": "https://example.test/download/line.png"},
)
def test_run_end_snapshot_rebuilds_from_db_and_signs_markdown_image(mock_get_download_url):
    """尾帧按 DB 重读的历史重组（含本轮 assistant 产物），走同一构造入口重签 Markdown PV 图片；账本不变。"""
    resource_manager = MagicMock()
    resource_manager.get_chat_session_contents.return_value = [
        {"id": 1, "role": "user", "content": "画个折线图"},
        {"id": 2, "role": "assistant", "content": "![价格](/app/.storage/session/0700_line.png)"},
    ]
    agent = ChatCompletionAgent(
        thread_id="session-1",
        chat_history=[ChatPrompt(id="1", role=PromptRole.USER.value, content="画个折线图")],
        resource_manager=resource_manager,
        executor_info={"app_code": "app", "executor": "luka"},
    )

    snapshot = agent._build_run_end_snapshot_agui_messages(_SESSION_PV_STATE)

    resource_manager.get_chat_session_contents.assert_called_once_with("session-1")
    assert [item["id"] for item in snapshot] == ["1", "2"]
    assert snapshot[1]["content"] == "![价格](https://example.test/download/line.png)"
    assert len(agent.chat_history) == 1
    mock_get_download_url.assert_called_once_with(session_code="session-1", path="0700_line.png", expires_in=3600)


def test_run_end_snapshot_is_none_without_db_records():
    resource_manager = MagicMock()
    resource_manager.get_chat_session_contents.return_value = []
    agent = ChatCompletionAgent(thread_id="session-1", resource_manager=resource_manager, executor_info={})

    assert agent._build_run_end_snapshot_agui_messages(_SESSION_PV_STATE) is None


def test_run_end_snapshot_skips_db_read_without_session_pv():
    """会话没有 PV 时不可能有需签发的图片，尾帧直接跳过，不做全量读取。"""
    resource_manager = MagicMock()
    agent = ChatCompletionAgent(thread_id="session-1", resource_manager=resource_manager, executor_info={})

    assert agent._build_run_end_snapshot_agui_messages({}) is None
    resource_manager.get_chat_session_contents.assert_not_called()


@patch(
    "aidev_agent.services.agent.chat.SandboxPvFileService.get_download_url",
    return_value={"download_url": "https://example.test/download/x.png"},
)
def test_stream_emits_run_end_snapshot_before_run_finished(mock_get_download_url):
    """成功出口：尾帧 MESSAGES_SNAPSHOT 位于 RUN_FINISHED 之前，内容为 DB 重组历史（Markdown 图片已签发）。"""
    resource_manager = MagicMock(username="luka")
    resource_manager.retrieve_chat_session.return_value = None  # 无会话属性，避免 MagicMock 流入 LangGraph 状态
    resource_manager.get_chat_session_contents.return_value = [
        {"id": 1, "role": "user", "content": "画图"},
        {"id": 2, "role": "assistant", "content": "![图](/app/.storage/session/x.png)"},
    ]
    agent = ChatCompletionAgent(
        chat_model=MockChatModel(responses=["好的"], stream_chunk_size=2),
        checkpointer=MemorySaver(),
        thread_id="session-tail",
        chat_history=[ChatPrompt(role="user", content="画图")],
        resource_manager=resource_manager,
        executor_info={"app_code": "app", "executor": "luka"},
    )
    results = [json.loads(each[6:]) for each in agent.execute(ExecuteKwargs(stream=True, sandbox_pv_id="vol-1"))]

    snapshot_indices = [i for i, e in enumerate(results) if e.get("type") == EventType.MESSAGES_SNAPSHOT.value]
    finished_index = next(i for i, e in enumerate(results) if e.get("type") == EventType.RUN_FINISHED.value)
    assert len(snapshot_indices) == 2 and snapshot_indices[-1] < finished_index
    assert results[finished_index]["outcome"]["type"] == "success"
    tail = results[snapshot_indices[-1]]["messages"]
    assert tail[-1]["content"] == "![图](https://example.test/download/x.png)"
    mock_get_download_url.assert_called_once_with(session_code="session-tail", path="x.png", expires_in=3600)


def test_build_chat_history_does_not_prepend_config_role_prompts():
    """角色提示词不在 build_chat_history 前置，role/system 交由注入挂点延迟拼接。"""
    from aidev_agent.services.agent.chat import ChatAgentBuilder

    ctx = _make_dummy_chat_ctx()
    ctx.agent_code = "role_prompt-test"
    ctx.extra = {}
    ctx.agent_config.role_prompts = [
        {"role": PromptRole.SYSTEM.value, "content": "system prompt"},
        {"role": PromptRole.PAUSE.value, "content": "pause prompt"},
        {"role": "hidden-user", "content": "hidden user prompt"},
    ]

    history = ChatAgentBuilder(ctx).build_chat_history(
        [{"role": PromptRole.USER.value, "content": "hi"}],
    )

    # build_chat_history 只消费 session_context_data，不前置 role_prompts；
    # role/system 由 inject_role_system 在 convert 链拼接期实际注入。
    assert [(item.role, item.content) for item in history] == [
        (PromptRole.USER.value, "hi"),
    ]


class TestBuildChatModelFast:
    """``ChatAgentBuilder.build_chat_model_fast`` 从 ``agent_config.fast_llm`` 读取模型名。"""

    @staticmethod
    def _make_ctx(fast_llm: str | None = None):
        ctx = MagicMock(spec=AgentBuildContext)
        ctx.session_context_data = []
        ctx.agent_config.fast_llm = fast_llm
        ctx.resource_manager = MagicMock(tenant_id="default")
        ctx.chat = ChatBuildExtras()
        return ctx

    @patch("aidev_agent.services.agent.chat.ChatModel.get_setup_instance")
    @patch("aidev_agent.services.agent.chat.settings.LLM_GW_ENDPOINT", "http://gw.test")
    def test_returns_chat_model_when_fast_llm_set(self, mock_setup):
        """``agent_config.fast_llm`` 非空时返回 ChatModel 实例并以其为模型名。"""
        mock_setup.return_value = MagicMock(spec=BaseChatModel)
        builder = ChatAgentBuilder(self._make_ctx(fast_llm="fast-model-v1"))
        result = builder.build_chat_model_fast()
        assert result is not None
        assert mock_setup.call_args[1]["model"] == "fast-model-v1"

    @patch("aidev_agent.services.agent.chat.ChatModel.get_setup_instance")
    @patch("aidev_agent.services.agent.chat.settings.LLM_GW_ENDPOINT", "http://gw.test")
    def test_channel_retry_strategy_overrides_global_strategy(self, mock_setup):
        mock_setup.return_value = MagicMock(spec=BaseChatModel)
        ctx = self._make_ctx(fast_llm="fast-model-v1")
        ctx.chat = ChatBuildExtras(retry_strategy="sdk")

        ChatAgentBuilder(ctx).build_chat_model_fast()

        assert mock_setup.call_args.kwargs["retry_strategy"] == "sdk"
        assert mock_setup.call_args.kwargs["max_retries"] == 0

    def test_returns_none_when_fast_llm_empty(self):
        """``agent_config.fast_llm`` 为空时返回 None。"""
        builder = ChatAgentBuilder(self._make_ctx(fast_llm=None))
        assert builder.build_chat_model_fast() is None

    def test_returns_none_when_base_url_empty(self):
        """``LLM_GW_ENDPOINT`` 为空时返回 None。"""
        with patch("aidev_agent.services.agent.chat.settings.LLM_GW_ENDPOINT", ""):
            builder = ChatAgentBuilder(self._make_ctx(fast_llm="fast-model-v1"))
            assert builder.build_chat_model_fast() is None


class TestBuildChatModelReasoningEffort:
    """思考深度只作用于主模型，辅助模型不携带；本轮未指定时回落智能体默认档（仅默认模型）。"""

    @pytest.mark.parametrize(
        ("chat_model", "request_effort", "agent_effort", "expected"),
        [
            ("hy3", "high", "low", "high"),
            ("hy3", None, "low", "low"),
            ("hy3", None, None, None),
            ("swapped", None, "low", None),
            ("swapped", "high", "low", "high"),
        ],
        ids=["request_first", "agent_default", "absent", "swapped_drops_agent_default", "swapped_keeps_request"],
    )
    @patch("aidev_agent.services.agent.chat.ChatModel.get_setup_instance")
    @patch("aidev_agent.services.agent.chat.settings.LLM_GW_ENDPOINT", "http://gw.test")
    def test_only_primary_model_carries_reasoning_effort(
        self, mock_setup, chat_model, request_effort, agent_effort, expected
    ):
        ctx = MagicMock(spec=AgentBuildContext)
        ctx.session_context_data = []
        ctx.session_code = ""
        ctx.resource_manager = MagicMock(tenant_id="default")
        ctx.agent_config.agent_info = {"prompt_setting": {"llm_code": "hy3"}}
        ctx.agent_config.chat_model = chat_model
        ctx.agent_config.non_thinking_llm = "hy-lite"
        ctx.agent_config.fallback_model = None
        ctx.agent_config.temperature = None
        ctx.agent_config.max_tokens = None
        ctx.agent_config.reasoning_effort = agent_effort
        ctx.chat = ChatBuildExtras(reasoning_effort=request_effort)
        builder = ChatAgentBuilder(ctx)

        builder.build_chat_model()
        assert mock_setup.call_args.kwargs.get("reasoning_effort") == expected

        builder.build_chat_model_non_thinking()
        assert "reasoning_effort" not in mock_setup.call_args.kwargs


class TestStreamSnapshotSource:
    """``_stream`` 首帧快照数据源：lossless chat_history 单账本（唯一历史事实源）。"""

    @staticmethod
    def _run(agent: ChatCompletionAgent, input_text: str = "") -> list[dict]:
        results = [json.loads(each[6:]) for each in agent.execute(ExecuteKwargs(stream=True, input=input_text))]
        assert results[0].get("type") == EventType.MESSAGES_SNAPSHOT.value, "首条事件应为 MESSAGES_SNAPSHOT"
        return results

    @staticmethod
    def _make_agent(**kwargs) -> ChatCompletionAgent:
        llm = MockChatModel(responses=["你好，我可以帮你。"], stream_chunk_size=2)
        base = dict(chat_model=llm, checkpointer=MemorySaver(), event_handler=_RecordingEventWriter())
        base.update(kwargs)
        return ChatCompletionAgent(**base)

    def test_stream_snapshot_uses_contents_and_includes_turn_user_message(self):
        """首帧快照 messages 来自 chat_history 单账本，且含本轮 user 消息。

        build 期账本（适配层输出 dict 记录经 build_chat_history 承接）不含本轮 user 消息，
        由 _prepare_pre_run_history 在 execute 期直接并入 chat_history；
        快照应同时含历史 user 记录与本轮 "hello" 消息。
        """
        agent = self._make_agent(
            chat_history=[
                {"id": "hist-1", "role": "user", "content": "历史上的问题"},
                {"id": "hist-2", "role": "assistant", "content": "历史上的回答"},
            ],
        )
        results = self._run(agent, input_text="hello")
        snapshot_messages = results[0].get("messages") or []

        # 历史 user 记录来自账本（chat_history 单账本数据源）
        hist_user = [m for m in snapshot_messages if m.get("id") == "hist-1"]
        assert hist_user, "快照应包含来自 chat_history 账本的历史 user 记录"
        assert hist_user[0].get("content") == "历史上的问题"

        # 本轮 user 消息已并入账本（首轮不丢）
        turn_user = [m for m in snapshot_messages if m.get("content") == "hello"]
        assert turn_user, "快照应包含本轮 user 消息 hello"

    def test_stream_snapshot_converts_all_ledger_records(self):
        """快照对账本全量转换，无 id 过滤。

        账本中并存的 pending 与终态 interrupt 记录都进入快照；
        skip/answer 改写由 _prepare_pre_run_history 就地完成（原 id 不变），
        快照构建不做任何记录剔除。
        """
        agent = self._make_agent(
            chat_history=[
                {
                    "id": "int1",
                    "role": PromptRole.INTERRUPT.value,
                    "content": {"status": "pending", "question": "是否继续？"},
                    "status": "complete",
                },
                {
                    "id": "int1-terminal",
                    "role": PromptRole.INTERRUPT.value,
                    "content": {"status": "cancelled", "answers": []},
                    "status": "complete",
                },
            ],
        )
        results = self._run(agent)
        snapshot_messages = results[0].get("messages") or []

        # pending 记录仍在快照中（全量转换，无 id 过滤）
        pending = [
            m
            for m in snapshot_messages
            if m.get("role") == PromptRole.INTERRUPT.value
            and m.get("content") == {"status": "pending", "question": "是否继续？"}
        ]
        assert pending, "快照应包含账本中的 pending interrupt 记录（全量转换）"

        # 终态 CANCELLED interrupt 同样进入快照
        terminal = [
            m
            for m in snapshot_messages
            if m.get("role") == PromptRole.INTERRUPT.value
            and m.get("content") == {"status": "cancelled", "answers": []}
        ]
        assert terminal, "快照应包含账本中的终态 interrupt 记录"


class TestFilterUnmatchedToolCalls:
    """测试过滤没有匹配工具结果的 assistant 消息"""

    def test_filter_assistant_without_tool_calls(self):
        """case 1: assistant 消息没有 tool_calls，应该保留"""
        chat_history = [
            ChatPrompt(id="1", role="user", content="你好"),
            ChatPrompt(id="2", role="assistant", content="你好！有什么我可以帮助你的吗？"),
            ChatPrompt(id="3", role="user", content="今天天气怎么样？"),
        ]

        filtered = _filter_unmatched_tool_calls(chat_history)

        assert len(filtered) == 3, "没有 tool_calls 的消息应该全部保留"

    def test_filter_assistant_with_matched_tool_calls(self):
        """case 2: assistant 消息有 tool_calls 且有对应的 tool 结果，应该保留"""
        chat_history = [
            ChatPrompt(id="1", role="user", content="今天广州天气怎么样？"),
            ChatPrompt(
                id="2",
                role="assistant",
                content="让我查一下天气。",
                builtin_property={
                    "tool_calls": [
                        {
                            "id": "call_abc123",
                            "function": {"name": "get_weather", "arguments": '{"location": "广州"}'},
                        }
                    ]
                },
            ),
            ChatPrompt(
                id="3",
                role="tool",
                content="广州今天多云，25度",
                builtin_property={"tool_call_id": "call_abc123"},
            ),
            ChatPrompt(id="4", role="assistant", content="广州今天多云，温度25度。"),
        ]

        filtered = _filter_unmatched_tool_calls(chat_history)

        assert len(filtered) == 4, "完整匹配的工具调用链应该保留"
        assert filtered[1].role == "assistant", "assistant 消息应该保留"
        assert filtered[2].role == "tool", "tool 消息应该保留"

    def test_filter_assistant_with_unmatched_tool_calls(self):
        """case 3: assistant 消息有 tool_calls 但没有对应的 tool 结果，应该被过滤"""
        chat_history = [
            ChatPrompt(id="1", role="user", content="今天广州天气怎么样？"),
            ChatPrompt(
                id="2",
                role="assistant",
                content="让我查一下天气。",
                builtin_property={
                    "tool_calls": [
                        {
                            "id": "call_abc123",
                            "function": {"name": "get_weather", "arguments": '{"location": "广州"}'},
                        }
                    ]
                },
            ),
            # 没有 tool 结果消息
            ChatPrompt(id="4", role="assistant", content="抱歉，查询失败。"),
        ]

        filtered = _filter_unmatched_tool_calls(chat_history)

        # 有 tool_calls 但没有结果的 assistant 消息被过滤
        assert len(filtered) == 2, "没有匹配结果的 assistant 消息应该被过滤"
        # 第一条是 user
        assert filtered[0].role == "user"
        # 第二条是 assistant（没有 tool_calls 的那条，id=4）
        assert filtered[1].role == "assistant"
        assert filtered[1].id == "4"

    def test_filter_multiple_tool_calls_partial_match(self):
        """case 4: assistant 消息有多个 tool_calls，仅部分有对应结果，保留消息但移除未匹配的 tool_calls"""
        chat_history = [
            ChatPrompt(id="1", role="user", content="帮我查询广州和深圳的天气"),
            ChatPrompt(
                id="2",
                role="assistant",
                content="我来帮你查询两个城市的天气。",
                builtin_property={
                    "tool_calls": [
                        {
                            "id": "call_gz",
                            "function": {"name": "get_weather", "arguments": '{"location": "广州"}'},
                        },
                        {
                            "id": "call_sz",
                            "function": {"name": "get_weather", "arguments": '{"location": "深圳"}'},
                        },
                    ]
                },
            ),
            # 只有广州的天气结果，深圳的缺失
            ChatPrompt(
                id="3",
                role="tool",
                content="广州今天多云，25度",
                builtin_property={"tool_call_id": "call_gz"},
            ),
            ChatPrompt(id="4", role="assistant", content="广州今天多云。"),
        ]

        filtered = _filter_unmatched_tool_calls(chat_history)

        # assistant 消息应该保留，但只有 call_gz 这个 tool_call
        assert len(filtered) == 4, "部分匹配时应该保留 assistant 消息"
        # 验证消息顺序和内容
        assert filtered[0].role == "user"
        assert filtered[0].id == "1"
        # assistant 消息保留，但 tool_calls 只剩一个
        assert filtered[1].role == "assistant"
        assert filtered[1].id == "2"
        # 验证 tool_calls 只保留了匹配的那个
        remaining_calls = filtered[1].builtin_property.get("tool_calls", [])
        assert len(remaining_calls) == 1, "应该只保留匹配的 tool_call"
        assert remaining_calls[0]["id"] == "call_gz"
        # tool 消息保留
        assert filtered[2].role == "tool"
        assert filtered[2].id == "3"
        # 最后的 assistant 消息保留
        assert filtered[3].role == "assistant"
        assert filtered[3].id == "4"

    def test_filter_multiple_unmatched_assistant_messages(self):
        """case 5: 多条连续的 assistant 消息都有 tool_calls，只有最后一条有完整结果"""
        chat_history = [
            ChatPrompt(id="1", role="user", content="帮我创建需求"),
            ChatPrompt(
                id="2",
                role="assistant",
                content="好的，我来帮你创建。",
                builtin_property={
                    "tool_calls": [{"id": "call_1", "function": {"name": "create_story", "arguments": "{}"}}]
                },
            ),
            ChatPrompt(
                id="3",
                role="assistant",
                content="参数格式有问题，重试。",
                builtin_property={
                    "tool_calls": [{"id": "call_2", "function": {"name": "create_story", "arguments": "{}"}}]
                },
            ),
            ChatPrompt(
                id="4",
                role="assistant",
                content="再次尝试。",
                builtin_property={
                    "tool_calls": [{"id": "call_3", "function": {"name": "create_story", "arguments": "{}"}}]
                },
            ),
            ChatPrompt(
                id="5",
                role="assistant",
                content="最终成功了。",
                builtin_property={
                    "tool_calls": [{"id": "call_4", "function": {"name": "create_story", "arguments": "{}"}}]
                },
            ),
            ChatPrompt(
                id="6",
                role="tool",
                content="创建成功",
                builtin_property={"tool_call_id": "call_4"},
            ),
            ChatPrompt(id="7", role="assistant", content="需求已创建完成。"),
        ]

        filtered = _filter_unmatched_tool_calls(chat_history)

        # 前 3 条 assistant 消息(id=2,3,4)的 tool_calls 都没有匹配的结果，应该被过滤
        # id=5 的 assistant 有匹配结果，应该保留
        # 结果: user, assistant(id=5, 有tool_calls且全部匹配), tool, assistant(id=7, 无tool_calls)
        assert len(filtered) == 4, "所有 tool_calls 都没有结果的 assistant 消息应该被过滤"
        # 验证保留的消息
        assert filtered[0].role == "user"
        assert filtered[0].id == "1"
        # id=5 的 assistant 消息有 tool_calls 且全部匹配，应该保留
        assert filtered[1].id == "5", "有完整匹配的 assistant 消息应该保留"
        assert filtered[1].role == "assistant"
        assert filtered[2].role == "tool"
        assert filtered[2].id == "6"
        # id=7 的 assistant 消息没有 tool_calls，应该保留
        assert filtered[3].id == "7", "没有 tool_calls 的 assistant 消息应该保留"
        assert filtered[3].role == "assistant"

    def test_filter_empty_chat_history(self):
        """case 6: 空聊天历史，应该返回空列表"""
        filtered = _filter_unmatched_tool_calls([])

        assert filtered == [], "空聊天历史应该返回空列表"


class TestLlmInputHtmlCleanup:
    """LLM 输入视图剥离 think/知识库召回 HTML（账本保留原文供快照忠实展示）"""

    THINK_HTML = '<section class="think-head click-close">思考</section><section class="think-body">深度思考</section>'
    REF_HTML = (
        '<section class="knowledge-head click-close">引用</section>'
        '<ul class="knowledge-body"><li>文档片段</li></ul>'
        '<section class="knowledge-tips">提示</section>'
    )

    def _make_agent(self, chat_history, generating_keyword=None):
        return ChatCompletionAgent(
            chat_model=MockChatModel(responses=["hi"]),
            checkpointer=MemorySaver(),
            agent_info={"prompt_setting": {"content": []}},
            chat_history=chat_history,
            generating_keyword=generating_keyword,
        )

    @pytest.mark.parametrize("role", ["assistant", "ai", "pause"])
    def test_convert_strips_think_and_reference_html_for_three_roles(self, role):
        original = f"答案{self.THINK_HTML}{self.REF_HTML}"
        agent = self._make_agent([ChatPrompt(id="m1", role=role, content=original)])

        msgs = convert_chat_history_to_messages(
            agent.chat_history,
            model_context_options=agent.model_context_options,
            model_name=agent.model_name,
            agent_info=agent.agent_info,
            generating_keyword=agent.generating_keyword,
            files=agent.files,
            support_vision=agent.support_vision,
        )

        ai_msgs = [m for m in msgs if isinstance(m, AIMessage)]
        assert len(ai_msgs) == 1
        assert "think-" not in ai_msgs[0].content
        assert "knowledge-" not in ai_msgs[0].content
        assert agent.chat_history[0].content == original  # 账本原文不动（单账本语义）

    def test_convert_recovers_think_body_when_only_html(self):
        """只有知识库召回 + 思考 HTML 而无正文时，回捞思考正文，不能被残留知识库 HTML 干扰判空。"""
        agent = self._make_agent([ChatPrompt(id="m1", role="assistant", content=f"{self.REF_HTML}{self.THINK_HTML}")])

        msgs = convert_chat_history_to_messages(
            agent.chat_history,
            model_context_options=agent.model_context_options,
            model_name=agent.model_name,
            agent_info=agent.agent_info,
            generating_keyword=agent.generating_keyword,
            files=agent.files,
            support_vision=agent.support_vision,
        )

        ai_msgs = [m for m in msgs if isinstance(m, AIMessage)]
        assert len(ai_msgs) == 1
        assert ai_msgs[0].content == "深度思考"

    def test_cleanup_skips_non_str_content(self):
        content_list = [{"type": "text", "text": "hi"}]
        agent = self._make_agent([ChatPrompt(id="m1", role="assistant", content=content_list)])

        msgs = convert_chat_history_to_messages(
            agent.chat_history,
            model_context_options=agent.model_context_options,
            model_name=agent.model_name,
            agent_info=agent.agent_info,
            generating_keyword=agent.generating_keyword,
            files=agent.files,
            support_vision=agent.support_vision,
        )

        ai_msgs = [m for m in msgs if isinstance(m, AIMessage)]
        assert len(ai_msgs) == 1
        assert ai_msgs[0].content == content_list

    def test_cleanup_emptied_message_still_enters_llm(self):
        # 空 content 过滤发生在清理前（_build_llm_history_view 深拷贝阶段）；清理后变空的消息以空 content 进 LLM
        agent = self._make_agent(
            [ChatPrompt(id="m1", role="assistant", content='<ul class="knowledge-body"><li>x</li></ul>')]
        )

        msgs = convert_chat_history_to_messages(
            agent.chat_history,
            model_context_options=agent.model_context_options,
            model_name=agent.model_name,
            agent_info=agent.agent_info,
            generating_keyword=agent.generating_keyword,
            files=agent.files,
            support_vision=agent.support_vision,
        )

        ai_msgs = [m for m in msgs if isinstance(m, AIMessage)]
        assert len(ai_msgs) == 1
        assert ai_msgs[0].content == ""

    def test_remove_reference_doc_strips_each_pattern(self):
        content = f"前文{self.REF_HTML}后文"
        assert _remove_reference_doc(content) == "前文后文"

    @pytest.mark.parametrize(
        "role, content, keyword, expected_keep",
        [
            ("assistant", "生成中内容", "生成中", False),  # 命中：末条 assistant 含关键词 → 丢弃
            ("user", "生成中内容", "生成中", True),  # 末条非 assistant → 保留
            ("assistant", [{"type": "text", "text": "生成中"}], "生成中", True),  # 非 str content → 保留
            ("assistant", "普通回答", "生成中", True),  # 关键词不在 content → 保留
        ],
    )
    def test_clean_last_generating_assistant(self, role, content, keyword, expected_keep):
        original = content
        agent = self._make_agent([ChatPrompt(id="m1", role=role, content=original)], generating_keyword=keyword)

        msgs = convert_chat_history_to_messages(
            agent.chat_history,
            model_context_options=agent.model_context_options,
            model_name=agent.model_name,
            agent_info=agent.agent_info,
            generating_keyword=agent.generating_keyword,
            files=agent.files,
            support_vision=agent.support_vision,
        )

        if expected_keep:
            assert len(msgs) == 1
        else:
            assert len(msgs) == 0
        assert agent.chat_history[-1].content == original  # 账本原文无损

    def test_clean_last_generating_assistant_none_keyword_keeps(self):
        # generating_keyword 为 None（不传 agent_config）时跳过清理
        agent = self._make_agent([ChatPrompt(id="m1", role="assistant", content="生成中内容")])

        msgs = convert_chat_history_to_messages(
            agent.chat_history,
            model_context_options=agent.model_context_options,
            model_name=agent.model_name,
            agent_info=agent.agent_info,
            generating_keyword=agent.generating_keyword,
            files=agent.files,
            support_vision=agent.support_vision,
        )
        ai_msgs = [m for m in msgs if isinstance(m, AIMessage)]
        assert len(ai_msgs) == 1
        assert ai_msgs[0].content == "生成中内容"


# =====================================================================
# 取消/暂停场景测试
# =====================================================================


def _run_cancel_in_thread(agent, cancel_signal_fn, wait_signal_fn, cancel_after=0.5, timeout=15.0):
    """辅助函数：在子线程中消费流，满足条件后触发取消，返回 (sse_results, writer_created_contents)

    Args:
        agent: ChatCompletionAgent 实例（需已设置 event_handler=_ConcreteWriter）
        cancel_signal_fn: 取消函数，如 GeneratorStreamingHelper.cancel(thread_id)
        wait_signal_fn: 等待事件，流开始后触发取消
        cancel_after: wait_signal 触发后等待秒数
        timeout: 流结束超时
    """
    writer = agent.event_handler
    results = []
    stream_done = threading.Event()

    def consume():
        for each in agent.execute(ExecuteKwargs(stream=True)):
            results.append(json.loads(each[6:]))
        stream_done.set()

    t = threading.Thread(target=consume)
    t.start()
    wait_signal_fn.wait(timeout=10.0)
    time.sleep(cancel_after)
    cancel_signal_fn()
    stream_done.wait(timeout=timeout)
    t.join(timeout=5.0)
    return results, writer


class TestCancelScenarios:
    """取消场景端到端测试：验证取消后的事件流和 session 回写

    核心场景：
    - 取消 + 无 AI 文本输出（thinking/tool/MCP 等阶段）→ RUN_ERROR → writer 补写"用户已取消"
    - 取消 + 有 AI 文本输出（TEXT_MESSAGE_CONTENT 已出现）→ RUN_FINISHED(cancelled) → writer 正常回写
    - 模型错误 → RUN_ERROR(message=错误信息) → writer 回写错误消息 + error=True
    """

    def test_cancel_without_ai_output(self):
        """取消 + 无 AI 输出（工具调用阶段）→ 流正常结束，writer 补写暂停消息"""
        writer = _ConcreteWriter()
        llm = MockChatModel(
            mock_responses=[
                MockResponse(
                    content="", tool_calls=[{"name": "slow_task", "args": {"seconds": 5.0}, "id": "call_slow"}]
                ),
                MockResponse(content="任务已完成"),
            ],
            stream_chunk_size=2,
            loop=False,
        )
        thread_id = "test_cancel_no_output"
        agent = ChatCompletionAgent(
            thread_id=thread_id,
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[ChatPrompt(role="user", content="执行一个慢任务")],
            tools=[slow_task],
            event_handler=writer,
        )

        first_event = threading.Event()

        results = []
        stream_done = threading.Event()

        def consume():
            for each in agent.execute(ExecuteKwargs(stream=True)):
                results.append(json.loads(each[6:]))
                if not first_event.is_set():
                    first_event.set()
            stream_done.set()

        t = threading.Thread(target=consume)
        t.start()
        first_event.wait(timeout=10.0)
        time.sleep(0.5)
        GeneratorStreamingHelper.cancel(thread_id)
        stream_done.wait(timeout=15.0)
        t.join(timeout=5.0)

        # 流应有结束事件
        final_events = [r for r in results if r.get("type") in (EventType.RUN_ERROR, EventType.RUN_FINISHED)]
        assert len(final_events) >= 1, "流应有结束事件"
        # writer 应有回写内容或取消标记
        assert writer.is_cancelled or len(writer.created_contents) > 0

    def test_cancel_with_ai_output(self):
        """取消 + 有 AI 输出 → 流正常结束，writer 回写已有内容"""
        writer = _ConcreteWriter()
        llm = MockChatModel(
            mock_responses=[
                MockResponse(content="让我帮你查一下。"),
                MockResponse(
                    content="", tool_calls=[{"name": "slow_task", "args": {"seconds": 5.0}, "id": "call_slow"}]
                ),
                MockResponse(content="查询完成"),
            ],
            stream_chunk_size=2,
            loop=False,
        )
        thread_id = "test_cancel_with_output"
        agent = ChatCompletionAgent(
            thread_id=thread_id,
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[ChatPrompt(role="user", content="执行一个慢任务")],
            tools=[slow_task],
            event_handler=writer,
        )

        text_started = threading.Event()
        results = []
        stream_done = threading.Event()

        def consume():
            for each in agent.execute(ExecuteKwargs(stream=True)):
                _each = json.loads(each[6:])
                results.append(_each)
                if _each.get("type") == EventType.TEXT_MESSAGE_START and not text_started.is_set():
                    text_started.set()
            stream_done.set()

        t = threading.Thread(target=consume)
        t.start()
        text_started.wait(timeout=10.0)
        time.sleep(0.5)
        GeneratorStreamingHelper.cancel(thread_id)
        stream_done.wait(timeout=15.0)
        t.join(timeout=5.0)

        final_events = [r for r in results if r.get("type") in (EventType.RUN_ERROR, EventType.RUN_FINISHED)]
        assert len(final_events) >= 1, "流应有结束事件"
        assistant_contents = [c for c in writer.created_contents if c.get("role") == PromptRole.ASSISTANT.value]
        assert len(assistant_contents) >= 1

    def test_model_error_writes_error_message(self):
        """模型错误 → RUN_ERROR + writer 回写错误消息 + error=True"""
        writer = _ConcreteWriter()
        llm = MockChatModel(responses=[""], sleep_time=0)

        with patch.object(llm, "_astream", side_effect=Exception("Authentication failed")):
            agent = ChatCompletionAgent(
                chat_model=llm,
                checkpointer=MemorySaver(),
                chat_history=[ChatPrompt(role="user", content="hi")],
                event_handler=writer,
            )
            results = [json.loads(each[6:]) for each in agent.execute(ExecuteKwargs(stream=True))]

        error_events = [r for r in results if r.get("type") == EventType.RUN_ERROR]
        assert len(error_events) >= 1
        assert "Authentication failed" in error_events[0].get("message", "")

        error_contents = [
            c
            for c in writer.created_contents
            if c.get("role") == PromptRole.ASSISTANT.value and c.get("status") == "error"
        ]
        assert len(error_contents) >= 1
        prop = error_contents[0].get("property", {})
        assert prop.get("builtin_property", {}).get("error") is True
        assert writer.is_cancelled is False

    def test_normal_finish_with_writer(self):
        """回归：正常完成 → writer 回写 status=complete，不设置 _is_cancelled"""
        writer = _ConcreteWriter()
        llm = MockChatModel(responses=["你好，我可以帮你。"], stream_chunk_size=2)
        agent = ChatCompletionAgent(
            chat_model=llm,
            checkpointer=MemorySaver(),
            chat_history=[ChatPrompt(role="user", content="你好")],
            event_handler=writer,
        )
        results = [json.loads(each[6:]) for each in agent.execute(ExecuteKwargs(stream=True))]

        finished_events = [r for r in results if r.get("type") == EventType.RUN_FINISHED]
        assert len(finished_events) >= 1
        assert finished_events[0].get("runId") != RunId.CANCELLED

        assert writer.is_cancelled is False
        assistant_contents = [c for c in writer.created_contents if c.get("role") == PromptRole.ASSISTANT.value]
        assert len(assistant_contents) >= 1
        assert assistant_contents[0].get("status") == "complete"


# =====================================================================
# BaseSessionWriter 取消回写单元测试
# =====================================================================


class TestSessionWriterCancelUnit:
    """BaseSessionWriter 取消/暂停回写逻辑的单元测试

    覆盖 writer 级别的边界场景（不易通过端到端触发）：
    - 取消 + 仅有 thinking/streaming 部分内容 → 补写"用户已取消"
    - 取消 + model_end 已回写 → 不补写暂停消息
    - RUN_FINISHED(cancelled) + 无 AI 输出 → 补写暂停消息
    - 真正运行错误 → 回写错误消息 + builtin_property.error=True
    - 常量一致性
    """

    def test_cancel_error_with_thinking_writes_reasoning_and_paused(self):
        """取消 + thinking 内容 → 回写 reasoning + 补写"用户已取消" + status=error"""
        writer = _ConcreteWriter()
        writer._thinking_content = "正在深度思考中..."
        writer.handle_run_error(RunErrorEvent(type=EventType.RUN_ERROR, message=RunId.CANCELLED_MESSAGE))

        assert writer.is_cancelled is True
        assert any(c.get("role") == PromptRole.REASONING.value for c in writer.created_contents)
        assert any(
            c.get("role") == PromptRole.ASSISTANT.value
            and c.get("status") == "error"
            and c.get("content") == "用户已取消"
            for c in writer.created_contents
        )

    def test_cancel_error_no_content_writes_only_paused(self):
        """取消 + 完全无内容 → 仅补写"用户已取消" + status=error"""
        writer = _ConcreteWriter()
        writer.handle_run_error(RunErrorEvent(type=EventType.RUN_ERROR, message=RunId.CANCELLED_MESSAGE))

        assert len(writer.created_contents) == 1
        assert writer.created_contents[0]["content"] == "用户已取消"
        assert writer.created_contents[0]["status"] == "error"

    def test_cancel_run_finished_no_output_writes_paused(self):
        """RUN_FINISHED(cancelled) + 无 AI 输出 → 补写"用户已取消"（Flow Agent 任务已启动场景）"""
        writer = _ConcreteWriter()
        writer.handle_run_finished(
            RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id="t1", run_id=RunId.CANCELLED)
        )

        assert writer.is_cancelled is True
        assert any(c.get("content") == "用户已取消" and c.get("status") == "error" for c in writer.created_contents)

    def test_cancel_error_then_run_finished_writes_paused_once(self):
        """RUN_ERROR 与 RUN_FINISHED 连续到达时，不重复补写取消消息。"""
        writer = _ConcreteWriter()
        writer.handle_run_error(RunErrorEvent(type=EventType.RUN_ERROR, message=RunId.CANCELLED_MESSAGE))
        writer.handle_run_finished(
            RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id="t1", run_id=RunId.CANCELLED)
        )

        paused = [
            content
            for content in writer.created_contents
            if content.get("content") == "用户已取消" and content.get("status") == "error"
        ]
        assert len(paused) == 1

    def test_concurrent_cancel_events_write_paused_once(self):
        """generator 与 producer 并发分发取消事件时，也只回写一次。"""
        writer = _ConcreteWriter()
        write_entered = threading.Event()
        allow_write = threading.Event()
        original_write = writer._write_assistant_message

        def slow_write(*args, **kwargs):
            write_entered.set()
            assert allow_write.wait(timeout=1.0)
            return original_write(*args, **kwargs)

        writer._write_assistant_message = slow_write
        error_thread = threading.Thread(
            target=writer.handle_run_error,
            args=(RunErrorEvent(type=EventType.RUN_ERROR, message=RunId.CANCELLED_MESSAGE),),
        )
        error_thread.start()
        assert write_entered.wait(timeout=1.0)

        finished_thread = threading.Thread(
            target=writer.handle_run_finished,
            args=(RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id="t1", run_id=RunId.CANCELLED),),
        )
        finished_thread.start()
        allow_write.set()
        error_thread.join(timeout=1.0)
        finished_thread.join(timeout=1.0)

        assert not error_thread.is_alive()
        assert not finished_thread.is_alive()

        paused = [
            content
            for content in writer.created_contents
            if content.get("content") == "用户已取消" and content.get("status") == "error"
        ]
        assert len(paused) == 1

    def test_cancel_with_model_end_written_no_paused(self):
        """取消 + model_end 已回写 → 不补写暂停消息（AI 已输出文本场景）"""
        writer = _ConcreteWriter()
        writer._model_end_written = True
        writer.handle_run_finished(
            RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id="t1", run_id=RunId.CANCELLED)
        )

        assert not any(c.get("content") == "用户已取消" and c.get("status") == "error" for c in writer.created_contents)

    def test_real_error_writes_error_with_builtin_flag(self):
        """真正运行错误 → 回写错误消息 + builtin_property.error=True"""
        writer = _ConcreteWriter()
        writer.handle_run_error(RunErrorEvent(type=EventType.RUN_ERROR, message="模型调用异常"))

        assert writer.is_cancelled is False
        error = next(c for c in writer.created_contents if c.get("status") == "error")
        assert error.get("content") == "模型调用异常"
        assert error.get("property", {}).get("builtin_property", {}).get("error") is True

    def test_normal_finish_thinking_only_writes_empty_assistant(self):
        """回归：正常完成 + 仅有 thinking → 空 assistant(status=complete)，非"用户已取消" """
        writer = _ConcreteWriter()
        writer._thinking_content = "思考过程..."
        writer.handle_run_finished(RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id="t1", run_id="run-123"))

        assert any(c.get("role") == PromptRole.REASONING.value for c in writer.created_contents)
        assistant = next(c for c in writer.created_contents if c.get("role") == PromptRole.ASSISTANT.value)
        assert assistant.get("status") == "complete"
        assert assistant.get("content") != "用户已取消"

    def test_constants_consistency(self):
        """PAUSED_CONTENT_MESSAGE 和 RunId.CANCELLED_MESSAGE 应一致为"用户已取消" """
        assert BaseSessionWriter.PAUSED_CONTENT_MESSAGE == RunId.CANCELLED_MESSAGE == "用户已取消"


class TestCancelRunErrorDedupe:
    """取消 RUN_ERROR SSE 幂等：同一 run 只应下发一条 message=用户已取消 的 RUN_ERROR。"""

    def test_mark_cancel_run_error_emitted_is_idempotent(self):
        from aidev_agent.core.ag_ui.agent import LangGraphAgent

        agent = LangGraphAgent.__new__(LangGraphAgent)
        agent.active_run = {"cancel_run_error_emitted": False}

        assert agent._mark_cancel_run_error_emitted() is True
        assert agent.active_run["cancel_run_error_emitted"] is True
        assert agent._mark_cancel_run_error_emitted() is False


# ---------------------------------------------------------------------------
# TestAgentFactory2Chat: 验证 AgentFactory → ChatBuilder → ChatCompletionAgent
# 字段映射正确性
# ---------------------------------------------------------------------------


def _build_factory_raw(**overrides) -> dict:
    """构造完整的平台原始数据，模拟 retrieve_agent_config 返回值。"""
    raw = {
        "agent_name": "Factory Test Agent",
        "conversation_settings": {
            "opening_remark": "Hello!",
            "commands": [],
        },
        "prompt_setting": {
            "content": [{"role": "system", "content": "你是一个翻译助手"}],
            "llm_code": "test-llm-v1",
            "non_thinking_llm": "test-llm-lite",
            "llm_token_limit": 28000,
            "max_tokens": 20480,
            "tool_output_compress_thrd": 4096,
            "support_upload": {"vision": True},
            "temperature": 0.7,
        },
        "intent_recognition": {
            "agent_type": "deepseek_r1",
            "knowledges": [],
        },
        "knowledgebase_settings": {
            "knowledgebases": [10, 20],
            "retriever_code": "default_retriever",
            "query_function": "semantic",
            "document_fragment_count": 0,
            "knowledge_resource_fine_grained_score_type": "LLM",
            "knowledge_resource_reject_threshold": [0.5, 0.68],
            "independent_query_mode": "REWRITE",
            "polish": False,
            "origin": True,
            "knowledge_template_id": 1,
            "is_response_when_no_knowledgebase_match": True,
            "rejection_message": "抱歉，无法回答",
        },
        "related_tools": ["tool-a", "tool-b"],
        "related_skills": [{"skill_id": "s1"}],
        "mcp_server_config": {"mcpServers": {}},
    }
    raw.update(overrides)
    return raw


class _FactoryStubRM(BaseResourceManager):
    """Stub resource_manager，mock retrieve_agent_config 和其他 retrieve/construct 方法。"""

    def __init__(self, raw=None):
        super().__init__(app_code="test-code", app_secret="test-secret")
        self._raw = raw or _build_factory_raw()

    def retrieve_agent_config(self, agent_code, version=None, **kwargs):
        return self._raw

    def get_client(self, **kwargs):
        return MagicMock()

    def retrieve_knowledgebase(self, id, **kwargs):
        return {"id": id, "name": f"kb-{id}"}

    def retrieve_knowledge(self, id, **kwargs):
        return {"id": id, "name": f"knowledge-{id}"}

    def construct_tool(self, tool_code, **kwargs):
        mock_tool = MagicMock()
        mock_tool.name = tool_code
        return mock_tool

    def construct_mcp(self, mcp_config, username=None, executor_info=None, **kwargs):
        from aidev_agent.packages.langchain_core.tools.base import McpToolsResult

        return McpToolsResult(tools=[], fetch_failures=[])

    def resolve_access_token(self, username=None):
        return "test-token"


def _build_legacy_agent_config() -> AgentConfig:
    """构造外部旧 resource_manager 可能返回的旧版 AgentConfig。"""
    return AgentConfig.model_validate(
        {
            "agent_code": "legacy-agent",
            "agent_name": "Legacy Agent",
            "chat_model": "test-llm-v1",
            "non_thinking_llm": "test-llm-lite",
            "fast_llm": "test-llm-lite",
            "role_prompts": [{"role": "system", "content": "legacy role"}],
            "knowledgebase_ids": [10],
            "knowledge_ids": [100],
            "tool_codes": [],
            "mcp_server_config": {},
            "related_skills": [],
            "model_context_options_data": {},
            "knowledge_query_options_data": {},
            "agent_options": {
                "intent_recognition_options": {
                    "agent_type": "deepseek_r1",
                    "tool_output_compress_thrd": 4096,
                    "with_index_specific_search_init": False,
                },
                "knowledge_query_options": {
                    "llm_token_limit": 28000,
                    "document_fragment_count": 3,
                    "knowledge_resource_rough_recall_topk": 99,
                    "rejection_message": "旧拒答",
                },
            },
        }
    )


class TestAgentFactory2Chat:
    """验证 AgentFactory 使用 ChatBuilder 后 ChatCompletionAgent 各字段被正确赋值。"""

    @staticmethod
    def _build_agent(raw=None):
        """通过 AgentInstanceFactory.build_agent 构建并返回 ChatCompletionAgent。"""
        from aidev_agent.enums import AgentBuildType
        from aidev_agent.enums import AgentType as AT
        from aidev_agent.services.agent.factory import AgentInstanceFactory

        rm = _FactoryStubRM(raw=raw or _build_factory_raw())
        with patch.object(ChatModel, "get_setup_instance", return_value=MagicMock()):
            agent = AgentInstanceFactory.build_agent(
                agent_code="test-agent",
                agent_type=AT.CHAT,
                build_type=AgentBuildType.DIRECT,
                resource_manager=rm,
                checkpointer=MemorySaver(),
            )

        return agent

    def test_legacy_agent_config_fallback_options_for_builder(self):
        """外部旧 AgentConfig 仅返回 agent_options 时，Builder 应迁移出新配置。"""
        from aidev_agent.enums import AgentType as AT
        from aidev_agent.services.agent.chat import ChatAgentBuilder
        from aidev_agent.services.agent.registry import AgentBuildContext

        ctx = AgentBuildContext(
            agent_code="legacy-agent",
            agent_type=AT.CHAT,
            resource_manager=_FactoryStubRM(),
            agent_config=_build_legacy_agent_config(),
        )
        builder = ChatAgentBuilder(ctx)

        mcs = builder.build_model_context_options()
        kq = builder.build_knowledge_query_options()

        assert isinstance(mcs, ModelContextSettings)
        assert mcs.llm_code_agent_type == "deepseek_r1"
        assert mcs.tool_output_compress_thrd == 4096
        assert mcs.llm_token_limit == 28000
        assert kq.knowledge_resource_rough_recall_topk == 3
        assert kq.rejection_message == "旧拒答"
        assert kq.with_index_specific_search_init is False

    def test_get_agent_uses_migrated_legacy_agent_options(self):
        """migration_v1 后，_get_agent 应向下传新配置且不传旧字段。"""
        agent_cls = MagicMock()
        agent_cls.get_agent_executor.return_value = (MagicMock(), {})
        legacy_config = _build_legacy_agent_config()
        agent = ChatCompletionAgent(
            chat_model=MockChatModel(responses=["hi"]),
            checkpointer=MemorySaver(),
            chat_model_non_thinking=MockChatModel(responses=["hi"]),
            agent_cls=agent_cls,
            agent_options=legacy_config.agent_options,
            knowledge_bases=[{"id": 10}],
            knowledges=[{"id": 100}],
        )
        agent.migration_v1()

        agent._get_agent([HumanMessage(content="hi")], execute_kwargs=ExecuteKwargs())

        kwargs = agent_cls.get_agent_executor.call_args.kwargs
        assert "agent_options" not in kwargs
        assert kwargs["model_context_options"].llm_code_agent_type == "deepseek_r1"
        assert kwargs["model_context_options"].llm_token_limit == 28000
        assert kwargs["knowledge_query_options"].knowledge_resource_rough_recall_topk == 3
        assert kwargs["knowledge_query_options"].knowledge_bases == [{"id": 10}]
        assert kwargs["knowledge_query_options"].knowledge_items == [{"id": 100}]

    def test_execute_migration_v1_handles_legacy_non_thinking_llm_and_agent_options(self):
        """execute 入口应迁移旧 non_thinking_llm 与旧 agent_options。"""
        legacy_config = _build_legacy_agent_config()
        migrated_non_thinking = MockChatModel(responses=["non-thinking"])
        agent = ChatCompletionAgent(
            chat_model=MockChatModel(responses=["hi"]),
            checkpointer=MemorySaver(),
            non_thinking_llm="legacy-lite",
            agent_options=legacy_config.agent_options,
            messages=[HumanMessage(content="hi")],
        )

        with (
            patch.object(ChatModel, "get_setup_instance", return_value=migrated_non_thinking) as mock_setup,
            patch.object(agent, "_execute", return_value="ok") as mock_execute,
        ):
            result = agent.execute(ExecuteKwargs())

        assert result == "ok"
        mock_setup.assert_called_once_with(model="legacy-lite")
        assert agent.chat_model_non_thinking is migrated_non_thinking
        assert agent.model_context_options.llm_code_agent_type == "deepseek_r1"
        assert agent.knowledge_query_options.knowledge_resource_rough_recall_topk == 3
        mock_execute.assert_called_once()

    def test_execute_lazy_processor_carries_executor_into_ticket_creator(self):
        """CR-01 回归：execute() 惰性构造的 InterruptProcessor 的 ApprovalHandler 注入 ticket_creator。

        经真实 chat.py execute() 构造链路（handlers dict 注入，D-03/U-01），断言 executor
        从 execute_kwargs 流入 resource_manager.create_tool_approval 的 username
        （X-BKAIDEV-USER 身份头）。修复前此处 ctx.executor 恒为 None → 建单丢失操作者身份。
        """
        from aidev_agent.packages.interrupt_manager.types import ProcessorContext

        class _Rm:
            def __init__(self):
                self.create_calls: list[tuple[dict, str | None]] = []

            def create_tool_approval(self, payload: dict, *, username: str | None = None, **kwargs) -> dict:
                self.create_calls.append((payload, username))
                return {"ticket": {"sn": "REQ-CR01"}, "callback_token": "cb-cr01"}

        rm = _Rm()
        agent = ChatCompletionAgent(
            chat_model=MockChatModel(responses=["hi"]),
            checkpointer=MemorySaver(),
            resource_manager=rm,
            messages=[HumanMessage(content="hi")],
            thread_id="t-cr01",
        )

        captured_processor = {}

        def _fake_execute(messages, execute_kwargs):
            captured_processor["processor"] = agent.interrupt_processor
            return "ok"

        with patch.object(agent, "_execute", side_effect=_fake_execute):
            agent.execute(ExecuteKwargs(executor="bob", session_code="sess-cr01"))

        processor = captured_processor["processor"]
        assert processor is not None, "execute() 应惰性构造 processor"
        # D-03/U-01：processor 经 handlers dict 注入 approval handler（自持 RM + ticket_creator）
        approval_handler = processor._handlers[InterruptReason.TOOL_APPROVAL.value]
        assert approval_handler is not None
        assert approval_handler.resource_manager is rm
        assert approval_handler._ticket_creator is not None, "U-01：ApprovalHandler 应自持 ticket_creator"
        assert approval_handler._ticket_creator._username == "bob"

        # 真实 dispatch：经构造的 processor 走 dispatch_interrupts，executor 应流入建单 username
        task_value = {
            "reason": TOOL_APPROVAL_REASON,
            "target_type": "tool",
            "toolCallId": "call_cr01",
            "toolName": "测试工具",
            "toolCode": "test_tool",
            "toolArgs": {"a": 1},
            "approval": {"enabled": True, "approvers": ["approver-a"]},
        }
        intr = SimpleNamespace(value=task_value, id="int-approval-call_cr01")
        task = SimpleNamespace(name="tools", id="task-call_cr01", interrupts=(intr,))
        processor.dispatch_interrupts(
            [task],
            ProcessorContext(session_code="sess-cr01", thread_id="t-cr01"),
        )

        assert len(rm.create_calls) == 1, "dispatch_interrupts 应触发一次建单"
        _, username = rm.create_calls[0]
        assert username == "bob", f"CR-01：executor 应流入建单 username，实际 {username!r}"

    @pytest.mark.parametrize(
        "prompt_content",
        [
            # collection 类型：hidden-system 提示词
            [{"role": "hidden-system", "content": "你是一个专业的中英文翻译官"}],
            # user_define 类型：system 提示词
            [{"role": "system", "content": "你是一个人工智能助手"}],
        ],
    )
    def test_chat_history_does_not_prepend_role_prompts(self, prompt_content):
        """role_prompts 不再前置到 chat_history，role/system 交由注入挂点延迟拼接。"""
        raw = _build_factory_raw()
        raw["prompt_setting"]["content"] = prompt_content
        agent = self._build_agent(raw=raw)
        # chat_history 只含 session_context_data 转换结果；本测试无会话数据，故为空，
        # 不再包含 role_prompts 的 system 提示词（role/system 由注入挂点延迟拼接）。
        assert agent.chat_history == []

    def test_chat_model_from_llm_code(self):
        """prompt_setting.llm_code → chat_model（通过 ChatModel.get_setup_instance），同时验证 model_name 和 temperature"""
        captured_calls = []

        def _capture_setup_instance(**kwargs):
            captured_calls.append(kwargs)
            mock_model = MagicMock()
            mock_model.model_name = kwargs.get("model", "")
            return mock_model

        from aidev_agent.enums import AgentBuildType
        from aidev_agent.enums import AgentType as AT
        from aidev_agent.services.agent.factory import AgentInstanceFactory

        rm = _FactoryStubRM(raw=_build_factory_raw())
        with patch.object(ChatModel, "get_setup_instance", side_effect=_capture_setup_instance):
            agent = AgentInstanceFactory.build_agent(
                agent_code="test-agent",
                agent_type=AT.CHAT,
                build_type=AgentBuildType.DIRECT,
                resource_manager=rm,
                checkpointer=MemorySaver(),
            )

        assert agent.chat_model is not None
        # 第一次调用是 build_chat_model
        assert captured_calls[0]["model"] == "test-llm-v1"
        assert captured_calls[0]["temperature"] == 0.7
        assert captured_calls[0]["max_tokens"] == 20480
        assert agent.model_name == "test-llm-v1"

    def test_chat_model_non_thinking_from_prompt_setting(self):
        """prompt_setting.non_thinking_llm → chat_model_non_thinking（通过 ChatModel.get_setup_instance）"""
        captured_calls = []

        def _capture_setup_instance(**kwargs):
            captured_calls.append(kwargs)
            mock_model = MagicMock()
            mock_model.model_name = kwargs.get("model", "")
            return mock_model

        from aidev_agent.enums import AgentBuildType
        from aidev_agent.enums import AgentType as AT
        from aidev_agent.services.agent.factory import AgentInstanceFactory

        rm = _FactoryStubRM(raw=_build_factory_raw())
        with patch.object(ChatModel, "get_setup_instance", side_effect=_capture_setup_instance):
            agent = AgentInstanceFactory.build_agent(
                agent_code="test-agent",
                agent_type=AT.CHAT,
                build_type=AgentBuildType.DIRECT,
                resource_manager=rm,
                checkpointer=MemorySaver(),
            )

        assert agent.chat_model_non_thinking is not None
        # 第二次调用是 build_chat_model_non_thinking
        assert captured_calls[1]["model"] == "test-llm-lite"

    def test_chat_model_non_thinking_fallback_to_chat_model(self):
        """non_thinking_llm 未配置时回退到 llm_code，chat_model_non_thinking 使用主模型"""
        captured_calls = []

        def _capture_setup_instance(**kwargs):
            captured_calls.append(kwargs)
            mock_model = MagicMock()
            mock_model.model_name = kwargs.get("model", "")
            return mock_model

        from aidev_agent.enums import AgentBuildType
        from aidev_agent.enums import AgentType as AT
        from aidev_agent.services.agent.factory import AgentInstanceFactory

        raw = _build_factory_raw()
        raw["prompt_setting"].pop("non_thinking_llm", None)
        rm = _FactoryStubRM(raw=raw)
        with patch.object(ChatModel, "get_setup_instance", side_effect=_capture_setup_instance):
            agent = AgentInstanceFactory.build_agent(
                agent_code="test-agent",
                agent_type=AT.CHAT,
                build_type=AgentBuildType.DIRECT,
                resource_manager=rm,
                checkpointer=MemorySaver(),
            )

        # non_thinking_llm 回退到 llm_code，所以 chat_model_non_thinking 使用主模型
        assert agent.chat_model_non_thinking is not None
        assert captured_calls[1]["model"] == "test-llm-v1"

    def test_model_context_options_fields(self):
        """llm_token_limit / max_tokens / tool_output_compress_thrd → model_context_options"""
        agent = self._build_agent()
        mcs = agent.model_context_options
        assert isinstance(mcs, ModelContextSettings)
        assert mcs.llm_token_limit == 28000
        assert mcs.tool_output_compress_thrd == 4096

    def test_intent_recognition_agent_type_to_llm_code_agent_type(self):
        """intent_recognition.agent_type → model_context_options.llm_code_agent_type"""
        agent = self._build_agent()
        assert agent.model_context_options.llm_code_agent_type == "deepseek_r1"

    def test_support_vision_from_support_upload(self):
        """prompt_setting.support_upload.vision → support_vision"""
        agent = self._build_agent()
        assert agent.support_vision is True

    def test_support_vision_false(self):
        """support_upload.vision=False 时 support_vision 为 False"""
        raw = _build_factory_raw()
        raw["prompt_setting"]["support_upload"] = {"vision": False}
        agent = self._build_agent(raw=raw)
        assert agent.support_vision is False

    def test_support_vision_follows_hot_swapped_chat_model(self):
        """默认模型 support_upload.vision=True，热切换到非视觉模型后按本轮 chat_model 降级。

        复现：aidev-chat-auto 的 info 仍允许上传，但本轮 chat_model 为 DeepSeek-V4-Flash
        时，binary 图片不得内联进主模型输入。
        """

        class _HotSwapRM(_FactoryStubRM):
            def get_agent_config(self, agent_code, version=None, **kwargs):
                config = super().get_agent_config(agent_code, version=version, **kwargs)
                config.chat_model = "deepseek-v4-flash"
                config.support_vision = False
                return config

        rm = _HotSwapRM(raw=_build_factory_raw())
        with patch.object(ChatModel, "get_setup_instance", return_value=MagicMock()):
            agent = AgentInstanceFactory.build_agent(
                agent_code="test-agent",
                agent_type=AT.CHAT,
                build_type=AgentBuildType.DIRECT,
                resource_manager=rm,
                checkpointer=MemorySaver(),
            )

        assert agent.support_vision is False
        agent.chat_history = [
            ChatPrompt(
                role=PromptRole.USER.value,
                content=[
                    {
                        "type": "binary",
                        "id": "files/image.png",
                        "url": "https://example.test/image.png",
                        "mime_type": "image/png",
                    },
                    {"type": "text", "text": "描述这张图片"},
                ],
            )
        ]
        history = agent._build_llm_history()
        converted = convert_chat_history_to_messages(
            history,
            model_context_options=agent.model_context_options,
            model_name="deepseek-v4-flash",
            agent_info=agent.agent_info,
            generating_keyword=agent.generating_keyword,
            files=[],
            support_vision=agent.support_vision,
        )
        human = next(message for message in converted if isinstance(message, HumanMessage))
        assert human.content[0]["type"] == "text"
        assert "files/image.png" in human.content[0]["text"]
        assert not any(item.get("type") in {"binary", "image_url"} for item in human.content)

    def test_build_support_vision_prefers_resolved_chat_model_flag(self):
        """本轮 chat_model 已解析出 support_vision 时，不再读默认模型的 support_upload。"""
        config = _build_legacy_agent_config()
        config.model_context_options_data["support_upload"] = {"vision": True}
        config.support_vision = False
        ctx = AgentBuildContext(
            agent_code="legacy-agent",
            agent_type=AT.CHAT,
            resource_manager=_FactoryStubRM(),
            agent_config=config,
        )
        assert ChatAgentBuilder(ctx).build_support_vision() is False

    def test_build_support_vision_falls_back_to_support_upload(self):
        """未解析 support_vision 时回落 support_upload.vision，兼容手写 AgentConfig。"""
        config = _build_legacy_agent_config()
        config.model_context_options_data["support_upload"] = {"vision": True}
        config.support_vision = None
        ctx = AgentBuildContext(
            agent_code="legacy-agent",
            agent_type=AT.CHAT,
            resource_manager=_FactoryStubRM(),
            agent_config=config,
        )
        assert ChatAgentBuilder(ctx).build_support_vision() is True

    def test_knowledge_query_options_from_knowledgebase_settings(self):
        """knowledgebase_settings 相关配置 → knowledge_query_options，document_fragment_count=0 不映射 rough_recall_topk"""
        agent = self._build_agent()
        kq = agent.knowledge_query_options
        assert isinstance(kq, KnowledgeSettings)
        assert kq.is_response_when_no_knowledgebase_match is True
        assert kq.rejection_message == "抱歉，无法回答"
        assert kq.knowledge_resource_fine_grained_score_type.value == "LLM"
        assert kq.knowledge_resource_reject_threshold == (0.5, 0.68)
        assert kq.independent_query_mode.value == "REWRITE"
        assert kq.knowledge_template_id == 1
        assert kq.knowledge_resource_rough_recall_topk == KnowledgeSettings().knowledge_resource_rough_recall_topk

    def test_knowledge_bases_populated(self):
        """knowledgebase_settings.knowledgebases → knowledge_bases（_get_agent 时合并到 knowledge_query_options）"""
        agent = self._build_agent()
        assert len(agent.knowledge_bases) == 2
        assert agent.knowledge_bases[0]["id"] == 10
        assert agent.knowledge_bases[1]["id"] == 20

    def test_related_skills(self):
        """related_skills → skills"""
        agent = self._build_agent()
        assert agent.skills == [{"skill_id": "s1"}]

    def test_tools_from_related_tools(self):
        """related_tools → tools"""
        agent = self._build_agent()
        assert len(agent.tools) == 2


# ---------------------------------------------------------------------------
# TestTerminalResumeReplay: resume 的 graph 已终态时从 checkpoint 重放
# 覆盖三个新增私有方法的核心分支，纯逻辑、不依赖真实 LLM / graph。
# ---------------------------------------------------------------------------

# chat.py 内被 patch 的模块级符号路径
_CHAT_MODULE = "aidev_agent.services.agent.chat"

# aidev_agent.py 内被 patch 的模块级符号路径（迁移后 langchain_messages_to_streaming_events 在此）
_AGUI_MODULE = "aidev_agent.core.ag_ui.aidev_agent"


def _parse_sse(chunk: str) -> dict:
    """解析 EventEncoder().encode(...) 产出的 "data: {json}\\n\\n" 形态。"""
    return json.loads(chunk[len("data: ") :])


def _fake_graph_state(next_nodes=(), interrupts=None, messages=None):
    """构造一个最小的 LangGraph StateSnapshot 替身（仅含被读取的字段）。"""
    task = SimpleNamespace(interrupts=list(interrupts or []))
    return SimpleNamespace(
        next=tuple(next_nodes),
        tasks=[task],
        values={"messages": list(messages or [])},
    )


def _seed_agent() -> ChatCompletionAgent:
    """方法不依赖 self 的运行期状态，用最小种子实例即可。"""
    return ChatCompletionAgent(chat_model=MockChatModel(responses=["x"]), checkpointer=MemorySaver())


def _mock_agui_entry(emit_approval_finished: bool = False) -> MagicMock:
    entry = MagicMock()
    entry._should_emit_resume_approval_finished.return_value = emit_approval_finished
    return entry


def _real_agui_entry(emit_approval_finished: bool = False, approval_event=None):
    """构造绕过 __init__ 的 AidevAGUIAgent 实例，仅满足 build_terminal_replay_stream 的 self 依赖。"""
    entry = AidevAGUIAgent.__new__(AidevAGUIAgent)
    entry._approve_result = "approved" if emit_approval_finished else None
    entry._approval_interrupts = (
        [{"reason": TOOL_APPROVAL_REASON, "id": "approval-run"}] if emit_approval_finished else []
    )
    entry._ask_user_question_interrupts = []
    entry._event_handler = None
    entry._tool_mapping = {}
    entry._mcp_fetch_failures = []
    if approval_event is not None:
        # 覆盖 _build_resume_approval_finished_event 返回指定事件
        entry._build_resume_approval_finished_event = lambda input: approval_event
    return entry


class TestTerminalResumeReplay:
    """终态 resume 从 checkpoint 重放的单元测试"""

    # ---------------- build_terminal_replay_stream ----------------

    def test_replay_event_stream_emits_expected_sequence(self):
        """终态重放应产出 RUN_STARTED → RUN_FINISHED（续流不下发 MESSAGES_SNAPSHOT）"""
        entry = _real_agui_entry(emit_approval_finished=False)
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")

        events = [_parse_sse(e) for e in entry.build_terminal_replay_stream(agent_input)]
        types_seq = [e["type"] for e in events]
        assert types_seq == [
            EventType.RUN_STARTED,
            EventType.RUN_FINISHED,
        ]
        # 续流场景不应下发 MESSAGES_SNAPSHOT
        assert EventType.MESSAGES_SNAPSHOT not in types_seq
        run_finished = events[-1]
        assert run_finished["runId"] == "r1"
        assert run_finished["threadId"] == "t1"
        assert "timestamp" not in run_finished

    def test_replay_event_stream_run_id_fallback_when_missing(self):
        """agent_input.run_id 缺失时应回退到自动生成的 run_id（RUN_STARTED 与 RUN_FINISHED 一致）"""
        entry = _real_agui_entry(emit_approval_finished=False)
        agent_input = SimpleNamespace(thread_id="t1", run_id=None)

        events = [_parse_sse(e) for e in entry.build_terminal_replay_stream(agent_input)]
        started = next(e for e in events if e["type"] == EventType.RUN_STARTED)
        finished = next(e for e in events if e["type"] == EventType.RUN_FINISHED)
        assert started["runId"]
        assert started["runId"] == finished["runId"]

    def test_replay_event_stream_prepends_approval_finished(self):
        """审批续流场景应在最前面补一条终态 RUN_FINISHED（更新中断卡片）"""
        approval_event = RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id="t1", run_id="approval-run")
        entry = _real_agui_entry(emit_approval_finished=True, approval_event=approval_event)
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")

        events = [_parse_sse(e) for e in entry.build_terminal_replay_stream(agent_input)]
        types_seq = [e["type"] for e in events]
        assert types_seq == [
            EventType.RUN_FINISHED,  # 审批终态卡片
            EventType.RUN_STARTED,
            EventType.RUN_FINISHED,
        ]
        assert events[0]["runId"] == "approval-run"

    def test_replay_event_stream_swallows_approval_finished_error(self):
        """审批终态事件构造异常时不应中断重放（仍输出 RUN_STARTED/RUN_FINISHED）"""
        entry = _real_agui_entry(emit_approval_finished=True)

        def _raise(input):
            raise RuntimeError("boom")

        entry._build_resume_approval_finished_event = _raise
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")

        events = [_parse_sse(e) for e in entry.build_terminal_replay_stream(agent_input)]
        types_seq = [e["type"] for e in events]
        assert types_seq == [
            EventType.RUN_STARTED,
            EventType.RUN_FINISHED,
        ]

    def test_replay_event_stream_emits_ai_text_message(self):
        """checkpoint 片段含 AIMessage 文本 → 在 RUN_STARTED/RUN_FINISHED 之间补发流式增量事件"""
        entry = _real_agui_entry(emit_approval_finished=False)
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")
        replayable = [AIMessage(content="hello world", id="ai-1")]

        events = [_parse_sse(e) for e in entry.build_terminal_replay_stream(agent_input, replayable)]
        types_seq = [e["type"] for e in events]
        assert types_seq == [
            EventType.RUN_STARTED,
            EventType.TEXT_MESSAGE_START,
            EventType.TEXT_MESSAGE_CONTENT,
            EventType.TEXT_MESSAGE_END,
            EventType.RUN_FINISHED,
        ]
        # message_id 须保留 DB 原值，前端按 id 合并不会产生新卡片
        text_events = [
            e
            for e in events
            if e["type"]
            in (
                EventType.TEXT_MESSAGE_START,
                EventType.TEXT_MESSAGE_CONTENT,
                EventType.TEXT_MESSAGE_END,
            )
        ]
        assert all(e["messageId"] == "ai-1" for e in text_events)
        content_event = next(e for e in events if e["type"] == EventType.TEXT_MESSAGE_CONTENT)
        assert content_event["delta"] == "hello world"

    def test_replay_event_stream_emits_tool_call_with_args(self):
        """checkpoint 片段含 AIMessage(tool_calls) + ToolMessage → 完整补发 TOOL_CALL_* 三段 + RESULT"""
        entry = _real_agui_entry(emit_approval_finished=False)
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")
        replayable = [
            AIMessage(
                content="",
                id="ai-1",
                tool_calls=[{"id": "call-1", "name": "my_tool", "args": {"x": 1}, "type": "tool_call"}],
            ),
            ToolMessage(content="ok", id="tool-1", tool_call_id="call-1"),
        ]

        events = [_parse_sse(e) for e in entry.build_terminal_replay_stream(agent_input, replayable)]
        types_seq = [e["type"] for e in events]
        assert types_seq == [
            EventType.RUN_STARTED,
            EventType.TOOL_CALL_START,
            EventType.TOOL_CALL_ARGS,
            EventType.TOOL_CALL_END,
            EventType.TOOL_CALL_RESULT,
            EventType.RUN_FINISHED,
        ]
        # tool_call_id 链路保持一致
        tc_events = [
            e
            for e in events
            if e["type"]
            in (
                EventType.TOOL_CALL_START,
                EventType.TOOL_CALL_ARGS,
                EventType.TOOL_CALL_END,
                EventType.TOOL_CALL_RESULT,
            )
        ]
        assert all(e["toolCallId"] == "call-1" for e in tc_events)
        args_event = next(e for e in events if e["type"] == EventType.TOOL_CALL_ARGS)
        assert json.loads(args_event["delta"]) == {"x": 1}
        result_event = next(e for e in events if e["type"] == EventType.TOOL_CALL_RESULT)
        assert result_event["content"] == "ok"

    def test_replay_event_stream_filters_approval_pending_tool_call(self):
        """D-05 方向 a：审批 pending 无 ToolMessage 的 tool_call 不重放；已执行（有 ToolMessage）保留。"""
        entry = _real_agui_entry(emit_approval_finished=False)
        approval_tool = MagicMock()
        approval_tool.metadata = {"approval": {"enabled": True}}
        entry._tool_mapping = {"approval_tool": approval_tool}
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")
        replayable = [
            AIMessage(
                content="",
                id="ai-1",
                tool_calls=[
                    {"id": "pending-call", "name": "approval_tool", "args": {"q": 1}, "type": "tool_call"},
                    {"id": "executed-call", "name": "approval_tool", "args": {"q": 2}, "type": "tool_call"},
                ],
            ),
            ToolMessage(content="answered", id="tool-1", tool_call_id="executed-call"),
        ]

        events = [_parse_sse(e) for e in entry.build_terminal_replay_stream(agent_input, replayable)]
        # 只有已执行的 executed-call 重放 START/ARGS/END；pending-call 被过滤，无 TOOL_CALL_* 事件
        tool_call_ids = [
            e["toolCallId"]
            for e in events
            if e["type"] in (EventType.TOOL_CALL_START, EventType.TOOL_CALL_ARGS, EventType.TOOL_CALL_END)
        ]
        assert tool_call_ids == ["executed-call", "executed-call", "executed-call"]
        assert "pending-call" not in tool_call_ids

    def test_replay_event_stream_non_approval_tool_call_still_replayed(self):
        """Do-Not-Break：非审批 tool_call 照常重放（审批 pending 过滤不影响 immediate）。"""
        entry = _real_agui_entry(emit_approval_finished=False)
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")
        replayable = [
            AIMessage(
                content="",
                id="ai-1",
                tool_calls=[{"id": "plain-call", "name": "my_tool", "args": {}, "type": "tool_call"}],
            )
        ]

        events = [_parse_sse(e) for e in entry.build_terminal_replay_stream(agent_input, replayable)]
        tool_call_ids = [
            e["toolCallId"]
            for e in events
            if e["type"] in (EventType.TOOL_CALL_START, EventType.TOOL_CALL_ARGS, EventType.TOOL_CALL_END)
        ]
        assert tool_call_ids == ["plain-call", "plain-call", "plain-call"]

    def test_replay_event_stream_skips_human_and_system_messages(self):
        """checkpoint 片段中的 Human/System 消息不应下发（前端历史已持有）"""
        entry = _real_agui_entry(emit_approval_finished=False)
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")
        replayable = [
            HumanMessage(content="hi", id="u-1"),
            SystemMessage(content="sys", id="s-1"),
            AIMessage(content="reply", id="ai-1"),
        ]

        events = [_parse_sse(e) for e in entry.build_terminal_replay_stream(agent_input, replayable)]
        # 只补发 AIMessage 的 TEXT_MESSAGE_* 三段
        types_seq = [e["type"] for e in events]
        assert types_seq == [
            EventType.RUN_STARTED,
            EventType.TEXT_MESSAGE_START,
            EventType.TEXT_MESSAGE_CONTENT,
            EventType.TEXT_MESSAGE_END,
            EventType.RUN_FINISHED,
        ]

    def test_replay_event_stream_swallows_streaming_error(self):
        """checkpoint 转流式事件失败时不应中断 RUN_FINISHED 收尾，前端仍能正常关闭 run"""
        entry = _real_agui_entry(emit_approval_finished=False)
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")
        replayable = [AIMessage(content="x", id="ai-1")]

        with patch(
            f"{_AGUI_MODULE}.langchain_messages_to_streaming_events",
            side_effect=RuntimeError("boom"),
        ):
            events = [_parse_sse(e) for e in entry.build_terminal_replay_stream(agent_input, replayable)]

        # 即便补发失败，仍要保证 RUN_STARTED → RUN_FINISHED 的最小骨架
        types_seq = [e["type"] for e in events]
        assert types_seq == [
            EventType.RUN_STARTED,
            EventType.RUN_FINISHED,
        ]

    def test_replay_event_stream_no_replayable_messages_keeps_minimal_sequence(self):
        """replayable_messages 为 None / 空列表 → 退化为最小 RUN_STARTED + RUN_FINISHED 序列"""
        entry = _real_agui_entry(emit_approval_finished=False)
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")

        # None
        events_none = [_parse_sse(e) for e in entry.build_terminal_replay_stream(agent_input, None)]
        # 空 list
        events_empty = [_parse_sse(e) for e in entry.build_terminal_replay_stream(agent_input, [])]

        for events in (events_none, events_empty):
            assert [e["type"] for e in events] == [
                EventType.RUN_STARTED,
                EventType.RUN_FINISHED,
            ]

    def test_build_replay_returns_stream_when_terminal(self):
        """终态 + 有可重放消息 → 返回可迭代的重放事件流"""
        agent = _seed_agent()
        agui_entry = _real_agui_entry()
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")
        state = _fake_graph_state(messages=[HumanMessage(content="hi", id="1"), AIMessage(content="ok", id="2")])

        agent_e = MagicMock()
        agent_e.get_state = MagicMock(return_value=state)
        replay = agent._build_terminal_resume_replay(
            agui_entry, agent_input, agent_e, {"configurable": {"thread_id": "session"}}
        )

        assert replay is not None
        events = [_parse_sse(e) for e in replay]
        types_seq = [e["type"] for e in events]
        # 续流重放序列为 RUN_STARTED → RUN_FINISHED，不下发 MESSAGES_SNAPSHOT
        assert EventType.MESSAGES_SNAPSHOT not in types_seq
        assert EventType.RUN_STARTED in types_seq
        assert EventType.RUN_FINISHED in types_seq
        # get_state 应被调用，且重放查询定位到 agent_input.thread_id
        agent_e.get_state.assert_called_once()

    def test_build_replay_uses_agent_input_thread_id_in_cfg(self):
        """get_state 的 cfg 应把 thread_id 显式指向 agent_input.thread_id"""
        agent = _seed_agent()
        agui_entry = _real_agui_entry()
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")
        agent_e = MagicMock()
        agent_e.get_state = MagicMock(return_value=_fake_graph_state(messages=[HumanMessage(content="hi", id="1")]))

        agent._build_terminal_resume_replay(
            agui_entry, agent_input, agent_e, {"configurable": {"thread_id": "session"}}
        )

        replay_cfg = agent_e.get_state.call_args.args[0]
        assert replay_cfg["configurable"]["thread_id"] == "t1"

    def test_build_replay_returns_none_when_not_terminal(self):
        """graph 仍有 next 节点（未终态）→ 返回 None，由调用方回退正常 astream"""
        agent = _seed_agent()
        state = _fake_graph_state(next_nodes=("agent",), messages=[HumanMessage(content="hi", id="1")])
        agent_e = MagicMock()
        agent_e.get_state = MagicMock(return_value=state)
        replay = agent._build_terminal_resume_replay(
            _real_agui_entry(), SimpleNamespace(thread_id="t1", run_id="r1"), agent_e, {}
        )
        assert replay is None

    def test_build_replay_returns_none_when_pending_interrupt(self):
        """终态但首个 task 仍有 pending interrupt → 返回 None"""
        agent = _seed_agent()
        state = _fake_graph_state(
            interrupts=[{"value": "need approval"}], messages=[HumanMessage(content="hi", id="1")]
        )
        agent_e = MagicMock()
        agent_e.get_state = MagicMock(return_value=state)
        replay = agent._build_terminal_resume_replay(
            _real_agui_entry(), SimpleNamespace(thread_id="t1", run_id="r1"), agent_e, {}
        )
        assert replay is None

    def test_build_replay_returns_none_when_no_replayable_messages(self):
        """终态但仅有 SystemMessage（无可交付内容）→ 返回 None"""
        agent = _seed_agent()
        state = _fake_graph_state(messages=[SystemMessage(content="sys", id="0")])
        agent_e = MagicMock()
        agent_e.get_state = MagicMock(return_value=state)
        replay = agent._build_terminal_resume_replay(
            _real_agui_entry(), SimpleNamespace(thread_id="t1", run_id="r1"), agent_e, {}
        )
        assert replay is None

    def test_build_replay_returns_none_on_get_state_error(self):
        """get_state 查询异常 → 吞掉异常并返回 None（回退 astream，不阻断续流）"""
        agent = _seed_agent()
        agent_e = MagicMock()
        agent_e.get_state = MagicMock(side_effect=Exception("checkpoint unavailable"))
        replay = agent._build_terminal_resume_replay(
            _real_agui_entry(), SimpleNamespace(thread_id="t1", run_id="r1"), agent_e, {}
        )
        assert replay is None

    # ---------------- _build_resume_aware_producer ----------------

    def test_producer_non_resume_uses_astream(self):
        """非 resume → 直接走正常 astream，不触发 checkpoint 查询（普通新流零行为变化）"""
        agent = _seed_agent()
        agui_entry = _mock_agui_entry()
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")

        with (
            patch.object(agent, "_build_terminal_resume_replay") as mock_replay,
            patch(f"{_CHAT_MODULE}.async_to_sync_generator", return_value=iter(["X"])) as mock_astream,
        ):
            producer = agent._build_resume_aware_producer(
                agui_entry,
                agent_input,
                agent_e=None,
                cfg=None,
                resume=False,
                total_timeout=600,
            )
            out = list(producer)

        assert out == ["X"]
        mock_replay.assert_not_called()
        agui_entry.run.assert_called_once_with(agent_input)
        assert mock_astream.call_args.kwargs["total_timeout"] == 600

    def test_producer_resume_missing_context_uses_astream(self):
        """resume=True 但缺少 agent_e/cfg → 不查 checkpoint，直接 astream"""
        agent = _seed_agent()
        agui_entry = _mock_agui_entry()
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")

        with (
            patch.object(agent, "_build_terminal_resume_replay") as mock_replay,
            patch(f"{_CHAT_MODULE}.async_to_sync_generator", return_value=iter(["X"])),
        ):
            producer = agent._build_resume_aware_producer(agui_entry, agent_input, agent_e=None, cfg=None, resume=True)
            out = list(producer)

        assert out == ["X"]
        mock_replay.assert_not_called()

    def test_producer_terminal_resume_uses_replay(self):
        """resume=True 且终态 → 走 checkpoint 重放，不再跑 astream"""
        agent = _seed_agent()
        agui_entry = _mock_agui_entry()
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")

        with (
            patch.object(agent, "_build_terminal_resume_replay", return_value=iter(["R1", "R2"])) as mock_replay,
            patch(f"{_CHAT_MODULE}.async_to_sync_generator") as mock_astream,
        ):
            producer = agent._build_resume_aware_producer(
                agui_entry,
                agent_input,
                agent_e=MagicMock(),
                cfg={"configurable": {}},
                resume=True,
            )
            out = list(producer)

        assert out == ["R1", "R2"]
        mock_replay.assert_called_once()
        mock_astream.assert_not_called()

    def test_producer_resume_non_terminal_falls_back_to_astream(self):
        """resume=True 但非终态（replay 返回 None）→ 回退正常 astream"""
        agent = _seed_agent()
        agui_entry = _mock_agui_entry()
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")

        with (
            patch.object(agent, "_build_terminal_resume_replay", return_value=None) as mock_replay,
            patch(f"{_CHAT_MODULE}.async_to_sync_generator", return_value=iter(["X"])),
        ):
            producer = agent._build_resume_aware_producer(
                agui_entry,
                agent_input,
                agent_e=MagicMock(),
                cfg={"configurable": {}},
                resume=True,
            )
            out = list(producer)

        assert out == ["X"]
        mock_replay.assert_called_once()
        agui_entry.run.assert_called_once_with(agent_input)

    def test_producer_is_lazy(self):
        """producer 必须惰性：未被拉取前不应触发 checkpoint 查询或 astream"""
        agent = _seed_agent()
        agui_entry = _mock_agui_entry()
        agent_input = SimpleNamespace(thread_id="t1", run_id="r1")

        with (
            patch.object(agent, "_build_terminal_resume_replay") as mock_replay,
            patch(f"{_CHAT_MODULE}.async_to_sync_generator") as mock_astream,
        ):
            agent._build_resume_aware_producer(
                agui_entry,
                agent_input,
                agent_e=MagicMock(),
                cfg={"configurable": {}},
                resume=True,
            )
            # 仅构造、未迭代

        mock_replay.assert_not_called()
        mock_astream.assert_not_called()
        agui_entry.run.assert_not_called()


class TestDispatchSessionPersistenceEvents:
    """测试 execute() 前置的 ask_user_question 三态分发与 chat_history patch。"""

    DEFAULT_INTERRUPT_ID = "int-q"

    def _make_agent(self, interrupt_tool_call_id="call_auq_001", interrupt_id=None):
        writer = _RecordingEventWriter()
        interrupt_id = interrupt_id or self.DEFAULT_INTERRUPT_ID
        chat_history = [
            ChatPrompt(id="1", role="system", content="sys"),
            ChatPrompt(role="assistant", content="提问", builtin_property={"tool_calls": [{"id": "c1"}]}),
        ]
        if interrupt_tool_call_id:
            chat_history.append(
                ChatPrompt(
                    id="content-1",
                    role=PromptRole.INTERRUPT.value,
                    content={
                        "outcome": {
                            "type": "interrupt",
                            "interrupts": [
                                {
                                    "id": interrupt_id,
                                    "reason": ASK_USER_QUESTION_REASON,
                                    "toolCallId": interrupt_tool_call_id,
                                    "metadata": {"type": "ask_user_question", "status": "pending", "questions": []},
                                }
                            ],
                        }
                    },
                    builtin_property={
                        "tool_call_id": interrupt_tool_call_id,
                        "reason": ASK_USER_QUESTION_REASON,
                        "questions": [{"question": "Q", "multiSelect": False}],
                    },
                )
            )
        agent = ChatCompletionAgent(
            chat_model=MockChatModel(responses=["ok"]),
            checkpointer=MemorySaver(),
            event_handler=writer,
            chat_history=chat_history,
        )
        self._attach_processor(agent)
        return agent, writer

    def _attach_processor(self, agent: ChatCompletionAgent) -> None:
        """D-03/U-01（48）：注入 handlers dict——ask_user handler 绑定 agent 的 bound method
        （D-14），使 resolve_resumes 经 on_resume 派发 skip/answer 事件（装配层不再
        消费返回值，事件派发内聚到 handler）。
        """
        agent.interrupt_processor = InterruptProcessor(
            handlers={
                str(InterruptReason.USER_QUESTION.value): AskUserQuestionHandler(
                    dispatch_skip=agent._dispatch_ask_user_skip,
                    dispatch_answer=agent._dispatch_ask_user_answer,
                )
            }
        )

    def _make_agent_without_tail_interrupt(self):
        """构造末尾非 INTERRUPT 的 agent（末尾是 user 记录，模拟已回答场景）。"""
        writer = _RecordingEventWriter()
        chat_history = [
            ChatPrompt(id="1", role="system", content="sys"),
            ChatPrompt(role="assistant", content="提问", builtin_property={"tool_calls": [{"id": "c1"}]}),
            ChatPrompt(
                id="content-1",
                role=PromptRole.INTERRUPT.value,
                content={
                    "outcome": {
                        "type": "interrupt",
                        "interrupts": [
                            {
                                "id": self.DEFAULT_INTERRUPT_ID,
                                "reason": ASK_USER_QUESTION_REASON,
                                "toolCallId": "call_auq_001",
                                "metadata": {"type": "ask_user_question", "status": "pending", "questions": []},
                            }
                        ],
                    }
                },
                builtin_property={
                    "tool_call_id": "call_auq_001",
                    "reason": ASK_USER_QUESTION_REASON,
                    "questions": [{"question": "Q", "multiSelect": False}],
                },
            ),
            # 末尾是 user 记录（interrupt 已被回答过一次）
            ChatPrompt(role=PromptRole.USER.value, content="之前的回答"),
        ]
        agent = ChatCompletionAgent(
            chat_model=MockChatModel(responses=["ok"]),
            checkpointer=MemorySaver(),
            event_handler=writer,
            chat_history=chat_history,
        )
        self._attach_processor(agent)
        return agent, writer

    def _ask_user_resume(self, interrupt_id=None, answers=None):
        """构造 ask_user_question resume（payload.answers 存在即被识别为 ask_user）。"""
        payload_answers = answers if answers is not None else []
        return {
            "interruptId": interrupt_id or self.DEFAULT_INTERRUPT_ID,
            "status": "resolved",
            "payload": {"answers": payload_answers},
        }

    def test_skip_path_patches_tool_and_user_and_preserves_resume(self):
        agent, writer = self._make_agent()
        kwargs = ExecuteKwargs(resume=self._ask_user_resume(), input="hi", turn_id="t1")
        agent._prepare_pre_run_history(kwargs)
        # 单账本语义：skip 仅补 tool 记录，interrupt 就地改写（原位不动），
        # 末尾两条依次为 tool → 本轮 user。
        roles = [p.role for p in agent.chat_history]
        assert roles[-2:] == [PromptRole.TOOL.value, PromptRole.USER.value]
        assert agent.chat_history[-2].builtin_property.get("tool_call_id") == "call_auq_001"
        assert agent.chat_history[-1].content == "hi"
        # D-15（48）：skip 统一串行语义——不再清 resume 当新对话轮；跳过的卡片标记
        # cancelled（完成态），由 get_resume_input 判全完成 → Command(resume=skip 值) 拉图。
        assert kwargs.resume is not None, "D-15：skip 不再清 execute_kwargs.resume（串行推进依赖）"
        interrupt_after = next(p for p in agent.chat_history if p.role == PromptRole.INTERRUPT.value)
        outcome = interrupt_after.content.get("outcome") or {}
        assert outcome.get("type") == "success"
        assert (outcome.get("interrupts") or [{}])[0].get("metadata", {}).get("status") == "cancelled"
        assert isinstance(writer.events[0], ExtendToolCallResultEvent)
        assert writer.events[0].content == ASK_USER_QUESTION_SKIPPED_CONTENT
        assert writer.events[0].tool_call_name == "ask_user_question"
        custom_names = [e.name for e in writer.events if isinstance(e, CustomEvent)]
        assert custom_names == [
            SessionPersistenceEventNames.AskUserQuestionFinalized.value,
            SessionPersistenceEventNames.UserInputSaved.value,
        ]

    def test_answer_path_resolves_interrupt_and_resolved_event(self):
        agent, writer = self._make_agent()
        before = len(agent.chat_history)
        answers = [{"question": "Q", "answer": [{"label": "A"}]}]
        kwargs = ExecuteKwargs(resume=self._ask_user_resume(answers=answers), input="", turn_id="t1")
        agent._prepare_pre_run_history(kwargs)
        # 单账本语义：答题路径零 append，末尾 interrupt 记录就地改写为终态（原 id 不变）。
        assert len(agent.chat_history) == before
        assert agent.chat_history[-1].role == PromptRole.INTERRUPT.value
        interrupt_after = next(p for p in agent.chat_history if p.role == PromptRole.INTERRUPT.value)
        outcome = interrupt_after.content.get("outcome") or {}
        assert outcome.get("type") == "success"
        assert (outcome.get("interrupts") or [{}])[0].get("metadata", {}).get("status") == "resolved"
        assert interrupt_after.content.get("result", {}).get("payload", {}).get("answers") == answers
        assert len(writer.events) == 1
        event = writer.events[0]
        assert event.name == SessionPersistenceEventNames.AskUserQuestionFinalized.value
        assert event.value["answers"] == answers
        assert event.value["status"] == "resolved"
        assert event.value["content_id"] == "content-1"
        assert event.value["builtin_property"]["tool_call_id"] == "call_auq_001"

    def test_normal_input_patches_user_only(self):
        agent, writer = self._make_agent()
        before = len(agent.chat_history)
        kwargs = ExecuteKwargs(input="hi")
        agent._prepare_pre_run_history(kwargs)
        assert len(agent.chat_history) == before + 1
        assert agent.chat_history[-1].role == PromptRole.USER.value
        assert agent.chat_history[-1].content == "hi"
        names = [e.name for e in writer.events]
        assert names == [SessionPersistenceEventNames.UserInputSaved.value]

    def test_no_resume_no_input_no_event(self):
        agent, writer = self._make_agent()
        before = len(agent.chat_history)
        agent._prepare_pre_run_history(ExecuteKwargs())
        assert len(agent.chat_history) == before
        assert writer.events == []

    def test_approval_resume_with_input_blocked_by_guard(self):
        """审批中断 resume（payload 不含 answers）：守卫拦截，不落 ask_user 记录。"""
        agent, writer = self._make_agent()
        before = len(agent.chat_history)
        # approval resume payload 是 {approved: bool}，不含 answers → 不被识别为 ask_user
        approval_resume = {"interruptId": "x", "status": "resolved", "payload": {"approved": True}}
        kwargs = ExecuteKwargs(resume=approval_resume, input="hi", turn_id="t1")
        agent._prepare_pre_run_history(kwargs)
        # 审批 resume 被守卫拦截，但 input 仍走独立的 user 事件分发步骤
        assert len(agent.chat_history) == before + 1
        assert agent.chat_history[-1].content == "hi"
        assert kwargs.resume is not None
        names = [e.name for e in writer.events]
        assert names == [SessionPersistenceEventNames.UserInputSaved.value]

    def test_approval_resume_without_input_blocked_by_guard(self):
        """审批中断 + 仅 resume（无 input）：守卫拦截，不派发任何事件。"""
        agent, writer = self._make_agent()
        before = len(agent.chat_history)
        approval_resume = {"interruptId": "x", "status": "resolved", "payload": {"approved": False}}
        agent._prepare_pre_run_history(ExecuteKwargs(resume=approval_resume, input=""))
        assert len(agent.chat_history) == before
        assert writer.events == []
        interrupt_after = next(p for p in agent.chat_history if p.role == PromptRole.INTERRUPT.value)
        assert (interrupt_after.content.get("outcome") or {}).get("type") != "success"

    def test_no_interrupt_resume_skips_unmatched(self):
        """末尾非 INTERRUPT（已回答场景）+ ask_user resume → D-04 未命中尾中断记录，跳过。

        D-04（48）：resolve_resumes 经 interruptId → chat_history 末尾 interrupt_messages
        路由（不信任前端 reason）。resume item 的 interruptId 未命中末尾 interrupt 记录
        → 跳过（不调用 on_resume），不抛异常（旧「期望末尾为 INTERRUPT」校验随
        validate_resume_consistency 迁入 packages on_resume，仅在被路由时触发）。
        """
        agent, writer = self._make_agent_without_tail_interrupt()
        before = len(agent.chat_history)
        kwargs = ExecuteKwargs(resume=self._ask_user_resume(), input="", turn_id="t1")
        agent._prepare_pre_run_history(kwargs)
        # D-04：未命中末尾 interrupt_messages → 跳过（无 chat_history 改写 / 事件派发）
        assert len(agent.chat_history) == before
        assert writer.events == []

    def test_empty_chat_history_resume_skips_unmatched(self):
        """chat_history 为空 + ask_user resume → D-04 无中断记录可路由，跳过（不抛异常）。"""
        writer = _RecordingEventWriter()
        agent = ChatCompletionAgent(
            chat_model=MockChatModel(responses=["ok"]),
            checkpointer=MemorySaver(),
            event_handler=writer,
            chat_history=[],
        )
        self._attach_processor(agent)
        before = len(agent.chat_history)
        kwargs = ExecuteKwargs(resume=self._ask_user_resume(), input="", turn_id="t1")
        agent._prepare_pre_run_history(kwargs)
        assert len(agent.chat_history) == before
        assert writer.events == []

    def test_validate_resume_consistency_raises_on_missing_tool_call_id(self):
        """tool 链接完全缺失（记录 builtin 与匹配元素均无 tool_call_id，真脏数据）→ 抛异常。"""
        from aidev_agent.exceptions import AgentException

        agent, writer = self._make_agent()
        interrupt_prompt = next(p for p in agent.chat_history if p.role == PromptRole.INTERRUPT.value)
        interrupt_prompt.builtin_property = {"reason": ASK_USER_QUESTION_REASON, "questions": []}
        # 元素侧 toolCallId 一并抹除（仅记录级缺失时由元素兜底，两处均缺才算脏数据）
        interrupt_prompt.content["outcome"]["interrupts"][0].pop("toolCallId", None)
        kwargs = ExecuteKwargs(resume=self._ask_user_resume(), input="hi", turn_id="t1")
        with pytest.raises(AgentException, match="缺少 tool_call_id"):
            agent._prepare_pre_run_history(kwargs)

    def test_skip_path_when_answers_empty_and_no_input(self):
        """resume + 空 answers + 无 input → 跳过路径，仅取消 interrupt，不派发 user 事件。"""
        agent, writer = self._make_agent()
        before = len(agent.chat_history)
        kwargs = ExecuteKwargs(resume=self._ask_user_resume(answers=[]), input="", turn_id="t1")
        agent._prepare_pre_run_history(kwargs)
        # D-15（48）：skip 统一串行语义——不再清 resume 当新对话轮，跳过卡片标记
        # cancelled（完成态），由 get_resume_input 判全完成 → Command(resume=skip 值) 拉图
        assert kwargs.resume is not None
        # 不补 user 记录（无 input），仅补 tool 记录；interrupt 就地改写为 CANCELLED 终态（零 append）
        assert len(agent.chat_history) == before + 1
        assert agent.chat_history[-1].role == PromptRole.TOOL.value
        interrupt_after = next(p for p in agent.chat_history if p.role == PromptRole.INTERRUPT.value)
        outcome = interrupt_after.content.get("outcome") or {}
        assert (outcome.get("interrupts") or [{}])[0].get("metadata", {}).get("status") == "cancelled"
        # 不派发 UserInputSaved 事件（仅派发 tool + finalize）
        custom_names = [e.name for e in writer.events if isinstance(e, CustomEvent)]
        assert SessionPersistenceEventNames.UserInputSaved.value not in custom_names
        assert SessionPersistenceEventNames.AskUserQuestionFinalized.value in custom_names

    def test_validate_resume_consistency_unmatched_id_skips(self):
        """resume.interruptId 不在末尾中断记录 → D-04 未命中路由，跳过（不抛异常）。

        D-04（48）：不信任前端 interruptId——未命中 chat_history 末尾 interrupt_messages
        的 resume item 直接跳过（而非旧「id 不一致抛异常」；后者迁入 packages
        validate_resume_consistency，仅在被路由到 on_resume 时触发）。
        """
        agent, writer = self._make_agent()
        before = len(agent.chat_history)
        kwargs = ExecuteKwargs(resume=self._ask_user_resume(interrupt_id="wrong-id"), input="", turn_id="t1")
        agent._prepare_pre_run_history(kwargs)
        assert len(agent.chat_history) == before
        assert writer.events == []

    def test_validate_resume_consistency_raises_on_status_not_pending(self):
        """interrupt status 非 pending → 抛异常。"""
        from aidev_agent.exceptions import AgentException

        agent, writer = self._make_agent()
        interrupt_prompt = next(p for p in agent.chat_history if p.role == PromptRole.INTERRUPT.value)
        # 改写 interrupt content 的 status 为 resolved
        interrupt_prompt.content["outcome"]["interrupts"][0]["metadata"]["status"] = "resolved"
        kwargs = ExecuteKwargs(resume=self._ask_user_resume(), input="hi", turn_id="t1")
        with pytest.raises(AgentException, match="status=pending"):
            agent._prepare_pre_run_history(kwargs)

    def _make_agent_multi_interrupt(self):
        """构造多中断 interrupt 记录（approval + ask_user 双 pending，DB 全量落库形态）。"""
        agent, writer = self._make_agent()
        interrupt_prompt = next(p for p in agent.chat_history if p.role == PromptRole.INTERRUPT.value)
        interrupt_prompt.content["outcome"]["interrupts"].append(
            {
                "id": "int-approval",
                "reason": "tool_approval",
                "toolCallId": "call_approval_001",
                "metadata": {"type": "tool_approval", "status": "pending"},
            }
        )
        return agent, writer

    def test_validate_resume_consistency_multi_interrupt_passes_on_id_match(self):
        """多中断全量落库（HI-02）+ resume 按 interruptId 命中 ask_user 元素 → 校验通过。

        UAT 回归：DB outcome.interrupts 含 2 个 pending（approval 在前），resume
        回答 ask_user 元素时按 id 定位成功，不再因「期望仅一个元素」误拒。
        """
        agent, writer = self._make_agent_multi_interrupt()
        before = len(agent.chat_history)
        kwargs = ExecuteKwargs(resume=self._ask_user_resume(), input="hi", turn_id="t1")
        # 不抛 AgentException 即校验通过（input 非空 → skip 路径正常执行，追加 tool + user 两条记录）
        agent._prepare_pre_run_history(kwargs)
        # D-15（48）：skip 统一串行语义——不再清 resume 当新对话轮，跳过卡片标记
        # cancelled（完成态），由 get_resume_input 判全完成 → Command(resume=skip 值) 拉图
        assert kwargs.resume is not None
        assert len(agent.chat_history) == before + 2

    def test_validate_resume_consistency_multi_interrupt_unmatched_id_skips(self):
        """多中断全量落库 + resume interruptId 不在任何元素 → D-04 未命中路由，跳过（不抛异常）。"""
        agent, writer = self._make_agent_multi_interrupt()
        before = len(agent.chat_history)
        kwargs = ExecuteKwargs(resume=self._ask_user_resume(interrupt_id="not-exist"), input="", turn_id="t1")
        agent._prepare_pre_run_history(kwargs)
        assert len(agent.chat_history) == before
        assert writer.events == []

    def test_validate_resume_consistency_tool_call_id_from_matched_element(self):
        """UAT 回归：记录级 builtin 缺 tool_call_id 时回退匹配元素 toolCallId。

        旧写入链路（reason 误归一为 tool_call → DEFAULT_HANDLER 落库）产生的记录
        builtin_property 无 tool_call_id，但 outcome.interrupts 元素本身携带
        toolCallId——tool 链接关系仍成立，不应误判脏数据。
        """
        agent, writer = self._make_agent_multi_interrupt()
        interrupt_prompt = next(p for p in agent.chat_history if p.role == PromptRole.INTERRUPT.value)
        # 模拟旧链路脏记录：抹掉记录级 tool_call_id（元素 toolCallId 保留）
        interrupt_prompt.builtin_property.pop("tool_call_id", None)
        kwargs = ExecuteKwargs(resume=self._ask_user_resume(), input="hi", turn_id="t1")
        # 不抛 AgentException：tool_call_id 由匹配元素兜底，校验通过
        agent._prepare_pre_run_history(kwargs)
        # D-15（48）：skip 统一串行语义——不再清 resume 当新对话轮，跳过卡片标记
        # cancelled（完成态），由 get_resume_input 判全完成 → Command(resume=skip 值) 拉图
        assert kwargs.resume is not None

    def test_validate_resume_consistency_target_form_without_metadata(self):
        """UAT 回归：target 形态历史落库（元素无 metadata）以 outcome.type 兜底。

        策略直抛 target 5 键无 metadata，历史落库元素缺 metadata.status——
        outcome.type=interrupt 视同 pending（未回答，放行）；success 视为已
        回答终态（拒绝二次回答）。
        """
        from aidev_agent.exceptions import AgentException

        agent, writer = self._make_agent()
        interrupt_prompt = next(p for p in agent.chat_history if p.role == PromptRole.INTERRUPT.value)
        # 抹掉元素 metadata（模拟 target 形态历史落库），outcome.type 保持 interrupt
        interrupt_prompt.content["outcome"]["interrupts"][0].pop("metadata", None)
        kwargs = ExecuteKwargs(resume=self._ask_user_resume(), input="hi", turn_id="t1")
        # 未回答（outcome.type=interrupt）→ 视同 pending，校验通过
        agent._prepare_pre_run_history(kwargs)
        # D-15（48）：skip 统一串行语义——不再清 resume 当新对话轮，跳过卡片标记
        # cancelled（完成态），由 get_resume_input 判全完成 → Command(resume=skip 值) 拉图
        assert kwargs.resume is not None

        # 已回答（outcome.type=success）→ 终态，拒绝二次回答
        agent2, writer2 = self._make_agent()
        interrupt_prompt2 = next(p for p in agent2.chat_history if p.role == PromptRole.INTERRUPT.value)
        interrupt_prompt2.content["outcome"]["interrupts"][0].pop("metadata", None)
        interrupt_prompt2.content["outcome"]["type"] = "success"
        kwargs2 = ExecuteKwargs(resume=self._ask_user_resume(), input="hi", turn_id="t1")
        with pytest.raises(AgentException, match="status=pending"):
            agent2._prepare_pre_run_history(kwargs2)

    def test_non_ask_user_resume_returns_early(self):
        """resume payload 不含 answers（模拟 approval）→ 不走 ask_user 回写逻辑。"""
        agent, writer = self._make_agent()
        before = len(agent.chat_history)
        approval_resume = {
            "interruptId": self.DEFAULT_INTERRUPT_ID,
            "status": "resolved",
            "payload": {"approved": True},
        }
        agent._prepare_pre_run_history(ExecuteKwargs(resume=approval_resume, input=""))
        assert len(agent.chat_history) == before
        assert writer.events == []
        # resume 未被清空（未走 ask_user 路径）
        interrupt_after = next(p for p in agent.chat_history if p.role == PromptRole.INTERRUPT.value)
        assert (interrupt_after.content.get("outcome") or {}).get("type") != "success"

    def test_resume_resolve_formal_output_and_d11_contract(self):
        """D-11 契约 + U-08/D-16 语义：答题路径保留 resume，_resume_resolve 实例暂存消亡。

        - D-11：前端 resume 请求携带全量 DB messages 契约维持——execute_kwargs.resume
          在答题路径被保留（非 skip），terminal_interrupt_ids 推导与串行推进依赖此契约，
          不因 stream_input 收编而破坏。
        - U-08/D-16：_prepare_pre_run_history 不再暂存 self._resume_resolve（实例暂存
          机制整体消亡），resolve_resumes 无返回值；回放字段改由 get_resume_input 产出。
        """
        agent, writer = self._make_agent()
        answers = [{"question": "Q", "answer": [{"label": "A"}]}]
        kwargs = ExecuteKwargs(resume=self._ask_user_resume(answers=answers), input="", turn_id="t1")
        agent._prepare_pre_run_history(kwargs)
        # U-08：_resume_resolve 不再暂存（resolve_resumes 无返回值，回放字段由 get_resume_input 产出）
        assert not hasattr(agent, "_resume_resolve") or getattr(agent, "_resume_resolve", None) is None, (
            "_resume_resolve 实例暂存机制应消亡（U-08）"
        )
        # D-11：答题路径（非 skip）保留 execute_kwargs.resume——前端全量 messages 契约维持，
        # terminal_interrupt_ids 推导 / 串行推进防死循环依赖此契约不变
        assert kwargs.resume is not None, "答题路径应保留 execute_kwargs.resume（D-11 契约）"


class TestBuildKnowledgeQueryOptions:
    """build_knowledge_query_options 的 env / resources 覆盖逻辑。"""

    @pytest.mark.parametrize(
        "env_val, resources, expected_ekn",
        [
            (None, [{"type": "knowledgebase", "id": 58}], True),  # env 未设 + 含 kb → resources 覆盖为 True
            (None, [{"type": "mcp", "code": "x"}], False),  # env 未设 + 不含 kb → 保持默认 False
            (None, [], False),  # env 未设 + 无 resources → 默认 False
            ("false", [{"type": "knowledgebase", "id": 58}], False),  # env 已设 false → 取 env，忽略 resources
            ("true", [], True),  # env 已设 true → 取 env True
        ],
    )
    def test_enable_knowledge_node_env_and_resources_priority(self, monkeypatch, env_val, resources, expected_ekn):
        """enable_knowledge_node 运行时决策：env 已设取 env，否则按 resources 覆盖，否则保持默认。"""
        if env_val is None:
            monkeypatch.delenv("ENABLE_KNOWLEDGE_NODE", raising=False)
        else:
            monkeypatch.setenv("ENABLE_KNOWLEDGE_NODE", env_val)

        ctx = _make_dummy_chat_ctx()
        ctx.agent_config.knowledge_query_options_data = {}
        ctx.session_context_data = (
            [{"role": PromptRole.USER.value, "content": "hi", "extra": {"resources": resources}}]
            if resources
            else [{"role": PromptRole.USER.value, "content": "hi"}]
        )
        builder = ChatAgentBuilder(ctx)
        options = builder.build_knowledge_query_options()
        assert options.enable_knowledge_node is expected_ekn

    @pytest.mark.parametrize(
        "env_val, expected",
        [
            (None, True),  # env 未设 → 保持字段默认 True
            ("true", True),  # env=true → True
            ("false", False),  # env=false → False
            ("abc", False),  # 非法值 → False（严格 .lower()=="true" 匹配）
        ],
    )
    def test_enable_agentic_rag_tool_field_default_from_env(self, monkeypatch, env_val, expected):
        """enable_agentic_rag_tool 运行时决策：env 已设取 env，否则保持字段默认 True。"""
        if env_val is None:
            monkeypatch.delenv("ENABLE_AGENTIC_RAG_TOOL", raising=False)
        else:
            monkeypatch.setenv("ENABLE_AGENTIC_RAG_TOOL", env_val)

        ctx = _make_dummy_chat_ctx()
        ctx.agent_config.knowledge_query_options_data = {}
        ctx.session_context_data = [{"role": PromptRole.USER.value, "content": "hi"}]
        builder = ChatAgentBuilder(ctx)
        options = builder.build_knowledge_query_options()
        assert options.enable_agentic_rag_tool is expected


@pytest.mark.parametrize(
    ("snapshot_session", "bound", "explicit", "expected_id", "source", "reads"),
    [
        ("session", "bound", None, "bound", "platform", 0),
        ("session", "", None, None, None, 0),
        ("session", None, None, None, None, 0),
        ("other", "unrelated", None, "uploaded", "platform", 1),
        ("session", "bound", "explicit", "explicit", "execute_kwargs", 0),
    ],
)
def test_stream_restores_bound_pv(monkeypatch, snapshot_session, bound, explicit, expected_id, source, reads):
    agent = _seed_agent()
    agent.thread_id = "session"
    agent.resource_manager = MagicMock(username="alice")
    retrieve = agent.resource_manager.retrieve_chat_session
    retrieve.return_value = {"session_property": {"sandbox_pv_id": "uploaded"}}
    kwargs = ExecuteKwargs(stream=True, session_code="session", sandbox_pv_id=explicit)
    kwargs.remember_running_session({"session_code": snapshot_session, "session_property": {"sandbox_pv_id": bound}})
    agent._sync_session_caller_context(kwargs)
    retrieve.reset_mock()
    monkeypatch.setattr(ChatCompletionAgent, "_get_agent", lambda *a, **kw: (MagicMock(), {}))
    monkeypatch.setattr(ChatCompletionAgent, "_sync_checkpoint_messages", lambda *a: None)
    stream = MagicMock()
    monkeypatch.setattr(ChatCompletionAgent, "_stream", stream)
    agent._execute([HumanMessage(content="hi")], kwargs)
    volumes = stream.call_args.args[2].get("runtime_paas_sbx_pv", [])
    assert [(pv["volume_id"], pv["source"]) for pv in volumes] == ([(expected_id, source)] if expected_id else [])
    assert retrieve.call_count == reads


@pytest.mark.parametrize("source", ["platform", "execute_kwargs"])
def test_session_pv_mounts_from_known_binding(source):
    assert _session_pv_mounts("s1", None, source) == []
    assert _session_pv_mounts("s1", "vol", source) == [
        {
            "type": "paas-sbx-pv",
            "volume_id": "vol",
            "volume_name": "agent-pv-s1",
            "mount_path": "session",
            "source": source,
        }
    ]


class TestFetchExecutePv:
    """Tests for ChatCompletionAgent._fetch_execute_pv() (Phase 39)."""

    def test_returns_empty_when_no_execute_kwargs(self):
        """_fetch_execute_pv() returns [] when _execute_kwargs is not set."""
        agent = _seed_agent()
        agent.thread_id = "test-thread"
        result = agent._fetch_execute_pv()
        assert result == []

    def test_returns_empty_when_sandbox_pv_id_is_none(self):
        """_fetch_execute_pv() returns [] when sandbox_pv_id is None."""
        agent = _seed_agent()
        agent.thread_id = "test-thread"
        agent._execute_kwargs = ExecuteKwargs(sandbox_pv_id=None)
        result = agent._fetch_execute_pv()
        assert result == []

    def test_returns_pv_entry_when_sandbox_pv_id_is_set(self):
        """_fetch_execute_pv() returns PV entry with source='execute_kwargs' when sandbox_pv_id is set."""
        agent = _seed_agent()
        agent.thread_id = "test-thread"
        agent._execute_kwargs = ExecuteKwargs(sandbox_pv_id="vol-abc-123")
        result = agent._fetch_execute_pv()
        assert len(result) == 1
        pv = result[0]
        assert pv["type"] == "paas-sbx-pv"
        assert pv["volume_id"] == "vol-abc-123"
        assert pv["mount_path"] == "session"
        assert pv["source"] == "execute_kwargs"
        assert pv["volume_name"] == "agent-pv-test-thread"

    def test_returns_empty_on_exception(self):
        """_fetch_execute_pv() returns [] on exception (fail-safe)."""
        agent = _seed_agent()
        agent.thread_id = "test-thread"

        # Create a broken _execute_kwargs that raises on attribute access
        class _BrokenKwargs:
            @property
            def sandbox_pv_id(self):
                raise RuntimeError("simulated failure")

        agent._execute_kwargs = _BrokenKwargs()
        result = agent._fetch_execute_pv()
        assert result == []

    def test_short_circuit_priority(self):
        """_fetch_execute_pv() takes priority over _fetch_platform_pv via short-circuit or.

        When sandbox_pv_id is set, _fetch_execute_pv() returns non-empty list,
        so _fetch_platform_pv() should never be called.
        """
        agent = _seed_agent()
        agent.thread_id = "test-thread"
        agent._execute_kwargs = ExecuteKwargs(sandbox_pv_id="vol-priority")

        with patch.object(agent, "_fetch_platform_pv") as mock_platform_pv:
            mock_platform_pv.return_value = [{"source": "platform", "volume_id": "vol-from-platform"}]
            result = agent._fetch_execute_pv() or mock_platform_pv()
            # _fetch_platform_pv is called here explicitly to simulate the or pattern
            # But we verify the short-circuit: _fetch_execute_pv returns truthy,
            # so in actual _execute usage _fetch_platform_pv would not be called
            assert len(result) == 1
            assert result[0]["source"] == "execute_kwargs"

    def test_falls_back_to_platform_when_empty(self):
        """When sandbox_pv_id is None, _fetch_execute_pv() returns [] and falls through to platform."""
        agent = _seed_agent()
        agent.thread_id = "test-thread"
        agent._execute_kwargs = ExecuteKwargs(sandbox_pv_id=None)

        with patch.object(agent, "_fetch_platform_pv") as mock_platform_pv:
            mock_platform_pv.return_value = [{"source": "platform", "volume_id": "vol-platform"}]
            result = agent._fetch_execute_pv() or agent._fetch_platform_pv()
            assert len(result) == 1
            assert result[0]["source"] == "platform"
            assert result[0]["volume_id"] == "vol-platform"


class TestInjectRoleSystem:
    """inject_role_system 预设注入规则单测（P12-01）"""

    @staticmethod
    def _agent(content):
        return ChatCompletionAgent(agent_info={"prompt_setting": {"content": content}})

    @pytest.mark.parametrize(
        "preset, expected",
        [
            # hidden-system → SystemMessage 固定 id
            ([{"role": "hidden-system", "content": "预设A"}], [("system", "role-system-preset", "预设A")]),
            # system → SystemMessage 固定 id（user_define 会话）
            ([{"role": "system", "content": "预设B"}], [("system", "role-system-preset", "预设B")]),
            # 多 system 条目 \\n\\n.join 合并为单条 SystemMessage
            (
                [{"role": "system", "content": "A"}, {"role": "hidden-system", "content": "B"}],
                [("system", "role-system-preset", "A\n\nB")],
            ),
            # hidden-user few-shot → HumanMessage，id 带下标
            (
                [{"role": "hidden-user", "content": "示例1"}, {"role": "hidden-user", "content": "示例2"}],
                [("human", "role-user-preset-0", "示例1"), ("human", "role-user-preset-1", "示例2")],
            ),
            # pause/其他/空 content 忽略，数据空透传
            ([{"role": "pause", "content": "p"}], []),
            ([], []),  # 数据空整体透传
        ],
    )
    def test_inject_maps_preset_entries(self, preset, expected):
        agent = self._agent(preset)
        out = inject_role_system(
            [HumanMessage(id="h1", content="hi")], agent_info=agent.agent_info, model_name=agent.model_name
        )
        injected = [("system" if isinstance(m, SystemMessage) else "human", m.id, m.content) for m in out[:-1]]
        assert injected == expected
        assert out[-1].id == "h1"

    def test_inject_skips_malformed_entries(self):
        agent = self._agent(
            [
                "not-a-dict",
                {"content": "no-role"},
                {"role": "system", "content": 123},  # 非 str content
                {"role": "system", "content": ""},  # 空 content
                {"role": "system", "content": "ok"},
            ]
        )
        out = inject_role_system(
            [HumanMessage(id="h1", content="hi")], agent_info=agent.agent_info, model_name=agent.model_name
        )
        assert [m.id for m in out[:-1]] == ["role-system-preset"]
        assert out[-1].id == "h1"

    @pytest.mark.parametrize(
        "prompt_setting, expected_system",
        [
            # collection_content 优先于 prompt_content 与遗留 content
            (
                {
                    "collection_content": [{"role": "system", "content": "集合预设"}],
                    "prompt_content": [{"role": "system", "content": "自定义预设"}],
                    "content": [{"role": "system", "content": "遗留预设"}],
                },
                "集合预设",
            ),
            # collection_content 缺失 → prompt_content
            (
                {
                    "prompt_content": [{"role": "system", "content": "自定义预设"}],
                    "content": [{"role": "system", "content": "遗留预设"}],
                },
                "自定义预设",
            ),
            # 仅遗留 content
            ({"content": [{"role": "system", "content": "遗留预设"}]}, "遗留预设"),
            # 三者皆缺 → 整体透传
            ({}, None),
        ],
    )
    def test_inject_preset_source_fallback(self, prompt_setting, expected_system):
        """预设数据源回退链：collection_content → prompt_content → content → 空。"""
        agent = ChatCompletionAgent(agent_info={"prompt_setting": prompt_setting})
        out = inject_role_system(
            [HumanMessage(id="h1", content="hi")], agent_info=agent.agent_info, model_name=agent.model_name
        )
        if expected_system is None:
            assert [m.id for m in out] == ["h1"]
        else:
            assert out[0].id == "role-system-preset"
            assert out[0].content == expected_system
            assert out[-1].id == "h1"

    def test_inject_fixed_id_dedups_across_turns(self):
        agent = self._agent([{"role": "system", "content": "NEW"}])
        checkpoint = [HumanMessage(id="h1", content="hi"), SystemMessage(id="role-system-preset", content="OLD")]
        new_turn = inject_role_system(
            [HumanMessage(id="h2", content="q2")], agent_info=agent.agent_info, model_name=agent.model_name
        )
        merged = add_messages(checkpoint, new_turn)
        systems = [m for m in merged if isinstance(m, SystemMessage)]
        assert len(systems) == 1
        assert systems[0].content == "NEW"

    def test_inject_r1_downgrades_system_to_human(self):
        agent = ChatCompletionAgent(
            chat_model=MockChatModel(model_name="deepseek-r1-test"),
            agent_info={"prompt_setting": {"content": [{"role": "system", "content": "预设"}]}},
        )
        out = inject_role_system(
            [HumanMessage(id="h1", content="hi")], agent_info=agent.agent_info, model_name=agent.model_name
        )
        assert isinstance(out[0], HumanMessage)
        assert out[0].id == "role-system-preset"

    def test_inject_checkpoint_no_duplicate_on_resume(self):
        preset = [{"role": "system", "content": "预设"}]
        thread_id = "inject-resume-test"
        checkpointer = MemorySaver()
        llm = MockChatModel(responses=["r1", "r2"], stream_chunk_size=3)
        agent = ChatCompletionAgent(
            thread_id=thread_id,
            chat_model=llm,
            checkpointer=checkpointer,
            agent_info={"prompt_setting": {"content": preset}},
            chat_history=[ChatPrompt(role="user", content="第一轮")],
        )
        first = list(agent.execute(ExecuteKwargs(stream=True)))
        agent2 = ChatCompletionAgent(
            thread_id=thread_id,
            chat_model=llm,
            checkpointer=checkpointer,
            agent_info={"prompt_setting": {"content": preset}},
            chat_history=[ChatPrompt(role="user", content="第二轮")],
        )
        second = list(agent2.execute(ExecuteKwargs(stream=True)))
        assert len(first) > 0
        assert len(second) > 0

    def test_convert_contents_maps_hidden_role_to_system(self):
        """hidden-role 账本记录剥前缀后按 system 语义进 LLM 视图（P12-02）"""
        agent = ChatCompletionAgent(
            chat_model=MockChatModel(responses=["hi"]),
            checkpointer=MemorySaver(),
            agent_info={"prompt_setting": {"content": []}},  # 数据空，隔离注入干扰
            chat_history=[
                ChatPrompt(role="hidden-role", content="角色设定A"),
                ChatPrompt(role="user", content="提问"),
            ],
        )
        msgs = convert_chat_history_to_messages(
            agent.chat_history,
            model_context_options=agent.model_context_options,
            model_name=agent.model_name,
            agent_info=agent.agent_info,
            generating_keyword=agent.generating_keyword,
            files=agent.files,
            support_vision=agent.support_vision,
        )
        systems = [m for m in msgs if isinstance(m, SystemMessage) and m.content == "角色设定A"]
        assert len(systems) == 1
        assert msgs[-1].content == "提问"

    def test_handle_agent_switch_no_longer_rewrites_ledger(self):
        """handle_agent_switch 仅保留日志，不再改写账本 system（P12-03）"""
        ctx = _make_dummy_chat_ctx()
        ctx.agent_code = "switch-test"
        ctx.switch_agent = True
        ctx.agent_config.role_prompts = [{"role": "system", "content": "新角色"}]
        ctx.session_context_data = [
            {"role": "user", "content": "切换"},
            {"role": "system", "content": "旧角色"},
        ]
        builder = ChatAgentBuilder(ctx)
        builder.handle_agent_switch()
        assert ctx.session_context_data[-1]["content"] == "旧角色"  # 未被改写

    def test_switch_inject_follows_new_agent(self):
        """switch 后 inject_role_system 用新 agent 的 preset（P12-03）"""
        raw_new = _build_factory_raw()
        raw_new["prompt_setting"]["content"] = [{"role": "system", "content": "新agent预设"}]
        agent = TestAgentFactory2Chat._build_agent(raw=raw_new)
        out = inject_role_system(
            [HumanMessage(id="h1", content="hi")], agent_info=agent.agent_info, model_name=agent.model_name
        )
        assert out[0].id == "role-system-preset"
        assert out[0].content == "新agent预设"


@pytest.fixture(params=["tool", "model"])
def steering_chat(monkeypatch, request):
    started, release = threading.Event(), threading.Event()
    model_inputs = []
    original = MockChatModel._astream

    async def record(self, messages, *args, **kwargs):
        model_inputs.append(list(messages))
        if request.param == "model" and len(model_inputs) == 1:
            import asyncio

            started.set()
            assert await asyncio.to_thread(release.wait, 5)
        async for chunk in original(self, messages, *args, **kwargs):
            yield chunk

    @tool
    def blocked_work() -> str:
        """Wait for the test to release this tool."""
        started.set()
        assert release.wait(5)
        return "done"

    monkeypatch.setattr(MockChatModel, "_astream", record)
    model = MockChatModel(
        mock_responses=[
            MockResponse(tool_calls=[{"id": "work", "name": "blocked_work", "args": {}}]),
            MockResponse(content="finished"),
        ],
        loop=False,
    )
    writer = _ConcreteWriter(session_code="steering-chat")
    saver = MemorySaver()
    writer.checkpoint_writes = []
    original_put = saver.aput

    async def capture_put(*args, **kwargs):
        writer.checkpoint_writes.append(True)
        return await original_put(*args, **kwargs)

    monkeypatch.setattr(saver, "aput", capture_put)
    agent = ChatCompletionAgent(
        chat_model=model,
        checkpointer=saver,
        thread_id="steering-chat",
        chat_history=[ChatPrompt(role="user", content="start")],
        tools=[blocked_work],
        event_handler=writer,
    )
    yield agent, started, release, model_inputs, writer
    release.set()


def test_streaming_chat_applies_steer_without_starting_another_run(steering_chat):
    from concurrent.futures import ThreadPoolExecutor

    from aidev_agent.services.messages_handler.factory import message_handler_factory

    agent, started, release, inputs, writer = steering_chat

    def collect():
        return [json.loads(chunk[6:]) for chunk in agent.execute(ExecuteKwargs(stream=True))]

    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(collect)
        assert started.wait(5)
        message_handler_factory.get().publish_current_control("steering-chat", "input", "focus on failures")
        release.set()
        events = result.result(timeout=10)
    assert len([e for e in events if e["type"] == "RUN_STARTED"]) == 1
    assert any("focus on failures" in str(m.content) for m in inputs[-1] if isinstance(m, HumanMessage))
    assert not any(e.get("name") == "run_input_status" for e in events)
    _assert_steer_user_message_delivery(events, writer)
    assert len(writer.checkpoint_writes) == 1


def _assert_steer_user_message_delivery(events, writer):
    starts = [event for event in events if event["type"] == "TEXT_MESSAGE_START" and event["role"] == "user"]
    assert len(starts) == 1
    message_id = starts[0]["messageId"]
    text_events = [event for event in events if event.get("messageId") == message_id]
    assert [event["type"] for event in text_events] == [
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
    ]
    assert text_events[1]["delta"] == "focus on failures"
    records = [record for record in writer.created_contents if record["role"] == "user"]
    assert len(records) == 1 and records[0]["property"]["builtin_property"]["message_id"] == message_id


def _user_text_events():
    return [
        TextMessageStartEvent(message_id="steer-id", role="user", raw_event={"data": {"input_id": "input"}}),
        TextMessageContentEvent(message_id="steer-id", delta="direction"),
        TextMessageEndEvent(message_id="steer-id"),
    ]


@pytest.mark.parametrize("failure", [False, True])
def test_user_text_events_persist_and_deduplicate(failure):
    writer = _ConcreteWriter(session_code="steer-received")
    if failure:
        writer._do_create_content = MagicMock(side_effect=RuntimeError("platform unavailable"))
    events = _user_text_events()
    for event in events:
        writer(event)
    assert ("steer-id" in writer._written_message_ids) is (not failure)
    if not failure:
        for event in events:
            writer(event)
        assert len(writer.created_contents) == 1


def test_user_text_uses_shared_buffer_and_is_written_only_at_end():
    writer = _ConcreteWriter(session_code="user-stream")
    start, content, end = _user_text_events()
    writer(start)
    writer(content)
    assert not writer.created_contents
    assert writer._streaming_messages["steer-id"]["role"] == "user"
    assert writer._streaming_messages["steer-id"]["content"] == "direction"
    writer(end)
    assert writer.created_contents[0]["role"] == "user"
    assert writer.created_contents[0]["content"] == "direction"
    assert not writer._streaming_messages


@pytest.mark.parametrize("terminal", ["finished", "error", "cancelled_finished", "cancelled_error"])
@pytest.mark.parametrize("with_assistant", [False, True])
def test_terminal_only_settles_assistant_text_from_shared_buffer(terminal, with_assistant):
    writer = _ConcreteWriter(session_code="shared-stream")
    start, content, _ = _user_text_events()
    writer(start)
    writer(content)
    writer._thinking_content = "reasoning"
    if with_assistant:
        writer(TextMessageStartEvent(message_id="assistant-id", role="assistant"))
        writer(TextMessageContentEvent(message_id="assistant-id", delta="assistant fragment"))
        writer(TextMessageEndEvent(message_id="assistant-id"))
        assert writer._streaming_messages["assistant-id"]["role"] == "assistant"
    if terminal.endswith("finished"):
        run_id = RunId.CANCELLED if terminal.startswith("cancelled") else "run"
        writer(RunFinishedEvent(thread_id="thread", run_id=run_id))
    else:
        message = RunId.CANCELLED_MESSAGE if terminal.startswith("cancelled") else "model failed"
        writer(RunErrorEvent(message=message))
    assert not any(record["content"] == "direction" for record in writer.created_contents)
    assert any(record["role"] == "reasoning" for record in writer.created_contents)
    if with_assistant:
        assert any(record["content"] == "assistant fragment" for record in writer.created_contents)
    elif terminal.startswith("cancelled"):
        assert any(record["content"] == writer.PAUSED_CONTENT_MESSAGE for record in writer.created_contents)
    assert not writer._streaming_messages


@pytest.mark.parametrize("malformed", [True, False])
def test_sync_checkpoint_preserves_legacy_handoff_before_removing_tool_messages(malformed):
    from langgraph.graph import StateGraph

    from aidev_agent.core.graphs.react.graph import DefaultState
    from aidev_agent.core.nodes.model.handoff_ledger import covered_end

    builder = StateGraph(DefaultState)
    builder.add_node("model", lambda state: {})
    builder.set_entry_point("model")
    builder.set_finish_point("model")
    graph = builder.compile(checkpointer=MemorySaver())
    cfg = {"configurable": {"thread_id": "legacy-handoff"}}
    tool = ToolMessage(id="old-uuid", content="offline", tool_call_id="call-1")
    original = {"rounds": [{"searchable_until": tool.id, "summary": "已检查"}]}
    if malformed:
        original["rounds"][0]["items"] = [None]
    graph.invoke({"messages": [tool], "handoff": original}, cfg)

    ChatCompletionAgent._sync_checkpoint_messages(MagicMock(), graph, cfg)
    assert not graph.get_state(cfg).values["messages"]
    restored = tool.model_copy(update={"id": "102"})
    state = graph.invoke({"messages": [restored, HumanMessage(content="继续")]}, cfg)
    assert [m.id for m in state["messages"][:1]] == ["102"]
    if malformed:
        assert state["handoff"] == {}
    else:
        assert covered_end(state["messages"], state["handoff"]["rounds"][0]) == 1
