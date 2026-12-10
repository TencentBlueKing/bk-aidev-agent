from unittest.mock import MagicMock, patch

import pytest
from aidev_agent.pydantic_models import (
    AgentExecutorKwargs,
    AgentOptions,
    ChatPrompt,
    ExecuteKwargs,
    IntentRecognition,
    KnowledgebaseSettings,
    SessionContentExtra,
    SessionContentProperty,
)
from aidev_agent.services.common_agent import CommonQAAgent


class TestExecuteKwargsSandboxPvId:
    """Tests for ExecuteKwargs.sandbox_pv_id field (Phase 39)."""

    def test_default_is_none(self):
        """ExecuteKwargs() has sandbox_pv_id=None by default."""
        ek = ExecuteKwargs()
        assert hasattr(ek, "sandbox_pv_id")
        assert ek.sandbox_pv_id is None

    def test_stores_value_correctly(self):
        """ExecuteKwargs(sandbox_pv_id='vol-abc') stores the value correctly."""
        ek = ExecuteKwargs(sandbox_pv_id="vol-abc")
        assert ek.sandbox_pv_id == "vol-abc"

    def test_model_dump_includes_sandbox_pv_id(self):
        """ExecuteKwargs().model_dump() includes sandbox_pv_id=None in output."""
        ek = ExecuteKwargs()
        d = ek.model_dump()
        assert "sandbox_pv_id" in d
        assert d["sandbox_pv_id"] is None

    def test_model_copy_preserves_sandbox_pv_id(self):
        """ExecuteKwargs(sandbox_pv_id='vol-abc').model_copy() preserves sandbox_pv_id."""
        ek = ExecuteKwargs(sandbox_pv_id="vol-abc")
        ek2 = ek.model_copy()
        assert ek2.sandbox_pv_id == "vol-abc"

    def test_model_dump_with_value_includes_sandbox_pv_id(self):
        """model_dump() with sandbox_pv_id='vol-abc' includes the value."""
        ek = ExecuteKwargs(sandbox_pv_id="vol-abc")
        d = ek.model_dump()
        assert d["sandbox_pv_id"] == "vol-abc"


def test_chat_prompt():
    chat_prompt = ChatPrompt(role="system", content="aaa", extra=SessionContentExtra(rendered_content="bbbb"))
    assert chat_prompt.content == "bbbb"

    chat_prompt = ChatPrompt(role="system", content="aaa")
    assert chat_prompt.content == "aaa"


def test_session_content_property_keeps_trace_id():
    trace_id = "a" * 32

    assert SessionContentProperty(trace_id=trace_id).model_dump()["trace_id"] == trace_id


def test_legacy_agent_options_allow_extra_fields():
    options = AgentOptions(
        intent_recognition_options=IntentRecognition(agent_type="deepseek_r1"),
        knowledge_query_options=KnowledgebaseSettings(document_fragment_count=3),
    )

    assert options.intent_recognition_options.model_extra["agent_type"] == "deepseek_r1"
    assert options.knowledge_query_options.model_extra["document_fragment_count"] == 3
    assert KnowledgebaseSettings().rejection_message


class TestAgentExecutorKwargs:
    """Tests for AgentExecutorKwargs model."""

    def test_create_minimal_config(self):
        """Test creating config with minimal required fields."""
        mock_llm = MagicMock()
        config = AgentExecutorKwargs(llm=mock_llm)

        assert config.llm == mock_llm
        assert config.knowledge_llm is None
        assert config.extra_tools is None
        assert config.support_vision is False
        assert config.tool_execution_interval == 10

    def test_create_full_config(self):
        """Test creating config with all fields populated."""
        mock_llm = MagicMock()
        mock_knowledge_llm = MagicMock()
        mock_tools = [MagicMock(), MagicMock()]
        mock_callbacks = [MagicMock()]
        mock_file_store = MagicMock()
        mock_checkpointer = MagicMock()
        execute_kwargs = ExecuteKwargs(stream=True)

        config = AgentExecutorKwargs(
            llm=mock_llm,
            knowledge_llm=mock_knowledge_llm,
            non_thinking_llm="gpt-4",
            extra_tools=mock_tools,
            chat_history=[],
            tool_execution_interval=5,
            support_vision=True,
            file_store=mock_file_store,
            callbacks=mock_callbacks,
            execute_kwargs=execute_kwargs,
            checkpointer=mock_checkpointer,
        )

        assert config.llm == mock_llm
        assert config.knowledge_llm == mock_knowledge_llm
        assert config.non_thinking_llm == "gpt-4"
        assert config.extra_tools == mock_tools
        assert config.chat_history == []
        assert config.tool_execution_interval == 5
        assert config.support_vision is True
        assert config.file_store == mock_file_store
        assert config.callbacks == mock_callbacks
        assert config.execute_kwargs == execute_kwargs
        assert config.checkpointer == mock_checkpointer

    def test_model_dump_excludes_none(self):
        """Test that model_dump(exclude_none=True) excludes None values."""
        mock_llm = MagicMock()
        config = AgentExecutorKwargs(
            llm=mock_llm,
            tool_execution_interval=5,
        )

        dumped = config.model_dump(exclude_none=True)

        assert "llm" in dumped
        assert "tool_execution_interval" in dumped
        assert "knowledge_llm" not in dumped
        assert "extra_tools" not in dumped
        assert "file_store" not in dumped

    def test_execute_kwargs_stream_mode_defaults_to_start_and_accepts_attach(self):
        assert ExecuteKwargs().stream_mode == "start"
        assert ExecuteKwargs(stream_mode="attach").stream_mode == "attach"

    def test_execute_kwargs_rejects_unknown_stream_mode(self):
        with pytest.raises(ValueError):
            ExecuteKwargs(stream_mode="resume")

    def test_model_dump_for_builder_kwargs(self):
        """Test that model_dump produces valid kwargs for ReActAgentBuilder."""
        mock_llm = MagicMock()
        mock_tools = [MagicMock()]

        config = AgentExecutorKwargs(
            llm=mock_llm,
            knowledge_llm=mock_llm,
            extra_tools=mock_tools,
            support_vision=True,
        )

        dumped = config.model_dump(exclude_none=True)

        # Verify essential keys are present
        assert "llm" in dumped
        assert "knowledge_llm" in dumped
        assert "extra_tools" in dumped
        assert "support_vision" in dumped

    def test_arbitrary_types_allowed(self):
        """Test that config accepts arbitrary types like BaseChatModel."""
        # This tests that arbitrary_types_allowed=True is working
        mock_llm = MagicMock()
        mock_llm.model_name = "test-model"

        config = AgentExecutorKwargs(llm=mock_llm)

        assert config.llm.model_name == "test-model"

    def test_config_extension(self):
        """Test that config can be extended with custom fields."""

        class CustomConfig(AgentExecutorKwargs):
            """Extended config for custom agent."""

            custom_param: str | None = None
            custom_int: int = 42

        mock_llm = MagicMock()
        config = CustomConfig(
            llm=mock_llm,
            custom_param="custom_value",
            custom_int=100,
        )

        assert config.llm == mock_llm
        assert config.custom_param == "custom_value"
        assert config.custom_int == 100

        # Test model_dump with exclusion
        dumped = config.model_dump(exclude_none=True, exclude={"custom_param"})
        assert "llm" in dumped
        assert "custom_param" not in dumped
        assert "custom_int" in dumped


class TestCommonQAAgentGetAgentExecutor:
    """Tests for CommonQAAgent.get_agent_executor() (kwargs-only + model_validate)."""

    @patch("aidev_agent.services.common_agent.agent.ReActAgentBuilder")
    def test_get_agent_executor_validates_kwargs_and_calls_builder(self, mock_builder_class):
        mock_llm = MagicMock()

        mock_builder = MagicMock()
        mock_builder.set_bkai_options.return_value = mock_builder
        mock_builder.enable_security_runtime.return_value = mock_builder
        mock_builder.build.return_value = (MagicMock(), MagicMock())
        mock_builder_class.return_value = mock_builder

        agent, cfg = CommonQAAgent.get_agent_executor(
            llm=mock_llm,
            knowledge_llm=mock_llm,
            support_vision=True,
        )

        mock_builder_class.assert_called_once_with()
        mock_builder.set_bkai_options.assert_called_once()
        called_options = mock_builder.set_bkai_options.call_args.args[0]
        assert isinstance(called_options, AgentExecutorKwargs)
        assert called_options.llm == mock_llm
        assert called_options.knowledge_llm == mock_llm
        assert called_options.support_vision is True

    @patch("aidev_agent.services.common_agent.agent.ReActAgentBuilder")
    def test_get_agent_executor_preserves_extra_fields(self, mock_builder_class):
        mock_llm = MagicMock()

        mock_builder = MagicMock()
        mock_builder.set_bkai_options.return_value = mock_builder
        mock_builder.enable_security_runtime.return_value = mock_builder
        mock_builder.build.return_value = (MagicMock(), MagicMock())
        mock_builder_class.return_value = mock_builder

        CommonQAAgent.get_agent_executor(
            llm=mock_llm,
            knowledge_llm=mock_llm,
            custom_param="custom_value",
        )

        called_options = mock_builder.set_bkai_options.call_args.args[0]
        dumped = called_options.model_dump(exclude_none=True)
        assert dumped["custom_param"] == "custom_value"


def test_execute_kwargs_input_default_empty():
    assert ExecuteKwargs().input == ""


def test_execute_kwargs_input_assignment_and_serialization():
    kwargs = ExecuteKwargs(input="hi")
    assert kwargs.input == "hi"
    assert kwargs.model_dump()["input"] == "hi"


def test_apply_session_caller_defaults_fills_executor_from_username():
    kwargs = ExecuteKwargs().apply_session_caller_defaults("user")
    assert kwargs.caller_bk_app_code is None
    assert kwargs.caller_bk_biz_env is None
    assert kwargs.caller_order_type is None
    assert kwargs.executor == "user"
    assert kwargs.caller_executor == "user"


def test_apply_session_caller_defaults_keeps_explicit_values():
    kwargs = ExecuteKwargs(
        caller_bk_app_code="other-app",
        caller_bk_biz_env="public",
        caller_order_type="ai-auto",
        executor="user-b",
        caller_executor="user-a",
    ).apply_session_caller_defaults("ignored")
    assert kwargs.caller_bk_app_code == "other-app"
    assert kwargs.caller_bk_biz_env == "public"
    assert kwargs.caller_order_type == "ai-auto"
    assert kwargs.executor == "user-b"
    assert kwargs.caller_executor == "user-a"


def test_apply_session_caller_defaults_without_username_leaves_caller_fields_unset():
    kwargs = ExecuteKwargs().apply_session_caller_defaults(None)
    assert kwargs.caller_bk_app_code is None
    assert kwargs.caller_bk_biz_env is None
    assert kwargs.caller_order_type is None
    assert kwargs.executor is None
    assert kwargs.caller_executor is None


def test_to_caller_context_skips_empty_and_trace_headers():
    kwargs = ExecuteKwargs(
        caller_bk_app_code="app-001",
        caller_bk_biz_env="public",
        caller_bk_biz_id=100,
        caller_executor="user-a",
        executor="user-a",
        caller_order_type="ai-auto",
        caller_trace_context={"traceparent": "00-abc"},
    )
    assert kwargs.to_caller_context() == {
        "caller_bk_app_code": "app-001",
        "caller_bk_biz_env": "public",
        "caller_bk_biz_id": 100,
        "caller_executor": "user-a",
        "caller_order_type": "ai-auto",
        "executor": "user-a",
    }


def test_apply_caller_context_fills_empty_and_keeps_explicit():
    kwargs = ExecuteKwargs(executor="user-b").apply_caller_context(
        {
            "caller_bk_app_code": "app-001",
            "executor": "user-a",
            "caller_executor": "user-a",
        }
    )
    assert kwargs.caller_bk_app_code == "app-001"
    assert kwargs.executor == "user-b"
    assert kwargs.caller_executor == "user-a"


def test_apply_caller_context_overwrite_on_resume():
    kwargs = ExecuteKwargs(executor="approver").apply_caller_context(
        {"executor": "user-a", "caller_executor": "user-a", "caller_bk_app_code": "app-001"},
        overwrite=True,
    )
    assert kwargs.executor == "user-a"
    assert kwargs.caller_executor == "user-a"
    assert kwargs.caller_bk_app_code == "app-001"


class TestExecuteKwargsMode:
    """工具加载模式 ``mode``：默认值、合法取值、非法拒绝与复制/序列化保留。"""

    def test_default_is_default(self):
        assert ExecuteKwargs().mode == "default"

    @pytest.mark.parametrize("mode", ["default", "dontInterrupt", "dontAsk"])
    def test_accepts_legal_values(self, mode):
        kw = ExecuteKwargs(mode=mode)
        assert kw.mode == mode
        assert kw.model_dump()["mode"] == mode

    def test_rejects_illegal_value(self):
        with pytest.raises(ValueError):
            ExecuteKwargs(mode="disabled")

    def test_model_copy_preserves_mode(self):
        assert ExecuteKwargs(mode="dontInterrupt").model_copy().mode == "dontInterrupt"

    def test_json_schema_exposes_enum(self):
        """Literal 使 schema 直接带出三项枚举，模板/文档无需另立常量。"""
        mode_schema = ExecuteKwargs.model_json_schema()["properties"]["mode"]
        assert mode_schema["enum"] == ["default", "dontInterrupt", "dontAsk"]
        assert mode_schema["default"] == "default"


class TestExecuteKwargsForChild:
    """白名单派生子智能体执行参数：只传播跨边界字段，隔离父单轮私有状态。"""

    @pytest.mark.parametrize(
        "field, parent_value, expected_default",
        [
            ("resume", [{"interruptId": "intr-1", "payload": {"answers": [{"answer": "业务1"}]}}], None),
            ("input", "父轮次用户输入", ""),
            ("thread_id", "parent-thread", None),
            ("turn_id", "turn-parent", ""),
            ("agent_code", "parent-agent", ""),
            ("version", "v2", None),
            ("stream_mode", "attach", "start"),
            ("legacy_streaming", True, False),
            ("background_only", True, False),
            ("passthrough_input", True, False),
            ("run_agent", True, False),
        ],
    )
    def test_strips_parent_turn_fields(self, field, parent_value, expected_default):
        parent = ExecuteKwargs(**{field: parent_value, "session_code": "parent-sess"})
        child = parent.for_child(session_code="child-sess")
        assert getattr(child, field) == expected_default

    def test_inherits_allowed_fields_and_increments_depth(self):
        parent = ExecuteKwargs(
            executor="alice",
            session_code="parent-sess",
            caller_bk_app_code="parent-app",
            caller_bk_biz_env="prod",
            caller_bk_biz_id=42,
            caller_executor="alice",
            caller_order_type="incident",
            caller_trace_context={"traceparent": "00-abc"},
            stream_timeout=60,
            invoke_timeout=90,
            spawn_depth=1,
            max_spawn_depth=3,
            tool_deny=["bash"],
            tool_allow=["search"],
            mode="dontAsk",
            sandbox_pv_id="vol-parent",
        )
        child = parent.for_child(session_code="child-sess", caller_bk_app_code="child-caller", invoke_timeout=120)
        assert child.executor == "alice"
        assert child.caller_bk_app_code == "child-caller"
        assert child.caller_bk_biz_id == 42
        assert child.caller_trace_context == {"traceparent": "00-abc"}
        assert child.stream_timeout == 60 and child.invoke_timeout == 120
        assert child.spawn_depth == 2 and child.spawned_by == "parent-sess" and child.max_spawn_depth == 3
        assert child.tool_deny == ["bash"] and child.tool_allow == ["search"]
        assert child.mode == "dontAsk" and child.sandbox_pv_id == "vol-parent"
        assert child.stream is True and child.persist_input is True and child.session_code == "child-sess"

    def test_isolates_mutable_fields_and_private_cache(self):
        parent = ExecuteKwargs(
            session_code="parent-sess",
            tool_deny=["bash"],
            tool_allow=["search"],
            caller_trace_context={"traceparent": "00-abc"},
        )
        parent.remember_running_session({"session_code": "parent-sess", "session_property": {"sandbox_pv_id": "v1"}})
        child = parent.for_child(session_code="child-sess")
        child.tool_deny.append("write")
        child.tool_allow.append("read")
        child.caller_trace_context["extra"] = "1"
        assert parent.tool_deny == ["bash"] and parent.tool_allow == ["search"]
        assert parent.caller_trace_context == {"traceparent": "00-abc"}
        assert child.take_running_caller_context("parent-sess") is None
        assert child.running_pv_id("parent-sess") is None
