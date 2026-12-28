# -*- coding: utf-8 -*-
"""
测试 ReActAgentBuilder 的完整行为：用户配置、build 预处理、返回值、E2E
"""

import ast
import inspect
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from typing import List, TypedDict, get_type_hints
from unittest.mock import MagicMock, patch

import pytest
from langchain.agents.middleware.types import AgentMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import BaseTool, tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

import aidev_agent.core.graphs.react.graph as graph_module
from aidev_agent.config import settings
from aidev_agent.core.graphs.react.graph import DefaultState, ReActAgentBuilder
from aidev_agent.core.graphs.react.skill_middleware import SkillsPromptMiddleware, _extract_paas_params
from aidev_agent.core.graphs.react.team_middleware import TeamPromptMiddleware
from aidev_agent.core.graphs.react.tool_lazy_loading_middleware import ToolDirectoryMiddleware
from aidev_agent.core.nodes.model.pydantic_models import ModelNodeSettings
from aidev_agent.core.nodes.tool import ToolNodeSettings
from aidev_agent.core.tools.a2a_tools.types import AgentSpec
from aidev_agent.core.tools.ask_user_question import ask_user_question
from aidev_agent.core.tools.runtime_tools import RuntimeBackendResolver
from aidev_agent.core.tools.runtime_tools.bubblewrap_backend import BubblewrapFilesystemBackend
from aidev_agent.core.tools.skill.bkai_backend import BkAiBackend
from aidev_agent.core.tools.tool_lazy_loading.meta_tools import CALL_TOOL_NAME, DESCRIBE_TOOL_NAME
from aidev_agent.packages.langchain_core.models import ChatModel
from aidev_agent.packages.langgraph.streaming.streaming_protocol import AgentStreamAdapter
from aidev_agent.pydantic_models import (
    AgentExecutorKwargs,
    ExecuteKwargs,
    KnowledgeSettings,
    ModelContextSettings,
    SandboxPolicy,
    SecuritySettings,
)

# ============================================================================
# 测试工具定义
# ============================================================================


@tool
def calculator(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b


@tool
def multiplier(a: int, b: int) -> int:
    """Multiply two numbers."""
    return a * b


def _tool_mock(name: str) -> MagicMock:
    """构造带合法工具名的 BaseTool mock：去重按 name 索引，mock 必须显式给出 name。"""
    mock = MagicMock(spec=BaseTool)
    mock.name = name
    return mock


# ============================================================================
# 自定义 Middleware 用于测试
# ============================================================================


class CustomMiddlewareWithWrap(AgentMiddleware):
    """覆盖了 wrap_tool_call 的中间件"""

    def wrap_tool_call(self, request, execute):
        return execute(request)


class CustomMiddlewareWithAwrap(AgentMiddleware):
    """覆盖了 awrap_tool_call 的中间件"""

    async def awrap_tool_call(self, request, execute):
        return await execute(request)


class CustomMiddlewareWithTools(AgentMiddleware):
    """带有 tools 属性的中间件"""

    def __init__(self, tools: List[BaseTool]):
        self.tools = tools


class CustomMiddlewareNoOverride(AgentMiddleware):
    """没有覆盖任何方法的中间件"""


# ============================================================================
# SKILL.md 辅助写入
# ============================================================================


def _write_skill(root: Path, *, name: str, description: str, body: str, runtime: str | None = None) -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_md = skill_dir / "SKILL.md"
    frontmatter = f"name: {name}\ndescription: {description}\n"
    if runtime is not None:
        frontmatter += f"runtime: {runtime}\n"
    skill_md.write_text(
        "---\n" + frontmatter + "---\n\n" + body + "\n",
        encoding="utf-8",
    )
    return skill_md


# ============================================================================
# 用于 build 测试的通用 patch 上下文
# ============================================================================

# 安全配置不再回落默认：构建 ReActAgentBuilder 的用例必须显式注入
# SecuritySettings()，否则 build() 经 _prepare_agent_options 抛 ValueError
# （与生产一致）。仅关注非安全功能的用例用本 helper 注入空配置表达
# 「不关心安全配置」。
_DEFAULT_SECURITY = SecuritySettings()


def _builder_with_security() -> ReActAgentBuilder:
    """构造已注入默认安全配置的 builder（等价于生产链路 security_settings 必传）。"""
    return ReActAgentBuilder().set_bkai_options(AgentExecutorKwargs(security_settings=_DEFAULT_SECURITY))


# ============================================================================
# A. 用户配置阶段测试
# ============================================================================


class TestReActAgentBuilder:
    """ReActAgentBuilder 全面测试"""

    # ----------------------------------------------------------------
    # A. 用户配置阶段 - setter 方法正确赋值 + 链式调用
    # ----------------------------------------------------------------

    def test_set_llm(self):
        """set_llm 应设置 _llm 并返回 self"""
        builder = ReActAgentBuilder()
        llm = MagicMock()
        result = builder.set_llm(llm)
        assert builder._llm is llm
        assert result is builder

    def test_set_knowledge_llm(self):
        builder = ReActAgentBuilder()
        llm = MagicMock()
        result = builder.set_knowledge_llm(llm)
        assert builder._knowledge_llm is llm
        assert result is builder

    def test_set_non_thinking_llm(self):
        builder = ReActAgentBuilder()
        llm = MagicMock(spec=BaseChatModel)
        result = builder.set_non_thinking_llm(llm)
        assert builder._non_thinking_llm is llm
        assert result is builder

    def test_set_llm_token_limit(self):
        builder = ReActAgentBuilder()
        result = builder.set_llm_token_limit(50000)
        assert builder._llm_token_limit == 50000
        assert result is builder

    def test_set_suffix(self):
        builder = ReActAgentBuilder()
        result = builder.set_suffix("suffix text")
        assert builder._suffix == "suffix text"
        assert result is builder

    def test_set_chat_history(self):
        builder = ReActAgentBuilder()
        history = [HumanMessage(content="hi")]
        result = builder.set_chat_history(history)
        assert builder._chat_history is history
        assert result is builder

    def test_set_knowledge_items(self):
        builder = ReActAgentBuilder()
        items = [{"id": "1"}]
        result = builder.set_knowledge_items(items)
        assert builder._knowledge_items is items
        assert result is builder

    def test_set_knowledge_bases(self):
        builder = ReActAgentBuilder()
        bases = [{"id": "kb1"}]
        result = builder.set_knowledge_bases(bases)
        assert builder._knowledge_bases is bases
        assert result is builder

    def test_set_enable_query_clarification(self):
        builder = ReActAgentBuilder()
        result = builder.set_enable_query_clarification(True)
        assert builder._enable_query_clarification is True
        assert result is builder

    def test_set_enable_skills(self):
        builder = ReActAgentBuilder()
        result = builder.set_enable_skills(True)
        assert builder._enable_skills is True
        assert result is builder

    def test_set_skill_sources_replaces(self):
        builder = ReActAgentBuilder()
        builder._skill_sources = ["old"]
        result = builder.set_skill_sources(["new1", "new2"])
        assert builder._skill_sources == ["new1", "new2"]
        assert result is builder

    def test_add_skill_sources_appends(self):
        builder = ReActAgentBuilder()
        builder.set_skill_sources(["a"])
        result = builder.add_skill_sources(["b", "c"])
        assert builder._skill_sources == ["a", "b", "c"]
        assert result is builder

    def test_set_tools_replaces(self):
        builder = ReActAgentBuilder()
        builder._extra_tools = [calculator]
        result = builder.set_tools([multiplier])
        assert len(builder._extra_tools) == 1
        assert builder._extra_tools[0] is multiplier
        assert result is builder

    def test_set_tools_none_clears(self):
        builder = ReActAgentBuilder()
        builder._extra_tools = [calculator]
        builder.set_tools(None)
        assert builder._extra_tools == []

    def test_add_tools_appends(self):
        builder = ReActAgentBuilder()
        builder.set_tools([calculator])
        result = builder.add_tools([multiplier])
        assert len(builder._extra_tools) == 2
        assert result is builder

    def test_set_tool_node_options(self):
        builder = ReActAgentBuilder()
        opts = ToolNodeSettings()
        result = builder.set_tool_node_options(opts)
        assert builder._tool_node_options is opts
        assert result is builder

    def test_set_enable_runtime_tool(self):
        builder = ReActAgentBuilder()
        result = builder.set_enable_runtime_tool(True)
        assert builder._enable_runtime_tool is True
        assert result is builder

    def test_register_runtime_type(self):
        builder = ReActAgentBuilder()
        fake_cls = type("FakeBackend", (), {})
        resolver = RuntimeBackendResolver()
        result = builder.set_runtime_backend_resolver(resolver).register_runtime_type("custom", fake_cls)
        assert resolver._backend_cls["custom"] is fake_cls
        assert result is builder
        # 注销分支：cls=None 时 pop 静默
        builder.register_runtime_type("custom", None)
        assert "custom" not in resolver._backend_cls

    def test_register_runtime_type_conflict_raises(self):
        builder = ReActAgentBuilder()
        fake_cls_a = type("FakeBackendA", (), {})
        fake_cls_b = type("FakeBackendB", (), {})
        resolver = RuntimeBackendResolver()
        builder.set_runtime_backend_resolver(resolver).register_runtime_type("custom", fake_cls_a)
        with pytest.raises(ValueError):
            builder.register_runtime_type("custom", fake_cls_b)
        # 同名同类幂等
        builder.register_runtime_type("custom", fake_cls_a)
        assert resolver._backend_cls["custom"] is fake_cls_a

    def test_enable_runtime_requires_resolver(self):
        """未注入 resolver 时 enable_runtime_* 应抛异常（_require_runtime_backend_resolver 生效）。"""
        builder = ReActAgentBuilder()
        with pytest.raises(RuntimeError, match="runtime_backend_resolver"):
            builder.enable_runtime_local(True)
        with pytest.raises(RuntimeError, match="runtime_backend_resolver"):
            builder.enable_runtime_agent_run(True)
        with pytest.raises(RuntimeError, match="runtime_backend_resolver"):
            builder.enable_runtime_paas(True)

    def test_enable_runtime_local_registers_and_removes(self):
        builder = ReActAgentBuilder()
        resolver = RuntimeBackendResolver()
        builder.set_runtime_backend_resolver(resolver)
        result = builder.enable_runtime_local(True)
        assert resolver.have_runtime_cls("local")
        assert "local" in resolver._backend_cls
        assert "local" in builder._runtime_param_with_skill
        assert result is builder
        builder.enable_runtime_local(False)
        assert not resolver.have_runtime_cls("local")
        assert "local" not in resolver._backend_cls

    def test_enable_runtime_agent_run_registers_and_removes(self):
        builder = ReActAgentBuilder()
        resolver = RuntimeBackendResolver()
        builder.set_runtime_backend_resolver(resolver)
        result = builder.enable_runtime_agent_run(True)
        assert resolver.have_runtime_cls("agent_run")
        assert "agent_run" in resolver._backend_cls
        assert "agent_run" in builder._runtime_param_with_skill
        assert result is builder
        builder.enable_runtime_agent_run(False)
        assert not resolver.have_runtime_cls("agent_run")
        assert "agent_run" not in resolver._backend_cls

    def test_enable_runtime_paas_registers_and_removes(self):
        builder = ReActAgentBuilder()
        resolver = RuntimeBackendResolver()
        builder.set_runtime_backend_resolver(resolver)
        result = builder.enable_runtime_paas(True)
        assert resolver.have_runtime_cls("paas_sandbox")
        assert "paas_sandbox" in resolver._backend_cls
        assert "paas_sandbox" in builder._runtime_param_with_skill
        assert result is builder
        builder.enable_runtime_paas(False)
        assert not resolver.have_runtime_cls("paas_sandbox")
        assert "paas_sandbox" not in resolver._backend_cls

    def test_enable_security_runtime_default_true(self):
        """测试默认情况下 _enable_security_runtime 为 True"""
        builder = ReActAgentBuilder()
        assert builder._enable_security_runtime is True

    def test_enable_security_runtime_set_true(self):
        """测试 enable_security_runtime(True) 设置为 True"""
        builder = ReActAgentBuilder()
        # 先设置为 False 再设置回来
        builder._enable_security_runtime = False
        result = builder.enable_security_runtime(True)
        assert builder._enable_security_runtime is True
        assert result is builder

    def test_enable_security_runtime_set_false(self):
        """测试 enable_security_runtime(False) 设置为 False"""
        builder = ReActAgentBuilder()
        result = builder.enable_security_runtime(False)
        assert builder._enable_security_runtime is False
        assert result is builder

    def test_enable_security_runtime_chained_call(self):
        """测试 enable_security_runtime 支持链式调用"""
        llm = MagicMock()
        builder = ReActAgentBuilder().set_llm(llm).enable_security_runtime(False).set_debug(True)
        assert builder._enable_security_runtime is False
        assert builder._debug is True

    def test_set_callbacks(self):
        builder = ReActAgentBuilder()
        cb = [MagicMock()]
        result = builder.set_callbacks(cb)
        assert builder._callbacks is cb
        assert result is builder

    def test_set_file_store(self):
        builder = ReActAgentBuilder()
        store = MagicMock()
        result = builder.set_file_store(store)
        assert builder._file_store is store
        assert result is builder

    def test_set_checkpointer(self):
        builder = ReActAgentBuilder()
        cp = MagicMock()
        result = builder.set_checkpointer(cp)
        assert builder._checkpointer is cp
        assert result is builder

    def test_set_store(self):
        builder = ReActAgentBuilder()
        store = MagicMock()
        result = builder.set_store(store)
        assert builder._store is store
        assert result is builder

    def test_set_langchain_middleware(self):
        builder = ReActAgentBuilder()
        mw = [CustomMiddlewareWithWrap()]
        result = builder.set_langchain_middleware(mw)
        assert builder._langchain_middleware is mw
        assert result is builder

    def test_set_state_schema(self):
        builder = ReActAgentBuilder()
        schema = MagicMock()
        result = builder.set_state_schema(schema)
        assert builder._state_schema is schema
        assert result is builder

    def test_set_interrupt_before(self):
        builder = ReActAgentBuilder()
        result = builder.set_interrupt_before(["model"])
        assert builder._interrupt_before == ["model"]
        assert result is builder

    def test_set_interrupt_after(self):
        builder = ReActAgentBuilder()
        result = builder.set_interrupt_after(["tools"])
        assert builder._interrupt_after == ["tools"]
        assert result is builder

    def test_set_debug(self):
        builder = ReActAgentBuilder()
        result = builder.set_debug(True)
        assert builder._debug is True
        assert result is builder

    def test_set_name(self):
        builder = ReActAgentBuilder()
        result = builder.set_name("my-graph")
        assert builder._name == "my-graph"
        assert result is builder

    def test_set_cache(self):
        builder = ReActAgentBuilder()
        cache = MagicMock()
        result = builder.set_cache(cache)
        assert builder._cache is cache
        assert result is builder

    def test_chained_setters(self):
        """验证多个 setter 可以链式调用"""
        llm = MagicMock()
        builder = ReActAgentBuilder().set_llm(llm).set_support_vision(True).set_debug(True).set_name("chain-test")
        assert builder._llm is llm
        assert builder._support_vision is True
        assert builder._debug is True
        assert builder._name == "chain-test"

    # ----------------------------------------------------------------
    # B. build 预处理阶段测试
    # ----------------------------------------------------------------

    def test_build_raises_without_llm(self):
        """build() 在未设置 llm 时应抛出 ValueError"""
        builder = ReActAgentBuilder()
        with pytest.raises(ValueError, match="缺少 llm"):
            builder.build()

    def test_build_raises_when_knowledge_without_knowledge_llm(self):
        """配置了知识库但 llm/knowledge_llm 均为空时应抛出 ValueError。

        新逻辑下 knowledge_llm 会回退到 non_thinking_llm / llm，
        只有 llm 也为空时才会触发校验失败（由 build() 入口的 llm 校验兜底）。
        """
        builder = ReActAgentBuilder().set_knowledge_bases([{"id": "kb1"}])
        with pytest.raises(ValueError, match="缺少 llm"):
            builder.build()

    def test_build_raises_when_knowledge_query_options_not_knowledgebase_settings(self):
        """knowledge_query_options 不是 KnowledgeSettings 类型时应抛出 ValueError"""
        llm = MagicMock()
        llm.model_name = "gpt-4o"
        builder = ReActAgentBuilder().set_llm(llm)
        builder._knowledge_query_options = {"knowledge_bases": [{"id": "kb1"}]}
        with pytest.raises(ValueError, match="knowledge_query_options 必须为 KnowledgeSettings"):
            builder.build()

    def test_build_extra_tools_passed_to_prepare_agent_tools(self):
        """build() 应将 _extra_tools 传递给 _prepare_agent_tools"""
        llm = MagicMock()
        llm.model_name = "test-model"

        with (
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._prepare_agent_tools",
                return_value=([], [], None),
            ) as mock_prepare_tools,
            patch("aidev_agent.core.graphs.react.graph.std_make_model_node", return_value=MagicMock()),
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph",
                return_value=(MagicMock(), {}),
            ),
        ):
            _builder_with_security().set_llm(llm).set_tools([calculator, multiplier]).set_enable_ask_user_question_tool(
                False
            ).build()
            kwargs = mock_prepare_tools.call_args.kwargs
            assert kwargs["extra_tools"] == [calculator, multiplier]

    def test_build_middleware_tools_collected(self):
        """middleware 中的 tools 属性应被收集到工具列表"""
        builder = ReActAgentBuilder()
        mw = CustomMiddlewareWithTools(tools=[calculator])
        tools, _builtin, _catalog = builder._prepare_agent_tools(
            extra_tools=[],
            langchain_middleware=[mw],
        )
        assert calculator in tools

    def test_init_enable_agentic_rag_tool_default_true(self, monkeypatch):
        """__init__ 应将 _enable_agentic_rag_tool 默认设为 True"""
        monkeypatch.delenv("ENABLE_AGENTIC_RAG_TOOL", raising=False)
        builder = ReActAgentBuilder()
        assert builder._enable_agentic_rag_tool is True

    def test_set_bkai_options_maps_enable_agentic_rag_tool(self):
        """set_bkai_options 应从 knowledge_query_options 提取 enable_agentic_rag_tool"""
        opts = AgentExecutorKwargs(
            knowledge_query_options=KnowledgeSettings(enable_agentic_rag_tool=True),
        )
        builder = ReActAgentBuilder()
        builder.set_bkai_options(opts)
        assert builder._enable_agentic_rag_tool is True

        # 不传 knowledge_query_options 时保持 __init__ 默认（True）
        opts2 = AgentExecutorKwargs()
        builder2 = ReActAgentBuilder()
        builder2.set_bkai_options(opts2)
        assert builder2._enable_agentic_rag_tool is True

    def test_prepare_agent_tools_uses_self_enable_agentic_rag_tool(self):
        """_prepare_agent_tools 应根据 self._enable_agentic_rag_tool 决定是否添加知识工具"""
        sentinel = MagicMock(spec=BaseTool)
        sentinel.name = "knowledge_retrieval"
        builder = ReActAgentBuilder()
        builder._knowledge_llm = MagicMock()
        builder._knowledge_query_options = KnowledgeSettings(enable_agentic_rag_tool=True)

        with patch(
            "aidev_agent.core.graphs.react.graph.make_knowledge_retrieval_tool",
            return_value=sentinel,
        ) as mock_make:
            # enable_agentic_rag_tool=True → 知识工具被添加
            builder._enable_agentic_rag_tool = True
            tools, _builtin, _catalog = builder._prepare_agent_tools(extra_tools=[], langchain_middleware=[])
            assert sentinel in tools
            mock_make.assert_called_once()

            # enable_agentic_rag_tool=False → 知识工具不被添加
            mock_make.reset_mock()
            builder._enable_agentic_rag_tool = False
            tools, _builtin, _catalog = builder._prepare_agent_tools(extra_tools=[], langchain_middleware=[])
            assert sentinel not in tools
            mock_make.assert_not_called()

    def test_build_activate_skill_tool_injected(self, tmp_path, monkeypatch):
        """enable_skills=True 时应注入 activate_skill 工具"""
        monkeypatch.chdir(tmp_path)
        skills_root = tmp_path / ".agent" / "skills"
        _write_skill(skills_root, name="s1", description="d", body="b", runtime="local")

        llm = MagicMock()
        llm.model_name = "gpt-4o"

        captured_tools = {}

        def _fake_make_model_node(*, llm, non_thinking_llm, judge_llm, tools, node_options):
            captured_tools["tools"] = tools
            return MagicMock()

        resolver = MagicMock()
        resolver.runtime_param_description.return_value = "runtime target"
        builder = (
            _builder_with_security()
            .set_llm(llm)
            .set_enable_skills(True)
            .set_enable_runtime_tool(True)
            .set_skill_sources([str(skills_root)])
            .set_runtime_backend_resolver(resolver)
            .enable_runtime_local(True)
        )

        with (
            patch("aidev_agent.core.graphs.react.graph.std_make_model_node", new=_fake_make_model_node),
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph",
                return_value=(MagicMock(), {}),
            ),
        ):
            builder.build()

        tool_names = [t.name for t in captured_tools["tools"]]
        assert "activate_skill" in tool_names

    def test_build_runtime_tools_injected(self, tmp_path, monkeypatch):
        """enable_runtime_tool=True 时应注入 7 个运行时客户端工具"""
        monkeypatch.chdir(tmp_path)
        llm = MagicMock()
        llm.model_name = "gpt-4o"

        captured_tools = {}

        def _fake_make_model_node(*, llm, non_thinking_llm, judge_llm, tools, node_options):
            captured_tools["tools"] = tools
            return MagicMock()

        resolver = MagicMock()
        resolver.runtime_param_description.return_value = "runtime target"
        builder = (
            _builder_with_security()
            .set_llm(llm)
            .set_enable_runtime_tool(True)
            .set_runtime_backend_resolver(resolver)
            .enable_runtime_local(True)
        )

        with (
            patch("aidev_agent.core.graphs.react.graph.std_make_model_node", new=_fake_make_model_node),
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph",
                return_value=(MagicMock(), {}),
            ),
        ):
            builder.build()

        tool_names = [t.name for t in captured_tools["tools"]]
        runtime_expected = {"ls", "read_file", "write_file", "edit_file", "glob", "grep", "execute"}
        assert runtime_expected.issubset(set(tool_names))

    def test_build_skill_sources_creates_registry(self, tmp_path, monkeypatch):
        """enable_skills 时应创建 SkillRegistry 并赋值给 _skill_registry"""
        monkeypatch.chdir(tmp_path)
        skills_root = tmp_path / ".agent" / "skills"
        _write_skill(skills_root, name="s1", description="d", body="b")

        llm = MagicMock()
        llm.model_name = "gpt-4o"

        with (
            patch("aidev_agent.core.graphs.react.graph.std_make_model_node", return_value=MagicMock()),
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph",
                return_value=(MagicMock(), {}),
            ),
        ):
            builder = (
                _builder_with_security().set_llm(llm).set_enable_skills(True).set_skill_sources([str(skills_root)])
            )
            builder.build()

        assert builder._skill_registry is not None

    def test_build_runtime_backend_resolver_uses_injected_resolver(self):
        """enable_runtime_tool=True 时应使用调用方注入的 RuntimeBackendResolver"""
        llm = MagicMock()
        llm.model_name = "gpt-4o"
        resolver = MagicMock()
        resolver.runtime_param_description.return_value = "runtime target"

        with (
            patch("aidev_agent.core.graphs.react.graph.std_make_model_node", return_value=MagicMock()),
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph",
                return_value=(MagicMock(), {}),
            ),
        ):
            builder = (
                _builder_with_security()
                .set_llm(llm)
                .set_enable_runtime_tool(True)
                .set_runtime_backend_resolver(resolver)
            )
            builder.build()

        assert builder._runtime_backend_resolver is resolver

    def test_build_skill_prompt_middleware_injected(self, tmp_path, monkeypatch):
        """enable_skills 时应向 ModelNodeSettings 注入 SkillsPromptMiddleware"""
        monkeypatch.chdir(tmp_path)
        skills_root = tmp_path / ".agent" / "skills"
        _write_skill(skills_root, name="s1", description="d", body="b")

        llm = MagicMock()
        llm.model_name = "gpt-4o"

        captured_node_options = {}

        def _fake_make_model_node(*, llm, non_thinking_llm, judge_llm, tools, node_options):
            captured_node_options["opts"] = node_options
            return MagicMock()

        with (
            patch("aidev_agent.core.graphs.react.graph.std_make_model_node", new=_fake_make_model_node),
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph",
                return_value=(MagicMock(), {}),
            ),
        ):
            (
                _builder_with_security()
                .set_llm(llm)
                .set_enable_skills(True)
                .set_skill_sources([str(skills_root)])
                .build()
            )

        middlewares = captured_node_options["opts"].extra_template_middlewares
        assert any(isinstance(m, SkillsPromptMiddleware) for m in middlewares)

    def test_build_knowledge_node_created_when_knowledge_configured(self):
        """配置知识库且显式开启 enable_knowledge_node 时应创建 knowledge_node"""
        llm = MagicMock()
        llm.model_name = "gpt-4o"
        knowledge_llm = MagicMock()

        with (
            patch(
                "aidev_agent.core.graphs.react.graph.make_knowledge_node",
                return_value=MagicMock(),
            ) as mock_make_kn,
            patch("aidev_agent.core.graphs.react.graph.std_make_model_node", return_value=MagicMock()),
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph",
                return_value=(MagicMock(), {}),
            ),
        ):
            builder = (
                ReActAgentBuilder()
                .set_llm(llm)
                .set_knowledge_llm(knowledge_llm)
                .set_knowledge_bases([{"id": "kb1"}])
                .set_bkai_options(
                    AgentExecutorKwargs(
                        knowledge_query_options=KnowledgeSettings(enable_knowledge_node=True),
                        security_settings=SecuritySettings(),
                    )
                )
            )
            builder.build()
            mock_make_kn.assert_called_once()

    def test_build_model_node_receives_correct_params(self):
        """build() 应将正确的 llm 和 non_thinking_llm 传给 _prepare_agent_model_node"""
        llm = MagicMock()
        llm.model_name = "test-model"

        with (
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._prepare_agent_model_node",
                return_value=MagicMock(),
            ) as mock_model_node,
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph",
                return_value=(MagicMock(), {}),
            ),
        ):
            _builder_with_security().set_llm(llm).build()

            kwargs = mock_model_node.call_args.kwargs
            assert kwargs["llm"] is llm

    def test_build_skill_runtime_registers_backend(self, tmp_path, monkeypatch):
        """skill 的 runtime 匹配已注册类型时，复用沙箱经 resolver.get_or_create_backend 获取（路由名 {runtime}_{skill}）。"""
        monkeypatch.chdir(tmp_path)
        skills_root = tmp_path / ".agent" / "skills"
        _write_skill(skills_root, name="my-skill", description="d", body="b", runtime="sandbox")

        llm = MagicMock()
        llm.model_name = "gpt-4o"

        MockBackendCls = MagicMock()
        MockBackendCls.__name__ = "MockBackend"

        with (
            patch("aidev_agent.core.graphs.react.graph.std_make_model_node", return_value=MagicMock()),
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph",
                return_value=(MagicMock(), {}),
            ),
        ):
            mock_resolver_instance = MagicMock()
            mock_resolver_instance._backends = {}
            mock_resolver_instance.runtime_param_description.return_value = "runtime target"

            builder = (
                _builder_with_security()
                .set_llm(llm)
                .set_enable_skills(True)
                .set_enable_runtime_tool(True)
                .set_skill_sources([str(skills_root)])
                .set_runtime_backend_resolver(mock_resolver_instance)
                .register_runtime_type("sandbox", MockBackendCls)
            )
            builder.build()

        # runtime_id 由 resolver 内部 compose_runtime_id 幂等推导，调用方只传 runtime_name
        builder._runtime_backend_resolver.get_or_create_backend.assert_called_once_with(
            runtime_name="sandbox_my-skill",
            runtime_cls_name="sandbox",
            construct_params={},
        )

    def test_build_local_skill_runtime_also_uses_get_or_create(self, tmp_path, monkeypatch):
        """runtime=local 的 skill 也统一走 resolver.get_or_create_backend（无独立分支）。"""
        monkeypatch.chdir(tmp_path)
        skills_root = tmp_path / ".agent" / "skills"
        _write_skill(skills_root, name="local-skill", description="d", body="b", runtime="local")

        llm = MagicMock()
        llm.model_name = "gpt-4o"

        with (
            patch("aidev_agent.core.graphs.react.graph.std_make_model_node", return_value=MagicMock()),
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph",
                return_value=(MagicMock(), {}),
            ),
        ):
            mock_resolver_instance = MagicMock()
            mock_resolver_instance._backends = {}
            mock_resolver_instance.runtime_param_description.return_value = "runtime target"

            builder = (
                _builder_with_security()
                .set_llm(llm)
                .set_enable_skills(True)
                .set_enable_runtime_tool(True)
                .set_skill_sources([str(skills_root)])
                .set_runtime_backend_resolver(mock_resolver_instance)
                .enable_runtime_local(True)
            )
            builder.build()

        call = builder._runtime_backend_resolver.get_or_create_backend.call_args
        assert call.kwargs["runtime_name"] == "local_local-skill"
        assert call.kwargs["runtime_cls_name"] == "local"
        # local 不再走独立注册分支
        builder._runtime_backend_resolver.register_runtime.assert_not_called()

    def test_build_skill_unknown_runtime_skipped(self, tmp_path, monkeypatch):
        """skill 声明的 runtime 未注册时应跳过并记录警告"""
        monkeypatch.chdir(tmp_path)
        skills_root = tmp_path / ".agent" / "skills"
        _write_skill(skills_root, name="bad-skill", description="d", body="b", runtime="nonexistent")

        llm = MagicMock()
        llm.model_name = "gpt-4o"

        with (
            patch("aidev_agent.core.graphs.react.graph.std_make_model_node", return_value=MagicMock()),
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph",
                return_value=(MagicMock(), {}),
            ),
            patch("aidev_agent.core.graphs.react.graph.logger") as mock_logger,
        ):
            resolver = MagicMock()
            resolver.runtime_param_description.return_value = "runtime target"
            resolver.have_runtime_cls.side_effect = lambda name: name == "local"
            builder = (
                _builder_with_security()
                .set_llm(llm)
                .set_enable_skills(True)
                .set_enable_runtime_tool(True)
                .set_skill_sources([str(skills_root)])
                .set_runtime_backend_resolver(resolver)
                .enable_runtime_local(True)
            )
            builder.build()

        mock_logger.warning.assert_called()
        warning_msg = str(mock_logger.warning.call_args[0])
        assert "nonexistent" in warning_msg
        assert "bad-skill" in warning_msg

    def test_build_no_local_backend_auto_injected(self, tmp_path, monkeypatch):
        """build() 不应自动向 resolver 注册 local backend"""
        monkeypatch.chdir(tmp_path)
        llm = MagicMock()
        llm.model_name = "gpt-4o"

        with (
            patch("aidev_agent.core.graphs.react.graph.std_make_model_node", return_value=MagicMock()),
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph",
                return_value=(MagicMock(), {}),
            ),
        ):
            resolver = MagicMock()
            resolver._backends = {}
            resolver.runtime_param_description.return_value = "runtime target"
            builder = (
                _builder_with_security()
                .set_llm(llm)
                .set_enable_runtime_tool(True)
                .set_runtime_backend_resolver(resolver)
            )
            builder.build()

        assert builder._runtime_backend_resolver._backends.get("local") is None

    # ----------------------------------------------------------------
    # B (continued). _prepare_agent_tool_node 测试
    # ----------------------------------------------------------------

    @patch("aidev_agent.core.graphs.react.graph.build_tool_node")
    def test_prepare_agent_tool_node_passes_params(self, mock_build_tool_node):
        """_prepare_agent_tool_node 应正确传递参数给 build_tool_node"""
        tools = [calculator, multiplier]
        node_options = ToolNodeSettings(use_timer=False, use_result_limit=True, result_limit_thrd=500)
        mw_wrap = CustomMiddlewareWithWrap()
        mw_awrap = CustomMiddlewareWithAwrap()
        mw_no = CustomMiddlewareNoOverride()

        mock_build_tool_node.return_value = MagicMock()
        builder = _builder_with_security()
        builder._prepare_agent_tool_node(
            tools=tools,
            name="custom_tools",
            tags=["t1"],
            langchain_middleware=[mw_wrap, mw_awrap, mw_no],
            node_options=node_options,
        )

        mock_build_tool_node.assert_called_once()
        kw = mock_build_tool_node.call_args.kwargs
        assert kw["tools"] == tools
        assert kw["name"] == "custom_tools"
        assert kw["node_options"] is node_options
        # mw_no should not appear in wrappers
        assert mw_no not in kw["wrappers"]
        assert mw_no not in kw["async_wrappers"]
        assert mw_wrap.wrap_tool_call in kw["wrappers"]
        assert mw_awrap.awrap_tool_call in kw["async_wrappers"]
        assert mw_awrap.wrap_tool_call not in kw["wrappers"]
        assert mw_wrap.awrap_tool_call not in kw["async_wrappers"]

    def test_prepare_agent_tool_node_returns_none_for_empty_tools(self):
        """tools 为空时 _prepare_agent_tool_node 应返回 None"""
        builder = ReActAgentBuilder()
        middleware = MagicMock()
        middleware.__iter__.side_effect = AssertionError("空工具列表不应装配中间件")
        result = builder._prepare_agent_tool_node(
            tools=[], langchain_middleware=middleware, node_options=ToolNodeSettings()
        )
        assert result is None

    @patch("aidev_agent.core.graphs.react.graph.build_tool_node")
    def test_prepare_agent_tool_node_security_overrides_explicit_options(self, mock_build_tool_node):
        """显式传入 node_options 时，安全字段仍须被 SecuritySettings 覆盖（不被遮蔽）。"""
        mock_build_tool_node.return_value = MagicMock()
        node_options = ToolNodeSettings(use_timer=False, result_limit_thrd=500)
        builder = _builder_with_security()
        builder._security_settings = SecuritySettings(
            enable_tool_redaction=False,
            enable_tool_untrusted_sanitize=False,
            enable_tool_result_limit=False,
        )
        builder._prepare_agent_tool_node(
            tools=[calculator],
            langchain_middleware=[],
            node_options=node_options,
        )
        kw = mock_build_tool_node.call_args.kwargs
        # 安全字段被 security_settings 覆盖（node_options 中的 True 被改写为 False）
        assert kw["node_options"].use_tool_redaction is False
        assert kw["node_options"].use_tool_pollution_sanitize is False
        assert kw["node_options"].use_tool_threat_scan is False
        assert kw["node_options"].use_tool_untrusted_wrap is False
        assert kw["node_options"].use_result_limit is False
        # 非安全字段保留调用方显式值
        assert kw["node_options"].use_timer is False
        assert kw["node_options"].result_limit_thrd == 500

    @patch("aidev_agent.core.graphs.react.graph.build_tool_node")
    def test_prepare_agent_tool_node_defaults_security_when_no_options(self, mock_build_tool_node):
        """未传入 node_options 时，构造的 ToolNodeSettings 安全字段取自 SecuritySettings。"""
        mock_build_tool_node.return_value = MagicMock()
        builder = _builder_with_security()
        builder._security_settings = SecuritySettings(
            enable_tool_redaction=False,
            enable_tool_untrusted_sanitize=False,
            enable_tool_result_limit=False,
        )
        builder._prepare_agent_tool_node(tools=[calculator], langchain_middleware=[], node_options=ToolNodeSettings())
        kw = mock_build_tool_node.call_args.kwargs
        assert kw["node_options"].use_tool_redaction is False
        assert kw["node_options"].use_tool_pollution_sanitize is False
        assert kw["node_options"].use_tool_threat_scan is False
        assert kw["node_options"].use_tool_untrusted_wrap is False
        assert kw["node_options"].use_result_limit is False

    # ----------------------------------------------------------------
    # B (continued). _should_continue 测试
    # ----------------------------------------------------------------

    def test_should_continue_returns_pv_node_when_tool_calls(self):
        msg = AIMessage(content="", tool_calls=[{"id": "1", "name": "calc", "args": {}}])
        assert ReActAgentBuilder._should_continue({"messages": [msg]}) == "pv_node"

    def test_should_continue_returns_end_when_no_tool_calls(self):
        msg = AIMessage(content="done")
        assert ReActAgentBuilder._should_continue({"messages": [msg]}) == "end"

    def test_should_continue_returns_end_for_empty_messages(self):
        assert ReActAgentBuilder._should_continue({"messages": []}) == "end"

    # ----------------------------------------------------------------
    # B (continued). _prepare_store 测试
    # ----------------------------------------------------------------
    # B (continued). _prepare_store 测试
    # ----------------------------------------------------------------

    def test_prepare_store_returns_inmemory_when_none(self):
        builder = ReActAgentBuilder()
        result = builder._prepare_store(store=None, file_store=None)
        assert isinstance(result, InMemoryStore)

    def test_prepare_store_returns_provided_store(self):
        builder = ReActAgentBuilder()
        store = MagicMock()
        result = builder._prepare_store(store=store, file_store=None)
        assert result is store

    # ----------------------------------------------------------------
    # B (continued). _prepare_agent_options 校验测试
    # ----------------------------------------------------------------

    def test_prepare_agent_options_raises_when_runtime_tool_without_resolver(self):
        """enable_runtime_tool=True 但未提供 runtime_backend_resolver 时应抛出 ValueError"""
        builder = ReActAgentBuilder().set_llm(MagicMock(model_name="gpt-4o")).set_enable_runtime_tool(True)
        # runtime_backend_resolver 默认为 None
        with pytest.raises(ValueError, match="runtime_tool 但未提供 runtime_backend_resolver"):
            builder._prepare_agent_options()

    def test_prepare_agent_options_runtime_tool_passes_with_resolver(self):
        """enable_runtime_tool=True 且提供了 runtime_backend_resolver 时应通过校验"""
        resolver = MagicMock()
        builder = (
            ReActAgentBuilder()
            .set_llm(MagicMock(model_name="gpt-4o"))
            .set_bkai_options(AgentExecutorKwargs(security_settings=SecuritySettings()))
            .set_enable_runtime_tool(True)
            .set_runtime_backend_resolver(resolver)
        )
        # 不应抛出异常
        builder._prepare_agent_options()
        assert builder._runtime_backend_resolver is resolver

    def test_prepare_agent_options_raises_without_security_settings(self):
        """未注入 security_settings 时 _prepare_agent_options 应抛出 ValueError（不回落默认）。"""
        builder = ReActAgentBuilder()
        assert builder._security_settings is None
        with pytest.raises(ValueError, match="缺少 security_settings"):
            builder._prepare_agent_options()

    def test_prepare_agent_options_raises_when_knowledge_configured_but_all_llm_none(self):
        """配置了知识库但 knowledge_llm/non_thinking_llm/llm 全为 None 时应触发 has_knowledge 校验。

        build() 入口会对 self._knowledge_llm 做 (knowledge_llm or non_thinking_llm or llm) 回退；
        正常 build 流程下 llm 必非 None，故此校验在 build 中永不触发。
        但回退逻辑若变动（例如改为不回退到 llm），此校验应能兜底拦截。
        因此直接调用 _prepare_agent_options 并保持三者全 None 来覆盖该分支。
        """
        builder = ReActAgentBuilder().set_knowledge_bases([{"id": "kb1"}])
        # 显式保持三者全 None（模拟回退逻辑变动后可能出现的场景）
        assert builder._knowledge_llm is None
        assert builder._non_thinking_llm is None
        assert builder._llm is None
        with pytest.raises(ValueError, match="knowledge_llm 为空"):
            builder._prepare_agent_options()

    # ----------------------------------------------------------------
    # B (continued). _prepare_agent_pv_node 测试
    # ----------------------------------------------------------------

    def test_prepare_agent_pv_node_returns_callable_without_runtime(self):
        """未启用 runtime_tool 时应返回 pv_node callable（无 PV 支持）"""
        builder = ReActAgentBuilder()
        pv_node = builder._prepare_agent_pv_node()
        assert callable(pv_node)

    def test_prepare_agent_pv_node_paas_sandbox_without_app_code(self):
        """启用 paas_sandbox runtime 但 executor_info 无 app_code 时不应注入 client"""
        builder = (
            ReActAgentBuilder()
            .set_enable_runtime_tool(True)
            .set_runtime_backend_resolver(RuntimeBackendResolver())
            .enable_runtime_paas(True)
        )
        builder._executor_info = {}  # 无 app_code
        pv_node = builder._prepare_agent_pv_node()
        assert callable(pv_node)

    def test_prepare_agent_pv_node_paas_sandbox_with_app_code_and_resource_manager(self):
        """启用 paas_sandbox runtime 且有 app_code + resource_manager 时应注入 client"""
        builder = (
            ReActAgentBuilder()
            .set_enable_runtime_tool(True)
            .set_runtime_backend_resolver(RuntimeBackendResolver())
            .enable_runtime_paas(True)
        )
        builder._executor_info = {"app_code": "test-app"}
        resource_manager = MagicMock()
        expected_client = MagicMock()
        resource_manager.get_paas_sbx_client.return_value = expected_client
        builder._resource_manager = resource_manager

        with patch("aidev_agent.core.graphs.react.graph.make_pv_node") as mock_make_pv_node:
            mock_make_pv_node.return_value = MagicMock()
            builder._prepare_agent_pv_node()
            mock_make_pv_node.assert_called_once()
            call_kwargs = mock_make_pv_node.call_args.kwargs
            assert call_kwargs["client"] is expected_client
            assert call_kwargs["app_code"] == "test-app"
            assert call_kwargs["resource_manager"] is resource_manager

    def test_prepare_agent_pv_node_paas_sandbox_with_app_code_but_no_resource_manager(self):
        """启用 paas_sandbox runtime 有 app_code 但无 resource_manager 时 client 应为 None"""
        builder = (
            ReActAgentBuilder()
            .set_enable_runtime_tool(True)
            .set_runtime_backend_resolver(RuntimeBackendResolver())
            .enable_runtime_paas(True)
        )
        builder._executor_info = {"app_code": "test-app"}
        # _resource_manager 默认为 None
        with patch("aidev_agent.core.graphs.react.graph.make_pv_node") as mock_make_pv_node:
            mock_make_pv_node.return_value = MagicMock()
            builder._prepare_agent_pv_node()
            call_kwargs = mock_make_pv_node.call_args.kwargs
            assert call_kwargs["client"] is None

    # ----------------------------------------------------------------
    # B (continued). _prepare_a2a 测试
    # ----------------------------------------------------------------

    def test_prepare_a2a_skips_when_no_backend_types(self):
        """_a2a_backend_types 为空时应直接返回，不创建 resolver"""
        builder = ReActAgentBuilder()
        builder._prepare_a2a()
        assert builder._a2a_resolver is None

    def test_prepare_a2a_creates_resolver_with_local_backend(self):
        """启用 local backend 时应创建 resolver 并注册 local 类型"""
        builder = ReActAgentBuilder().enable_a2a_backend_local(True)
        builder._prepare_a2a()
        assert builder._a2a_resolver is not None
        # 验证 local backend 已注册
        assert "local" in builder._a2a_backend_types

    def test_prepare_a2a_creates_resolver_with_bkai_backend(self):
        """启用 bkai backend 时应创建 resolver 并注册 bkai 类型"""
        builder = ReActAgentBuilder().enable_a2a_backend_bkai(True)
        builder._prepare_a2a()
        assert builder._a2a_resolver is not None
        assert "bkai" in builder._a2a_backend_types

    def test_prepare_a2a_creates_resolver_with_multiple_backends(self):
        """同时启用 local + bkai 时应注册两种后端类型"""
        builder = ReActAgentBuilder().enable_a2a_backend_local(True).enable_a2a_backend_bkai(True)
        builder._prepare_a2a()
        assert builder._a2a_resolver is not None
        assert {"local", "bkai"}.issubset(set(builder._a2a_backend_types))

    def test_build_calls_prepare_a2a_when_enable_a2a_tool(self):
        """build() 在 enable_a2a_tool=True 时应调用 _prepare_a2a"""
        llm = MagicMock()
        llm.model_name = "gpt-4o"
        builder = (
            _builder_with_security()
            .set_llm(llm)
            .enable_a2a_tool(True)
            .enable_a2a_backend_local(True)
            .set_enable_runtime_tool(True)
            .set_runtime_backend_resolver(MagicMock())
            .enable_runtime_paas(True)
        )
        with (
            patch("aidev_agent.core.graphs.react.graph.std_make_model_node", return_value=MagicMock()),
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph",
                return_value=(MagicMock(), {}),
            ),
            patch.object(ReActAgentBuilder, "_prepare_a2a", wraps=builder._prepare_a2a) as mock_prepare_a2a,
        ):
            builder.build()
        mock_prepare_a2a.assert_called_once()
        assert builder._a2a_resolver is not None

    def test_build_raises_when_a2a_without_paas_sandbox(self):
        """启用 A2A 但未启用 PaaS 沙箱 runtime 时应抛 ValueError（PV 缺失会崩溃）"""
        llm = MagicMock()
        llm.model_name = "gpt-4o"
        mock_resolver = MagicMock()
        # 仅 local 视为已注册：have_runtime_cls("paas_sandbox") 返回 False，恢复抛错
        mock_resolver.have_runtime_cls.side_effect = lambda name: name == "local"
        builder = (
            ReActAgentBuilder()
            .set_llm(llm)
            .enable_a2a_tool(True)
            .enable_a2a_backend_local(True)
            .set_enable_runtime_tool(True)
            .set_runtime_backend_resolver(mock_resolver)
            .enable_runtime_local(True)  # 仅启用 local，未启用 paas_sandbox
        )
        with pytest.raises(ValueError, match="未启用 PaaS 沙箱 runtime"):
            builder.build()

    def test_build_raises_when_a2a_without_runtime_tool(self):
        """启用 A2A 但未启用 runtime_tool 时应抛 ValueError"""
        llm = MagicMock()
        llm.model_name = "gpt-4o"
        builder = ReActAgentBuilder().set_llm(llm).enable_a2a_tool(True).enable_a2a_backend_local(True)
        with pytest.raises(ValueError, match="未启用 PaaS 沙箱 runtime"):
            builder.build()

    # ----------------------------------------------------------------
    # B (continued). _compute_use_structured_response 测试 (P0)
    # ----------------------------------------------------------------

    def test_compute_use_structured_response_deepseek_agent_type(self):
        """model_context_options.llm_code_agent_type 含 'deepseek' 时应返回 True"""
        builder = ReActAgentBuilder()
        builder._model_context_options = ModelContextSettings(llm_code_agent_type="deepseek_r1")
        assert builder._compute_use_structured_response() is True

    def test_compute_use_structured_response_non_deepseek_agent_type(self):
        """llm_code_agent_type 不含 'deepseek' 时应返回 False"""
        builder = ReActAgentBuilder()
        builder._model_context_options = ModelContextSettings(llm_code_agent_type="openai")
        assert builder._compute_use_structured_response() is False

    def test_compute_use_structured_response_no_model_context_options(self):
        """无 model_context_options 时回退到 is_model_without_function_calling 检查"""
        builder = ReActAgentBuilder()
        # 无 llm_code_agent_type，回退分支：llm 为 None 时回退为 False
        # （is_model_without_function_calling(None) 会 AttributeError，但 build() 入口会校验 llm 非空）
        # 此处用一个普通模型 + 无 extra_tools 触发 and 短路返回 False
        builder._llm = MagicMock(model_name="gpt-4o")
        assert builder._compute_use_structured_response() is False

    # ----------------------------------------------------------------
    # B (continued). _prepare_agent_model_node 测试 (P0)
    # ----------------------------------------------------------------

    def test_prepare_agent_model_node_extracts_model_context_options(self):
        """_prepare_agent_model_node 应从 model_context_options 提取 token_limit/token_margin/compress_thrd"""
        builder = _builder_with_security()
        builder._llm = MagicMock(model_name="gpt-4o")
        builder._model_context_options = ModelContextSettings(
            llm_token_limit=8000,
            token_limit_margin=200,
            tool_output_compress_thrd=3000,
        )
        captured = {}

        def _fake_make_model_node(*, llm, non_thinking_llm, judge_llm, tools, node_options):
            captured["node_options"] = node_options
            return MagicMock()

        llm = MagicMock(model_name="gpt-4o")
        with patch("aidev_agent.core.graphs.react.graph.std_make_model_node", new=_fake_make_model_node):
            builder._prepare_agent_model_node(llm=llm, non_thinking_llm=llm, judge_llm=llm, tools=[])
        node_options: ModelNodeSettings = captured["node_options"]
        assert node_options.token_limit == 8000
        assert node_options.token_margin == 200
        assert node_options.tool_output_compress_thrd == 3000

    def test_prepare_agent_model_node_no_model_context_options_uses_defaults(self):
        """无 model_context_options 时 ModelNodeSettings 应使用默认值"""
        builder = _builder_with_security()
        builder._llm = MagicMock(model_name="gpt-4o")
        captured = {}

        def _fake_make_model_node(*, llm, non_thinking_llm, judge_llm, tools, node_options):
            captured["node_options"] = node_options
            return MagicMock()

        llm = MagicMock(model_name="gpt-4o")
        with patch("aidev_agent.core.graphs.react.graph.std_make_model_node", new=_fake_make_model_node):
            builder._prepare_agent_model_node(llm=llm, non_thinking_llm=llm, judge_llm=llm, tools=[])
        node_options: ModelNodeSettings = captured["node_options"]
        assert node_options.token_limit is None
        # token_margin / tool_output_compress_thrd 有默认值
        assert node_options.token_margin == 100
        assert node_options.tool_output_compress_thrd == 5000

    def test_prepare_agent_model_node_injects_team_prompt_middleware(self):
        """配置了 a2a_specs 和 a2a_resolver 时应注入 TeamPromptMiddleware"""
        builder = _builder_with_security()
        builder._llm = MagicMock(model_name="gpt-4o")
        builder._a2a_specs = [AgentSpec(name="helper", description="d", backend_type="bkai")]
        builder._a2a_resolver = MagicMock()
        captured = {}

        def _fake_make_model_node(*, llm, non_thinking_llm, judge_llm, tools, node_options):
            captured["node_options"] = node_options
            return MagicMock()

        llm = MagicMock(model_name="gpt-4o")
        with patch("aidev_agent.core.graphs.react.graph.std_make_model_node", new=_fake_make_model_node):
            builder._prepare_agent_model_node(llm=llm, non_thinking_llm=llm, judge_llm=llm, tools=[])
        middlewares = captured["node_options"].extra_template_middlewares
        assert any(isinstance(m, TeamPromptMiddleware) for m in middlewares)

    def test_prepare_agent_model_node_no_team_middleware_without_a2a(self):
        """未配置 a2a_specs/a2a_resolver 时不应注入 TeamPromptMiddleware"""
        builder = _builder_with_security()
        builder._llm = MagicMock(model_name="gpt-4o")
        captured = {}

        def _fake_make_model_node(*, llm, non_thinking_llm, judge_llm, tools, node_options):
            captured["node_options"] = node_options
            return MagicMock()

        llm = MagicMock(model_name="gpt-4o")
        with patch("aidev_agent.core.graphs.react.graph.std_make_model_node", new=_fake_make_model_node):
            builder._prepare_agent_model_node(llm=llm, non_thinking_llm=llm, judge_llm=llm, tools=[])
        middlewares = captured["node_options"].extra_template_middlewares
        assert not any(isinstance(m, TeamPromptMiddleware) for m in middlewares)

    # ----------------------------------------------------------------
    # B (continued). _prepare_agent_tools 测试 (P0)
    # ----------------------------------------------------------------

    def test_prepare_agent_tools_injects_task_tools_when_enabled(self):
        """enable_task=True 时应注入 Task 工具"""
        builder = ReActAgentBuilder().enable_task(True)
        with patch(
            "aidev_agent.core.graphs.react.graph.get_task_tools", return_value=[_tool_mock("TaskCreate")]
        ) as mock:
            tools, _builtin, _catalog = builder._prepare_agent_tools(extra_tools=[], langchain_middleware=[])
        assert mock.called
        assert len(tools) >= 1

    def test_prepare_agent_tools_no_task_tools_when_disabled(self):
        """enable_task=False 时不应注入 Task 工具"""
        builder = ReActAgentBuilder()
        builder._enable_task = False
        builder._enable_ask_user_question_tool = False
        with patch("aidev_agent.core.graphs.react.graph.get_task_tools") as mock:
            tools, builtin, catalog = builder._prepare_agent_tools(extra_tools=[], langchain_middleware=[])
        mock.assert_not_called()
        assert tools == [] and builtin == [] and catalog is None

    def test_prepare_agent_tools_injects_a2a_tools_when_specs_and_resolver(self):
        """配置了 a2a_specs 和 a2a_resolver 时应注入 A2A 工具"""
        sentinel_tool = _tool_mock("helper")
        builder = ReActAgentBuilder()
        builder._enable_ask_user_question_tool = False
        builder._a2a_specs = [AgentSpec(name="helper", description="d", backend_type="bkai")]
        builder._a2a_resolver = MagicMock()
        with patch(
            "aidev_agent.core.graphs.react.graph.get_agent_tools",
            return_value=[sentinel_tool],
        ) as mock:
            tools, _builtin, _catalog = builder._prepare_agent_tools(extra_tools=[], langchain_middleware=[])
        mock.assert_called_once_with(builder._a2a_specs, builder._a2a_resolver, citations=builder._citations)
        assert sentinel_tool in tools

    def test_prepare_agent_tools_no_a2a_tools_without_resolver(self):
        """有 a2a_specs 但无 a2a_resolver 时不应注入 A2A 工具"""
        builder = ReActAgentBuilder()
        builder._enable_ask_user_question_tool = False
        builder._a2a_specs = [AgentSpec(name="helper", description="d", backend_type="bkai")]
        # a2a_resolver 默认为 None
        with patch("aidev_agent.core.graphs.react.graph.get_agent_tools") as mock:
            tools, builtin, _catalog = builder._prepare_agent_tools(extra_tools=[], langchain_middleware=[])
        mock.assert_not_called()
        assert tools == [] and builtin == []

    def test_prepare_agent_tools_sets_handle_error_when_ignore_errors(self):
        """ignore_errors=True 时应为所有工具设置 handle_validation_error/handle_tool_error"""
        t1 = _tool_mock("tool_a")
        t2 = _tool_mock("tool_b")
        builder = ReActAgentBuilder()
        ask = graph_module._ask_user_question_tool
        flags = ask.handle_validation_error, ask.handle_tool_error
        tools, _builtin, _catalog = builder._prepare_agent_tools(
            extra_tools=[t1, t2], ignore_errors=True, langchain_middleware=[]
        )
        assert (ask.handle_validation_error, ask.handle_tool_error) == flags
        assert all(t is not ask for t in tools)
        for t in tools:
            assert t.handle_validation_error is True
            assert t.handle_tool_error is True

    def test_prepare_agent_tools_no_handle_error_when_ignore_errors_false(self):
        """ignore_errors=False 时不应修改工具的 handle_error 属性"""
        t1 = _tool_mock("tool_a")
        t1.handle_validation_error = "original"
        t1.handle_tool_error = "original"
        builder = ReActAgentBuilder()
        tools, _builtin, _catalog = builder._prepare_agent_tools(
            extra_tools=[t1], ignore_errors=False, langchain_middleware=[]
        )
        assert tools[0].handle_validation_error == "original"
        assert tools[0].handle_tool_error == "original"

    # ----------------------------------------------------------------
    # P1. _prepare_agent_knowledge_node early return 测试
    # ----------------------------------------------------------------

    def test_prepare_agent_knowledge_node_returns_none_when_disabled(self):
        """enable_knowledge_node=False 时应返回 None"""
        builder = ReActAgentBuilder()
        options = KnowledgeSettings(enable_knowledge_node=False, knowledge_bases=[{"id": "kb1"}])
        result = builder._prepare_agent_knowledge_node(
            knowledge_llm=MagicMock(), knowledge_query_options=options, chat_history=[]
        )
        assert result is None

    def test_prepare_agent_knowledge_node_returns_none_when_no_knowledge(self):
        """enable_knowledge_node=True 但无 knowledge_bases/items 时应返回 None"""
        builder = ReActAgentBuilder()
        options = KnowledgeSettings(enable_knowledge_node=True)
        result = builder._prepare_agent_knowledge_node(
            knowledge_llm=MagicMock(), knowledge_query_options=options, chat_history=[]
        )
        assert result is None

    # ----------------------------------------------------------------
    # P1. set_bkai_options 配置链路测试 (skills / subagent_specs)
    # ----------------------------------------------------------------

    def test_set_bkai_options_skills_chain_enables_skills_and_runtime(self):
        """set_bkai_options 收到 skills 时应启用 skills + runtime_tool + paas_sandbox"""
        rm = MagicMock()
        opts = AgentExecutorKwargs(
            resource_manager=rm,
            skills=[{"skill_name": "demo", "id": 1}],
            runtime_backend_resolver=RuntimeBackendResolver(),
        )
        builder = ReActAgentBuilder().set_bkai_options(opts)
        assert builder._enable_skills is True
        assert builder._enable_runtime_tool is True
        assert "paas_sandbox" in builder._runtime_backend_resolver._backend_cls
        assert builder._runtime_backend_resolver.have_runtime_cls("paas_sandbox")
        # skill_sources 应包含一个 BkAiBackend 实例
        assert len(builder._skill_sources) == 1

    def test_set_bkai_options_subagent_specs_chain_enables_a2a_team_task(self):
        """set_bkai_options 收到 subagent_specs 时应启用 a2a_tool/team/task 并注册后端"""
        specs = [AgentSpec(name="helper", description="d", backend_type="bkai")]
        opts = AgentExecutorKwargs(subagent_specs=specs, runtime_backend_resolver=RuntimeBackendResolver())
        builder = ReActAgentBuilder().set_bkai_options(opts)
        assert builder._enable_a2a_tool is True
        assert builder._enable_team is True
        assert builder._enable_task is True
        assert {"local", "bkai"}.issubset(set(builder._a2a_backend_types))
        assert builder._a2a_specs == specs

    # ----------------------------------------------------------------
    # P2. setter enable=False 分支合并测试
    # ----------------------------------------------------------------

    def test_setters_disable_branches(self):
        """合并覆盖各 setter 的 enable=False 分支"""
        builder = (
            ReActAgentBuilder()
            .enable_team(True)
            .enable_team(False)
            .set_team_config({"k": "v"})
            .enable_task(True)
            .enable_task(False)
            .enable_a2a_backend_local(True)
            .enable_a2a_backend_local(False)
            .enable_a2a_backend_bkai(True)
            .enable_a2a_backend_bkai(False)
        )
        assert builder._enable_team is False
        assert builder._enable_task is False
        # enable_team(False) 不会清掉 _enable_task（仅 enable_team(True) 隐式启用）
        assert builder._team_config == {"k": "v"}
        assert "local" not in builder._a2a_backend_types
        assert "bkai" not in builder._a2a_backend_types

    # ----------------------------------------------------------------
    # P2. set_bkai_options 各字段赋值合并测试
    # ----------------------------------------------------------------

    def test_set_bkai_options_maps_all_fields(self):
        """合并覆盖 set_bkai_options 中未单独测试的字段赋值"""
        non_thinking_llm = MagicMock()
        fast_llm = MagicMock()
        chat_history = [HumanMessage(content="hi")]
        file_store = MagicMock()
        checkpointer = MemorySaver()
        executor_info = {"user": "admin"}
        model_ctx = ModelContextSettings(llm_token_limit=12345)
        opts = AgentExecutorKwargs(
            non_thinking_llm=non_thinking_llm,
            fast_llm=fast_llm,
            chat_history=chat_history,
            support_vision=True,
            file_store=file_store,
            checkpointer=checkpointer,
            executor_info=executor_info,
            model_context_options=model_ctx,
        )
        builder = ReActAgentBuilder().set_bkai_options(opts)
        assert builder._non_thinking_llm is non_thinking_llm
        assert builder._fast_llm is fast_llm
        assert builder._chat_history == chat_history
        assert builder._support_vision is True
        assert builder._file_store is file_store
        assert builder._checkpointer is checkpointer
        assert builder._executor_info == executor_info
        assert builder._model_context_options is model_ctx

    # ----------------------------------------------------------------
    # P2. _prepare_skills 的 paas_sandbox + resource_manager 分支
    # ----------------------------------------------------------------

    @pytest.mark.parametrize("activate_first", [True, False])
    def test_paas_skill_detail_loaded_on_first_use(self, activate_first):
        rm = MagicMock()
        rm.retrieve_skill.return_value = {"skill_markdown": "instructions", "sandbox": {"image": "release-image"}}
        skills = [
            {"id": n, "skill_name": f"skill-{n}", "description": "test", "version": "1", "discovery": {}}
            for n in (1, 2)
        ]
        resolver = RuntimeBackendResolver()
        builder = ReActAgentBuilder().set_runtime_backend_resolver(resolver).enable_runtime_paas(True)
        builder.set_skill_sources([BkAiBackend(rm, skills)])
        builder._resource_manager = rm
        builder._prepare_skills()
        rm.retrieve_skill.assert_not_called()
        assert "paas_sandbox_skill-1" in resolver.runtime_param_description()
        if activate_first:
            assert builder._skill_registry.activate_skill("skill-1")["instructions"] == "instructions"
        backend = resolver.resolve_backend("paas_sandbox_skill-1")
        assert backend._snapshot == "release-image"
        assert resolver.resolve_backend("paas_sandbox_skill-1") is backend
        rm.retrieve_skill.assert_called_once_with(skill_id="1", version="1")

    @pytest.mark.parametrize("fail_first", [False, True])
    def test_activation_and_runtime_share_inflight_detail(self, monkeypatch, fail_first):
        started, joined, release = Event(), Event(), Event()

        class ObservedFuture(Future):
            def result(self, timeout=None):
                joined.set()
                return super().result(timeout=5)

        monkeypatch.setattr("aidev_agent.core.tools.skill.provider.Future", ObservedFuture)
        rm = MagicMock()
        payload = {"skill_markdown": "body", "sandbox": {"image": "release-image"}}

        def fetch(**kwargs):
            started.set()
            assert release.wait(5)
            if fail_first:
                raise RuntimeError("detail unavailable")
            return payload

        rm.retrieve_skill.side_effect = fetch
        resolver = RuntimeBackendResolver()
        builder = ReActAgentBuilder().set_runtime_backend_resolver(resolver).enable_runtime_paas(True)
        builder.set_skill_sources(
            [BkAiBackend(rm, [{"id": 15, "skill_name": "abc", "description": "d", "discovery": {}}])]
        )
        builder._resource_manager = rm
        builder._prepare_skills()
        with ThreadPoolExecutor(2) as pool:
            activation = pool.submit(builder._skill_registry.activate_skill, "abc")
            assert started.wait(5)
            runtime = pool.submit(resolver.resolve_backend, "paas_sandbox_abc")
            try:
                assert joined.wait(5)
            finally:
                release.set()
            assert activation.result()["instructions"] == ("" if fail_first else "body")
            if fail_first:
                with pytest.raises(RuntimeError, match="detail unavailable"):
                    runtime.result()
            else:
                assert runtime.result()._snapshot == "release-image"
        assert rm.retrieve_skill.call_count == 1
        rm.retrieve_skill.side_effect = None
        rm.retrieve_skill.return_value = payload
        assert resolver.resolve_backend("paas_sandbox_abc")._snapshot == "release-image"
        assert builder._skill_registry.activate_skill("abc")["instructions"] == "body"
        assert rm.retrieve_skill.call_count == (2 if fail_first else 1)

    def test_prepare_skills_paas_sandbox_with_resource_manager(self, tmp_path, monkeypatch):
        """paas_sandbox runtime skill + resource_manager 时应注入 client 到 construct_params"""
        monkeypatch.chdir(tmp_path)
        skills_root = tmp_path / ".agent" / "skills"
        _write_skill(skills_root, name="paas-skill", description="d", body="b", runtime="paas_sandbox")

        rm = MagicMock()
        expected_client = MagicMock()
        rm.get_paas_sbx_client.return_value = expected_client

        mock_resolver = MagicMock()
        builder = (
            ReActAgentBuilder()
            .set_llm(MagicMock(model_name="gpt-4o"))
            .set_enable_skills(True)
            .set_skill_sources([str(skills_root)])
            .set_enable_runtime_tool(True)
            .set_runtime_backend_resolver(mock_resolver)
            .enable_runtime_paas(True)
        )
        builder._resource_manager = rm

        builder._prepare_skills()

        # paas_sandbox（非 local）走 get_or_create_backend，construct_params 注入 client
        call = builder._runtime_backend_resolver.get_or_create_backend.call_args
        assert call is not None
        assert call.kwargs.get("runtime_name") == "paas_sandbox_paas-skill"
        assert call.kwargs.get("runtime_cls_name") == "paas_sandbox"
        params = call.kwargs.get("construct_params") or {}
        assert params.get("client") is expected_client
        rm.get_paas_sbx_client.assert_called_once()

    def test_prepare_skills_local_without_sandbox_stays_filesystem_backend(self, tmp_path, monkeypatch):
        """local skill 且未要求沙箱时，注册/构造纯同进程 FilesystemBackend。"""
        monkeypatch.chdir(tmp_path)
        skills_root = tmp_path / ".agent" / "skills"
        _write_skill(skills_root, name="local-skill", description="d", body="b", runtime="local")

        mock_resolver = MagicMock()
        mock_resolver.have_runtime_cls.side_effect = lambda name: name == "local"
        builder = (
            ReActAgentBuilder()
            .set_llm(MagicMock(model_name="gpt-4o"))
            .set_enable_skills(True)
            .set_skill_sources([str(skills_root)])
            .set_enable_runtime_tool(True)
            .set_runtime_backend_resolver(mock_resolver)
            .enable_runtime_local(True)
        )
        builder._security_settings = SecuritySettings()

        builder._prepare_skills()

        call = mock_resolver.get_or_create_backend.call_args
        assert call.kwargs.get("runtime_name") == "local_local-skill"
        assert call.kwargs.get("runtime_cls_name") == "local"
        params = call.kwargs.get("construct_params") or {}
        assert "sandbox_policy" not in params

    def test_prepare_skills_local_with_sandbox_policy_routes_to_bubblewrap_backend(self, tmp_path, monkeypatch):
        """local skill 且平台下发 sandbox_policy 时，改注册/构造 bubblewrap 运行时。"""
        monkeypatch.chdir(tmp_path)
        skills_root = tmp_path / ".agent" / "skills"
        _write_skill(skills_root, name="local-skill", description="d", body="b", runtime="local")

        # 路由断言与运行环境无关：显式令 bwrap 探测为可用。
        monkeypatch.setattr(BubblewrapFilesystemBackend, "is_available", lambda self: True)

        mock_resolver = MagicMock()
        mock_resolver.have_runtime_cls.side_effect = lambda name: name == "local"
        builder = (
            ReActAgentBuilder()
            .set_llm(MagicMock(model_name="gpt-4o"))
            .set_enable_skills(True)
            .set_skill_sources([str(skills_root)])
            .set_enable_runtime_tool(True)
            .set_runtime_backend_resolver(mock_resolver)
            .enable_runtime_local(True)
        )
        policy = SandboxPolicy(mode="readonly", allow_network=True)
        builder._security_settings = SecuritySettings(sandbox_policy=policy)

        builder._prepare_skills()

        # 新类型名注册到 resolver
        assert any(
            c.args[:2] == ("bubblewrap", BubblewrapFilesystemBackend)
            for c in mock_resolver.register_runtime_cls.call_args_list
        )
        call = mock_resolver.get_or_create_backend.call_args
        assert call.kwargs.get("runtime_name") == "bubblewrap_local-skill"
        assert call.kwargs.get("runtime_cls_name") == "bubblewrap"
        params = call.kwargs.get("construct_params") or {}
        # 受管 Skill 显式启用虚拟路径，其余 bwrap 项由后端构造默认值补足
        assert params["virtual_mode"] is True
        assert params.get("sandbox_policy") is policy
        assert "bwrap_path" not in params
        assert "bwrap_allow_network" not in params
        assert "bwrap_enabled" not in params

    def test_prepare_skills_local_bwrap_unavailable_rejects(self, tmp_path, monkeypatch):
        """无法满足隔离要求时，不得注册同进程后端。"""
        monkeypatch.chdir(tmp_path)
        skills_root = tmp_path / ".agent" / "skills"
        _write_skill(skills_root, name="local-skill", description="d", body="b", runtime="local")

        # bwrap 不可用（缺二进制 / user namespace 被禁）
        monkeypatch.setattr(BubblewrapFilesystemBackend, "is_available", lambda self: False)

        mock_resolver = MagicMock()
        mock_resolver.have_runtime_cls.side_effect = lambda name: name == "local"
        builder = (
            ReActAgentBuilder()
            .set_llm(MagicMock(model_name="gpt-4o"))
            .set_enable_skills(True)
            .set_skill_sources([str(skills_root)])
            .set_enable_runtime_tool(True)
            .set_runtime_backend_resolver(mock_resolver)
            .enable_runtime_local(True)
        )
        builder._security_settings = SecuritySettings(sandbox_policy=SandboxPolicy(mode="readonly"))

        with pytest.raises(RuntimeError, match="隔离不可用"):
            builder._prepare_skills()
        mock_resolver.get_or_create_backend.assert_not_called()

    # ----------------------------------------------------------------
    # P2. _prepare_state_schema 用户自定义 schema 分支
    # ----------------------------------------------------------------

    def test_prepare_state_schema_appends_user_schema(self):
        """用户设置 _state_schema 时应被追加到 schemas 列表"""
        builder = ReActAgentBuilder()

        class CustomState(TypedDict):
            foo: str

        builder.set_state_schema(CustomState)
        # 默认不启用 task/team/a2a,只应有 DefaultState + 用户 schema
        schema = builder._prepare_state_schema(None)
        assert schema is not None
        # 验证 _state_schema 被加入(通过 _resolve_task_state_schema 合并后返回)
        # 简单断言:返回值有 foo 字段(说明 CustomState 被合并)
        hints = get_type_hints(schema)
        assert "foo" in hints

    def test_state_schema_has_no_ask_user_question_answers(self):
        """D-12：DefaultState 及合并后的 state schema 不应含 ask_user_question_answers。

        UserQuestionStrategy 下放后（工具本体直调 interrupt），state key
        ``ask_user_question_answers`` 已删除，react graph state schema 一并清理。
        """
        assert "ask_user_question_answers" not in get_type_hints(DefaultState)
        builder = ReActAgentBuilder()
        schema = builder._prepare_state_schema(None)
        assert "ask_user_question_answers" not in get_type_hints(schema)

    # ----------------------------------------------------------------
    # P2. _build_graph 真实构造图(覆盖 knowledge_node 路径)
    # ----------------------------------------------------------------

    def test_build_graph_constructs_knowledge_node_path(self):
        """_build_graph 在传入 knowledge_node 时应真实构造 knowledge 节点和边。

        不 mock _build_graph,验证 1034/1042-1043 行被覆盖。
        """
        builder = ReActAgentBuilder()

        # 构造一个最小的真实 graph:无工具,有 knowledge_node
        knowledge_node = MagicMock()
        model_node = MagicMock()
        result_graph, cfg = builder._build_graph(
            state_schema=DefaultState,
            callbacks=[],
            debug=False,
            checkpointer=MemorySaver(),
            store=None,
            interrupt_before=None,
            interrupt_after=None,
            name="test-graph",
            cache=None,
            knowledge_node=knowledge_node,
            model_node=model_node,
            tool_node=None,
            pv_node=MagicMock(),
            tools=None,
        )
        assert result_graph is not None
        assert cfg["configurable"]["debug"] is False
        assert cfg["recursion_limit"] == 1000

    # ----------------------------------------------------------------
    # B (continued). set_bkai_options 测试 (M1)
    # ----------------------------------------------------------------

    def test_set_bkai_options_maps_fields(self):
        """set_bkai_options 应将 AgentExecutorKwargs 字段映射到 builder 内部状态"""
        llm = MagicMock()
        knowledge_llm = MagicMock()
        cb = [MagicMock()]
        opts = AgentExecutorKwargs(
            llm=llm,
            knowledge_llm=knowledge_llm,
            callbacks=cb,
        )
        builder = ReActAgentBuilder()
        result = builder.set_bkai_options(opts)
        assert builder._llm is llm
        assert builder._knowledge_llm is knowledge_llm
        assert builder._callbacks == cb
        assert result is builder

    def test_set_bkai_options_non_thinking_llm_basechatmodel(self):
        """non_thinking_llm 为 BaseChatModel 时应直接赋值"""
        mock_llm = MagicMock(spec=BaseChatModel)
        # Use a real MagicMock without spec for llm to avoid Pydantic serialization issues
        opts = AgentExecutorKwargs(llm=MagicMock(), non_thinking_llm=mock_llm)
        builder = ReActAgentBuilder()
        # Patch model_dump to avoid serialization errors with MagicMock
        with patch.object(opts, "model_dump", return_value={"llm": True, "non_thinking_llm": True}):
            builder.set_bkai_options(opts)
        assert builder._non_thinking_llm is mock_llm

    # ----------------------------------------------------------------
    # B (continued). _prepare_checkpointer 测试 (M2)
    # ----------------------------------------------------------------

    def test_prepare_checkpointer_returns_provided(self):
        """传入 BaseCheckpointSaver 时应直接返回"""
        builder = ReActAgentBuilder()
        cp = MemorySaver()
        result = builder._prepare_checkpointer(checkpointer=cp)
        assert result is cp

    def test_prepare_checkpointer_returns_memory_saver_when_none(self):
        """传入 None 时应返回 MemorySaver"""
        builder = ReActAgentBuilder()
        result = builder._prepare_checkpointer(checkpointer=None)
        assert isinstance(result, MemorySaver)

    # ----------------------------------------------------------------
    # B (continued). _extract_paas_params 测试 (M3)
    # ----------------------------------------------------------------

    def test_extract_paas_params_from_skill_and_config(self, monkeypatch):
        """_extract_paas_params 应从 skill metadata 与 config 中提取参数"""
        monkeypatch.delenv("SANDBOX_BP_ACCESS_TOKEN", raising=False)
        monkeypatch.delenv("TENANT_ID", raising=False)
        skill = {
            "metadata": {
                "bkai_paas_sandbox": {
                    "image": "snap1",
                    "envs": {"KEY": "VAL"},
                }
            }
        }
        config = {"access_token": "token123", "executor": "admin", "tenant_id": "tenant-x"}

        result = _extract_paas_params(skill=skill, config=config)
        assert result["app_code"] == settings.APP_CODE
        assert result["bk_username"] == "admin"
        assert result["snapshot"] == "snap1"
        assert result["snapshot_entrypoint"] == []
        assert result["env_vars"] == {
            "KEY": "VAL",
            "ACCESS_TOKEN": "token123",
            "BKAI_USERNAME": "admin",
            "TENANT_ID": "tenant-x",
        }

    def test_extract_paas_params_defaults(self, monkeypatch):
        """skill=None 且 config 为空时应返回带 settings.APP_CODE 的默认值"""
        monkeypatch.delenv("SANDBOX_BP_ACCESS_TOKEN", raising=False)
        monkeypatch.delenv("BKAI_USERNAME", raising=False)
        monkeypatch.delenv("TENANT_ID", raising=False)

        result = _extract_paas_params(skill=None, config={})
        assert result["app_code"] == settings.APP_CODE
        assert result["bk_username"] is None
        assert result["snapshot"] == ""
        assert result["snapshot_entrypoint"] == []
        assert result["env_vars"] == {"ACCESS_TOKEN": "", "BKAI_USERNAME": "", "TENANT_ID": ""}

    def test_extract_paas_params_access_token_from_env(self, monkeypatch):
        """config 未提供 access_token 时应从环境变量 SANDBOX_BP_ACCESS_TOKEN 读取"""
        monkeypatch.setenv("SANDBOX_BP_ACCESS_TOKEN", "env-token")

        result = _extract_paas_params(skill=None, config={})
        assert result["env_vars"]["ACCESS_TOKEN"] == "env-token"

    def test_extract_paas_params_bkai_username_from_executor(self, monkeypatch):
        """沙箱环境变量应注入明文 BKAI_USERNAME，优先使用 executor。"""
        monkeypatch.setenv("BKAI_USERNAME", "env-user")

        result = _extract_paas_params(skill=None, config={"executor": "admin"})
        assert result["env_vars"]["BKAI_USERNAME"] == "admin"

    def test_extract_paas_params_tenant_id_from_executor_info(self, monkeypatch):
        """沙箱环境变量应注入 TENANT_ID，优先使用 executor_info 中的 tenant_id。"""
        monkeypatch.setenv("TENANT_ID", "env-tenant")

        result = _extract_paas_params(skill=None, config={"tenant_id": "tenant-x"})
        assert result["env_vars"]["TENANT_ID"] == "tenant-x"

    def test_extract_paas_params_tenant_id_from_env(self, monkeypatch):
        """config 未提供 tenant_id 时应回退到环境变量 TENANT_ID。"""
        monkeypatch.setenv("TENANT_ID", "env-tenant")

        result = _extract_paas_params(skill=None, config={})
        assert result["env_vars"]["TENANT_ID"] == "env-tenant"

    def test_extract_paas_params_tenant_id_empty_when_unresolved(self, monkeypatch):
        """单租户/解析不到租户时 TENANT_ID 为空串（与 ACCESS_TOKEN/BKAI_USERNAME 一致）。"""
        monkeypatch.delenv("TENANT_ID", raising=False)

        result = _extract_paas_params(skill=None, config={"executor": "admin"})
        assert result["env_vars"]["TENANT_ID"] == ""

    @pytest.mark.parametrize("placeholder", [None, ""])
    def test_extract_paas_params_host_env_allowlist(self, monkeypatch, placeholder):
        monkeypatch.setattr(settings, "SBX_PAAS_ENV_ALLOWLIST", frozenset({"REGION", "URL", "UNUSED"}))
        monkeypatch.setenv("REGION", "zone-a")
        monkeypatch.setenv("REGION_KEY", "blocked")
        monkeypatch.setenv("URL", "host-url")
        monkeypatch.setenv("UNUSED", "not-requested")
        monkeypatch.delenv("SANDBOX_BP_ACCESS_TOKEN", raising=False)
        envs = {"REGION": placeholder, "REGION_KEY": placeholder, "URL": "literal"}
        sandbox = {"envs": envs, "envs_mask": ["REGION", "REGION_KEY"], "SBX_PAAS_ENV_ALLOWLIST": ["REGION_KEY"]}
        skill = {"metadata": {"bkai_paas_sandbox": sandbox}}

        result = _extract_paas_params(skill, {"SBX_PAAS_ENV_ALLOWLIST": ["REGION_KEY"]})

        assert result["env_vars"]["REGION"] == "zone-a"
        assert result["env_vars"].get("REGION_KEY") == placeholder
        assert result["env_vars"]["URL"] == "literal"
        assert "UNUSED" not in result["env_vars"]
        assert result["extra_sensitive_values"] == ["zone-a"]
        assert envs["REGION"] == placeholder

    def test_extract_paas_params_does_not_mutate_skill_metadata(self, monkeypatch):
        """``env_vars`` 须为 metadata 的副本，避免请求级凭证/租户写回 metadata 造成跨请求残留。"""
        monkeypatch.delenv("SANDBOX_BP_ACCESS_TOKEN", raising=False)
        monkeypatch.setattr(settings, "SBX_PAAS_ENV_ALLOWLIST", frozenset())
        monkeypatch.setenv("FROM_ENV", "env-value")
        skill = {
            "metadata": {
                "bkai_paas_sandbox": {
                    "image": "snap1",
                    "envs": {"KEY": "VAL", "FROM_ENV": None},
                }
            }
        }
        original_envs = skill["metadata"]["bkai_paas_sandbox"]["envs"]

        result = _extract_paas_params(
            skill=skill, config={"access_token": "tok-a", "executor": "alice", "tenant_id": "tenant-a"}
        )

        assert "FROM_ENV" not in result["env_vars"]
        assert result["env_vars"]["TENANT_ID"] == "tenant-a"
        assert result["env_vars"]["ACCESS_TOKEN"] == "tok-a"
        # metadata 保持原样：不新增凭证键、不擦写 None 标记
        assert original_envs == {"KEY": "VAL", "FROM_ENV": None}
        assert result["env_vars"] is not original_envs

        # 复用同一 skill 处理第二个租户，不得读到上一次的残留
        monkeypatch.delenv("TENANT_ID", raising=False)
        second = _extract_paas_params(skill=skill, config={"executor": "bob"})
        assert second["env_vars"]["TENANT_ID"] == ""
        assert second["env_vars"]["ACCESS_TOKEN"] == ""
        assert second["env_vars"]["BKAI_USERNAME"] == "bob"

    # ----------------------------------------------------------------
    # C. build 返回值测试
    # ----------------------------------------------------------------

    def test_build_returns_graph_and_config(self):
        """build() 应返回 (compiled_graph, RunnableConfig) 元组，graph 上有 .agent 属性"""
        llm = MagicMock()
        llm.model_name = "gpt-4o"

        builder = _builder_with_security().set_llm(llm)
        graph, cfg = builder.build()

        # graph 应是 compiled state graph
        assert hasattr(graph, "invoke") or hasattr(graph, "ainvoke")
        # graph.agent 应该是 AgentStreamAdapter
        assert isinstance(graph.agent, AgentStreamAdapter)
        # cfg 应包含 configurable
        assert "configurable" in cfg
        assert "debug" in cfg["configurable"]

    def test_build_with_callbacks_in_config(self):
        """有 callbacks 时 cfg 应包含 callbacks"""
        llm = MagicMock()
        llm.model_name = "gpt-4o"
        cb = [MagicMock()]
        builder = _builder_with_security().set_llm(llm).set_callbacks(cb)
        graph, cfg = builder.build()
        assert "callbacks" in cfg
        assert cfg["callbacks"] == cb

    def test_build_without_tools_graph_no_react_loop(self):
        """无工具时图应为 START -> model -> END（无 tools 节点）"""
        llm = MagicMock()
        llm.model_name = "gpt-4o"
        builder = _builder_with_security().set_llm(llm).set_enable_ask_user_question_tool(False)
        graph, cfg = builder.build()
        # The compiled graph should not have a 'tools' node
        node_names = set(graph.nodes.keys())
        assert "model" in node_names
        assert "tools" not in node_names

    def test_build_with_tools_graph_has_react_loop(self):
        """有工具时图应包含 tools 节点形成 ReAct 循环"""
        llm = MagicMock()
        llm.model_name = "gpt-4o"
        builder = _builder_with_security().set_llm(llm).set_tools([calculator])
        graph, cfg = builder.build()
        node_names = set(graph.nodes.keys())
        assert "model" in node_names
        assert "tools" in node_names

    def test_build_non_thinking_llm_fallback(self):
        """未设置 non_thinking_llm 时应回退到 _llm"""
        llm = MagicMock()
        llm.model_name = "gpt-4o"

        captured = {}

        def _fake_make_model_node(*, llm, non_thinking_llm, judge_llm, tools, node_options):
            captured["non_thinking_llm"] = non_thinking_llm
            return MagicMock()

        with (
            patch("aidev_agent.core.graphs.react.graph.std_make_model_node", new=_fake_make_model_node),
            patch(
                "aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph",
                return_value=(MagicMock(), {}),
            ),
        ):
            _builder_with_security().set_llm(llm).build()

        assert captured["non_thinking_llm"] is llm

    # ----------------------------------------------------------------
    # D. E2E 测试
    # ----------------------------------------------------------------

    @pytest.mark.skipif(
        not all([settings.APP_CODE, settings.SECRET_KEY]),
        reason="没有配置足够的环境变量,跳过该测试",
    )
    @pytest.mark.slow
    async def test_react_agent_builder_real(self):
        """E2E 测试：使用真实 LLM 调用 ReActAgentBuilder"""
        llm = ChatModel.get_setup_instance()
        builder = ReActAgentBuilder().set_llm(llm).set_tools([calculator])
        graph, cfg = builder.build()

        try:
            result = await graph.ainvoke(
                {"messages": [HumanMessage(content="What is 2 + 3?")]},
                config=cfg,
            )
        except Exception as exc:
            if "403" in str(exc) or "PermissionDenied" in type(exc).__name__:
                pytest.skip(f"LLM credential lacks live model permission: {exc}")
            raise
        assert result is not None
        messages = result.get("messages", [])
        assert len(messages) > 0
        # 最后一条应是 AI 回复
        last_msg = messages[-1]
        assert isinstance(last_msg, AIMessage)
        # 验证 tool 被调用过（中间消息应包含 tool_calls）
        tool_call_msgs = [m for m in messages if isinstance(m, AIMessage) and m.tool_calls]
        assert len(tool_call_msgs) > 0, "Expected at least one tool call in the ReAct loop"


# ============================================================================
# vision_llm 注入与 read_image 条件注册
# ============================================================================


class TestVisionLlm:
    """视觉模型注入与 read_image 工具条件注册。"""

    # ----------------------------------------------------------------
    # 注入层：set_bkai_options / set_vision_llm
    # ----------------------------------------------------------------

    def test_set_bkai_options_maps_vision_llm(self):
        """set_bkai_options 应将 vision_llm 映射到 _vision_llm。"""
        vision_llm = MagicMock()
        builder = ReActAgentBuilder().set_bkai_options(AgentExecutorKwargs(vision_llm=vision_llm))
        assert builder._vision_llm is vision_llm

    def test_set_bkai_options_none_does_not_override(self):
        """未传 vision_llm 时不应覆盖已设置的 _vision_llm。"""
        existing = MagicMock()
        builder = ReActAgentBuilder().set_vision_llm(existing)
        builder.set_bkai_options(AgentExecutorKwargs())
        assert builder._vision_llm is existing

    def test_set_vision_llm_is_chainable_and_resettable(self):
        """set_vision_llm 应支持链式调用与置空。"""
        llm = MagicMock()
        builder = ReActAgentBuilder()
        assert builder.set_vision_llm(llm) is builder
        assert builder._vision_llm is llm
        assert builder.set_vision_llm(None)._vision_llm is None

    # ----------------------------------------------------------------
    # 条件注册层：_prepare_agent_tools
    # ----------------------------------------------------------------

    @staticmethod
    def _build_with_vision(vision_llm):
        """构造启用 runtime 工具 + 指定视觉模型的 builder。"""
        return (
            ReActAgentBuilder()
            .set_llm(MagicMock(model_name="gpt-4o"))
            .set_enable_runtime_tool(True)
            .set_runtime_backend_resolver(MagicMock())
            .set_vision_llm(vision_llm)
        )

    def test_read_image_registered_when_vision_llm_set(self):
        """_vision_llm 非 None 且启用 runtime 时应注册 read_image。"""
        tools, _builtin, _catalog = self._build_with_vision(MagicMock())._prepare_agent_tools(langchain_middleware=())
        assert any(t.name == "read_image" for t in tools)

    def test_read_image_absent_when_vision_llm_none(self):
        """_vision_llm 为 None 时不应注册 read_image。"""
        tools, _builtin, _catalog = self._build_with_vision(None)._prepare_agent_tools(langchain_middleware=())
        assert not any(t.name == "read_image" for t in tools)

    def test_read_image_absent_when_runtime_disabled(self):
        """未启用 runtime 工具时不应注册 read_image。"""
        builder = (
            ReActAgentBuilder()
            .set_llm(MagicMock(model_name="gpt-4o"))
            .set_enable_runtime_tool(False)
            .set_vision_llm(MagicMock())
        )
        tools, _builtin, _catalog = builder._prepare_agent_tools(langchain_middleware=())
        assert not any(t.name == "read_image" for t in tools)

    def test_read_image_built_with_resolver_and_vision_llm(self):
        """注册点应以 (resolver, vision_llm) 调用 make_read_image_tool。"""
        resolver = MagicMock()
        vision_llm = MagicMock()
        sentinel = MagicMock()
        sentinel.name = "read_image"
        builder = (
            ReActAgentBuilder()
            .set_llm(MagicMock(model_name="gpt-4o"))
            .set_enable_runtime_tool(True)
            .set_runtime_backend_resolver(resolver)
            .set_vision_llm(vision_llm)
        )
        with patch("aidev_agent.core.graphs.react.graph.make_read_image_tool", return_value=sentinel) as build_mock:
            tools, _builtin, _catalog = builder._prepare_agent_tools(langchain_middleware=())
        build_mock.assert_called_once_with(resolver, vision_llm)
        assert sentinel in tools


# ============================================================================
# 工具延迟加载：装配接线与线程级闭环（REQ-3 / REQ-5 / REQ-10 / REQ-12）
# ============================================================================


class _NamedTool(BaseTool):
    """带固定名字的测试工具（业务侧 / MCP 侧工具在延迟模式下均属「其余工具」）。"""

    name: str
    description: str = "业务工具"

    def _run(self, **kwargs):  # noqa: ANN003
        return "ok"


def _named_tools(count: int, *, prefix: str) -> list[_NamedTool]:
    return [_NamedTool(name=f"{prefix}_{index}", description=f"{prefix} 描述 {index}") for index in range(count)]


class _RecordingLlm:
    """记录 bind_tools 收到的工具名与每次调用的消息（用于断言注入形态）。"""

    model_name = "gpt-4o"

    def __init__(self, responses):
        self.responses = list(responses)
        self.tool_batches: list[list[str]] = []
        self.message_batches: list[list] = []

    def with_config(self, config):
        return RunnableLambda(self.invoke).with_config(config)

    def bind_tools(self, tools, **kwargs):  # noqa: ANN003
        self.tool_batches.append([t.name for t in tools])

        def _invoke(messages, config=None, **kwargs):  # noqa: ANN001, ANN003
            self.message_batches.append(messages)
            return self.responses.pop(0) if self.responses else AIMessage(content="done")

        return RunnableLambda(_invoke)

    def invoke(self, messages, config=None, **kwargs):  # noqa: ANN001, ANN003
        self.message_batches.append(messages)
        return self.responses.pop(0) if self.responses else AIMessage(content="done")


@contextmanager
def _capture_lazy_catalog():
    """装配期捕获 catalog：包装 ``_prepare_agent_tools`` 返回三元组中的目录。

    ``ReActAgentBuilder`` 不再持有 catalog 字段，它只作为 ``build()`` 内的局部变量存在，
    因此用调用期补丁观测，不向生产对象写任何测试属性。
    """
    original_prepare = ReActAgentBuilder._prepare_agent_tools
    captured: dict = {"catalog": None}

    def capture(*args, **kwargs):
        result = original_prepare(*args, **kwargs)
        captured["catalog"] = result[2]
        return result

    with patch.object(ReActAgentBuilder, "_prepare_agent_tools", autospec=True, side_effect=capture):
        yield captured


# SDK 固定的两个元工具名（模型提示词、审批、日志都依赖它），直接取真源而非手写
META_NAME_PAIR = (DESCRIBE_TOOL_NAME, CALL_TOOL_NAME)


def _directory_names(node_options) -> tuple[str, str]:
    """模型节点实际装配出的目录中间件字段（装配期由 build() 决定，不另行推断）。"""
    directory = next(m for m in node_options.extra_template_middlewares if isinstance(m, ToolDirectoryMiddleware))
    return directory.describe_tool_name, directory.call_tool_name


@contextmanager
def _capture_assembly():
    """装配期捕获插件相关实参：模型节点的 node_options / tools 与 ToolNode。

    - node_options：模型节点实际收到的 ModelNodeSettings（经 std_make_model_node 包装捕获），
      用于断言两条插件中间件是否被注册；
    - tools：交给模型节点的绑定工具列表（延迟加载时即内置 + 元工具）；
    - tool_node：_prepare_agent_tool_node 的返回值，用于断言 ToolNode 注册边界。
    三条都来自真实 build() 调用链，不把模型节点 mock 掉。
    """
    original_prepare = ReActAgentBuilder._prepare_agent_model_node
    original_tool_node = ReActAgentBuilder._prepare_agent_tool_node
    original_make_model_node = graph_module.std_make_model_node
    captured: dict = {}

    def capture(*args, **kwargs):
        captured["tools"] = list(kwargs.get("tools") or [])
        return original_prepare(*args, **kwargs)

    def capture_model_node(*, node_options, **kwargs):
        captured["node_options"] = node_options
        return original_make_model_node(node_options=node_options, **kwargs)

    def capture_tool_node(*args, **kwargs):
        captured["tool_node_options"] = kwargs["node_options"]
        node = original_tool_node(*args, **kwargs)
        captured["tool_node"] = node
        return node

    with (
        patch.object(ReActAgentBuilder, "_prepare_agent_model_node", new=capture),
        patch.object(ReActAgentBuilder, "_prepare_agent_tool_node", new=capture_tool_node),
        patch.object(graph_module, "std_make_model_node", new=capture_model_node),
    ):
        yield captured


@contextmanager
def _capture_meta_tools():
    """包装 graph 模块引用的 ``make_meta_tools``：保持真实工厂语义，同时捕获返回的二元组。

    catalog 不再持有元工具，测试只能从真实装配链取实例（不能按名新建假实例）。
    """
    original_factory = graph_module.make_meta_tools
    captured: dict = {}

    def factory(*args, **kwargs):
        pair = original_factory(*args, **kwargs)
        captured["pair"] = pair
        return pair

    with patch.object(graph_module, "make_meta_tools", side_effect=factory):
        yield captured


def _lazy_middleware_types(node_options):
    """模型节点上挂的插件中间件类型集合（模板管道 + tool 管道）。"""
    middlewares = [*(node_options.extra_template_middlewares or []), *(node_options.extra_tool_middlewares or [])]
    return {type(middleware) for middleware in middlewares}


def _builder_for_lazy(extra_tools):
    """构造与生产等价的最小 builder：不启用内置 ask_user_question，工具数即业务工具数。"""
    builder = _builder_with_security().set_llm(_RecordingLlm([])).set_tools(extra_tools)
    builder._enable_ask_user_question_tool = False
    return builder


def _prepared_tools(builder):
    """装配期定型的工具三元组（与 build() 同参数）：外部 + 内置混排后的全量、内置集合、目录。"""
    return builder._prepare_agent_tools(extra_tools=builder._extra_tools, langchain_middleware=())


def _build_recording_graph(tools, responses, **request_filters):
    llm = _RecordingLlm(responses)
    builder = _builder_with_security().set_llm(llm).set_tools(tools)
    if request_filters:
        builder = builder.set_bkai_options(
            AgentExecutorKwargs(
                security_settings=_DEFAULT_SECURITY,
                execute_kwargs=ExecuteKwargs(**request_filters),
            )
        )
    graph, cfg = builder.build()
    return builder, graph, cfg, llm


def _tool_response(name, arguments, call_id):
    return AIMessage(content="", tool_calls=[{"name": name, "args": arguments, "id": call_id, "type": "tool_call"}])


def _invoke_graph(graph, cfg, thread_id: str, text: str = "你好"):
    config = {**cfg, "configurable": {**cfg.get("configurable", {}), "thread_id": thread_id}}
    return graph.invoke({"messages": [HumanMessage(content=text)]}, config=config)


@pytest.fixture
def lazy_loading_enabled():
    """延迟加载默认关闭：装配类用例显式开启，结束时清理 settings 覆盖。"""
    settings.set("BKAI_TOOL_LAZY_LOADING_ENABLED", True)
    yield
    settings.reset()


@pytest.mark.usefixtures("lazy_loading_enabled")
class TestToolLazyLoadingWiring:
    """装配接线：四种组合下的 ctx.tools 与 system prompt 形态。"""

    def test_builtin_tools_collected_by_identity(self):
        """内置实例在独立列表保持，外部和中间件工具不混入。"""
        builder = _builder_with_security().enable_task(True).set_enable_runtime_tool(True)
        builder._runtime_backend_resolver = MagicMock()
        builder._a2a_specs = [AgentSpec(name="helper", description="d", backend_type="bkai")]
        builder._a2a_resolver = MagicMock()
        business, middleware_tool = _named_tools(2, prefix="biz"), _NamedTool(name="mw_tool")
        knowledge_tool, runtime_tool = _NamedTool(name="knowledge_retrieval"), _NamedTool(name="read_file")
        agent_tool, task_tools = _NamedTool(name="Agent"), _named_tools(4, prefix="Task")
        expected = [ask_user_question, runtime_tool, *task_tools, agent_tool, knowledge_tool]
        with (
            patch.object(graph_module, "make_knowledge_retrieval_tool", return_value=knowledge_tool),
            patch.object(graph_module, "get_client_tools_with_runtime", return_value=[runtime_tool]),
            patch.object(graph_module, "get_agent_tools", return_value=[agent_tool]),
            patch.object(graph_module, "get_task_tools", return_value=task_tools),
        ):
            tools, builtin, catalog = builder._prepare_agent_tools(
                extra_tools=business, langchain_middleware=[CustomMiddlewareWithTools(tools=[middleware_tool])]
            )
        assert [tool.name for tool in builtin] == [tool.name for tool in expected]
        assert len(builtin) == len(expected) and all(actual is original for actual, original in zip(builtin, expected))
        assert tools == [*business, middleware_tool, *builtin]
        assert all(not any(tool is external for external in [*business, middleware_tool]) for tool in builtin)
        assert catalog is None

    def test_over_threshold_binds_builtin_and_meta(self):
        """AC-2 / AC-3：超阈值时绑定内置工具 + 元工具，目录段出现在 system prompt。"""
        with _capture_lazy_catalog() as captured, _capture_assembly() as assembly:
            business = _named_tools(30, prefix="biz")
            _, graph, cfg, llm = _build_recording_graph(business, [AIMessage(content="done")])
        catalog = captured["catalog"]
        assert catalog is not None

        _invoke_graph(graph, cfg, "wiring-over")

        bound = llm.tool_batches[0]
        # 30 个业务工具 + 内置 ask_user_question = 31 > 30，进入延迟模式
        assert bound == ["ask_user_question", "tool_describe", "tool_call"]
        assert _directory_names(assembly["node_options"]) == ("tool_describe", "tool_call")
        assert assembly["tool_node_options"].use_tool_call_proxy is True
        assert catalog.executable("ask_user_question") is None
        assert [t.name for t in catalog.deferred()] == [f"biz_{index}" for index in range(30)]

        system_prompt = llm.message_batches[0][0].content
        assert "# 可延迟加载的工具" in system_prompt
        assert "- biz_0: biz 描述 0" in system_prompt

    def test_catalog_snapshot_excludes_meta_even_after_node_attached(self):
        """装配完成后：catalog 快照不含元工具实例，元工具名不可描述、不可代理，ToolNode 挂在元工具上。"""
        with _capture_lazy_catalog() as captured, _capture_meta_tools() as metas, _capture_assembly() as assembly:
            _, graph, cfg, llm = _build_recording_graph(_named_tools(30, prefix="biz"), [AIMessage(content="done")])
        catalog = captured["catalog"]
        describe_tool, call_tool = metas["pair"]
        meta_ids = {id(describe_tool), id(call_tool)}
        assert meta_ids.isdisjoint({id(tool) for tool in catalog.deferred()})
        assert meta_ids.isdisjoint({id(tool) for tool in catalog.deferred()})
        assert assembly["tools"][-2:] == [describe_tool, call_tool]
        assert [item["name"] for item in catalog.describe([describe_tool.name, call_tool.name])] == [
            describe_tool.name,
            call_tool.name,
        ]
        assert all("error" in item for item in catalog.describe([describe_tool.name, call_tool.name]))
        assert [catalog.executable(describe_tool.name), catalog.executable(call_tool.name)] == [None, None]
        # 元工具与 catalog 都不持有 ToolNode：tool_call 由 ToolNode 在包装链之前解包执行
        assert not hasattr(catalog, "tool_node")
        assert not hasattr(call_tool, "tool_node")
        _invoke_graph(graph, cfg, "snapshot-excludes-meta")

    def test_business_copies_are_remapped_before_catalog_snapshot(self):
        """业务工具与元工具同名：元工具仍是固定名，业务副本按去重规则让名到 Tool001__<原名>。"""
        occupied = ["tool_describe", "tool_call"]
        business = [*_named_tools(30, prefix="biz"), *[_NamedTool(name=name) for name in occupied]]
        with _capture_assembly() as captured, _capture_lazy_catalog() as lazy, _capture_meta_tools() as metas:
            _, graph, cfg, llm = _build_recording_graph(business, [AIMessage(content="done")])
        describe, call = metas["pair"]
        snapshot_names = {tool.name for tool in lazy["catalog"].deferred()}
        assert [describe.name, call.name] == list(META_NAME_PAIR)
        assert snapshot_names.isdisjoint(META_NAME_PAIR)
        # 元工具名是保留名：业务副本不能占用原名
        assert {"Tool001__tool_describe", "Tool001__tool_call"} <= snapshot_names
        assert _directory_names(captured["node_options"]) == META_NAME_PAIR
        _invoke_graph(graph, cfg, "remapped-meta-names")
        bound = llm.tool_batches[0]
        # 重映射后的业务副本仍在快照里、仍是可代理执行的延迟工具；元工具固定名在绑定里各出现一次
        assert bound.count("tool_describe") == 1 and bound.count("tool_call") == 1
        assert bound == ["ask_user_question", "tool_describe", "tool_call"]
        header = llm.message_batches[0][0].content.split("# 可延迟加载的工具")[1].split("\n")[1]
        assert " tool_describe(names=" in header and " tool_call(name=" in header

    def test_meta_tools_join_collected_builtin_not_catalog(self):
        """只有 SDK 元工具进入内置集合，业务冲突副本仍是延迟工具，且元工具不进目录快照。"""
        business = _named_tools(30, prefix="biz") + [_NamedTool(name="tool_call", description="业务 tool_call")]
        with _capture_lazy_catalog() as captured, _capture_meta_tools() as metas, _capture_assembly() as assembly:
            _build_recording_graph(business, [AIMessage(content="done")])
        catalog = captured["catalog"]
        assert catalog is not None
        describe_tool, call_tool = metas["pair"]
        assert {describe_tool.name, call_tool.name} == set(META_NAME_PAIR)
        # 内置集合只由真实 SDK 实例组成：ask_user_question + 两个元工具，业务副本按对象身份排除在外
        builtin = assembly["tools"]
        assert [tool.name for tool in builtin] == ["ask_user_question", *META_NAME_PAIR]
        assert builtin[-2:] == [describe_tool, call_tool] and builtin[0] is graph_module._ask_user_question_tool
        assert id(business[-1]) not in {id(tool) for tool in builtin}
        assert "Tool001__tool_call" in {tool.name for tool in catalog.deferred()}
        assert "tool_call" not in {tool.name for tool in catalog.deferred()}
        assert {id(describe_tool), id(call_tool)}.isdisjoint({id(tool) for tool in catalog.deferred()})

    def test_under_threshold_keeps_full_injection(self):
        """AC-1：阈值以下全量注入、无元工具、无目录段。"""
        business = _named_tools(29, prefix="biz")
        with _capture_assembly() as assembly:
            builder, graph, cfg, llm = _build_recording_graph(business, [AIMessage(content="done")])
        # 未进入延迟模式即不挂代理解包
        assert assembly["tool_node_options"].use_tool_call_proxy is False

        _invoke_graph(graph, cfg, "wiring-under")

        bound = llm.tool_batches[0]
        assert len(bound) == 30  # 29 业务工具 + 内置 ask_user_question = 阈值 30
        assert all(f"biz_{index}" in bound for index in range(29))
        assert not ({"tool_describe", "tool_call", "Tool001__tool_call"} & set(bound))
        assert "# 可延迟加载的工具" not in llm.message_batches[0][0].content

    def test_disabled_switch_keeps_full_injection(self):
        """关闭开关时不注入元工具；通过 settings API 覆盖以免污染后续用例。"""
        settings.set("BKAI_TOOL_LAZY_LOADING_ENABLED", False)
        try:
            business = _named_tools(100, prefix="biz")
            with _capture_lazy_catalog() as captured:
                _, graph, cfg, llm = _build_recording_graph(business, [AIMessage(content="done")])
            assert captured["catalog"] is None
            _invoke_graph(graph, cfg, "wiring-disabled")
            bound = llm.tool_batches[0]
            assert len(bound) == len(business) + 1
            assert not ({"tool_describe", "tool_call", "Tool001__tool_call"} & set(bound))
        finally:
            settings.reset()

    def test_structured_chat_bypasses_lazy_loading(self):
        """AC-14：structured_chat 链路不注册中间件、不加元工具、不注入目录。"""
        llm = MagicMock(model_name="deepseek-r1")
        business = _named_tools(31, prefix="biz")
        builder = ReActAgentBuilder().set_bkai_options(
            AgentExecutorKwargs(
                security_settings=_DEFAULT_SECURITY,
                model_context_options=ModelContextSettings(llm_code_agent_type="deepseek_r1"),
            )
        )
        builder.set_llm(llm).set_tools(business)
        captured: dict = {}

        def _capture_model_node(*, llm, non_thinking_llm, judge_llm, tools, node_options_kwargs=None):
            captured["tools"] = tools
            captured["node_options_kwargs"] = node_options_kwargs
            return MagicMock()

        with (
            patch("aidev_agent.core.graphs.react.graph._ask_user_question_tool", ask_user_question.model_copy()),
            patch.object(ReActAgentBuilder, "_prepare_agent_model_node", side_effect=_capture_model_node),
            patch("aidev_agent.core.graphs.react.graph.ReActAgentBuilder._build_graph", return_value=(MagicMock(), {})),
        ):
            builder.build()
        assert captured["node_options_kwargs"] is None
        assert not ({"tool_describe", "tool_call", "Tool001__tool_call"} & {t.name for t in captured["tools"]})


class TestMetaToolNamesNotForwarded:
    """元工具名不经模型节点转发，目录直接采用 SDK 固定默认值。"""

    def test_model_node_signature_has_no_meta_tool_names(self):
        params = inspect.signature(ReActAgentBuilder._prepare_agent_model_node).parameters
        assert "meta_tool_names" not in params

    def test_no_call_site_passes_meta_tool_names(self):
        source = Path(graph_module.__file__).read_text(encoding="utf-8")
        call_sites = [
            node
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_prepare_agent_model_node"
        ]
        assert call_sites, "扫描未命中调用点，断言会失去意义"
        assert all("meta_tool_names" not in {kw.arg for kw in call.keywords} for call in call_sites)


@pytest.mark.usefixtures("lazy_loading_enabled")
class TestLazyLoadingGate:
    """装配期一次性闸门：False 时不构造目录 / 元工具 / 中间件，True 时形态与既有装配一致。"""

    @pytest.mark.parametrize(
        "scenario, use_structured_response",
        [("structured_chat", True), ("switch_off", False), ("at_threshold", False)],
    )
    def test_gate_returns_none_before_any_plugin_object(self, scenario, use_structured_response):
        threshold = {"structured_chat": 1, "switch_off": 1, "at_threshold": 3}[scenario]
        settings.set("BKAI_TOOL_LAZY_LOADING_THRESHOLD", threshold)
        settings.set("BKAI_TOOL_LAZY_LOADING_ENABLED", scenario != "switch_off")
        try:
            business = _named_tools(3, prefix="biz")
            builder = _builder_for_lazy(business)
            with (
                patch.object(graph_module, "LazyToolCatalog") as catalog_factory,
                patch.object(graph_module, "make_meta_tools") as meta_factory,
            ):
                tools, builtin, catalog = builder._prepare_agent_tools(
                    extra_tools=builder._extra_tools, ignore_errors=use_structured_response, langchain_middleware=()
                )
            catalog_factory.assert_not_called()
            meta_factory.assert_not_called()
            assert catalog is None and builtin == []
            assert len(tools) == 3 and all(actual is expected for actual, expected in zip(tools, business))
        finally:
            settings.reset()

    @pytest.mark.parametrize(
        "count, enabled, structured", [(0, True, False), (30, True, False), (31, False, False), (31, True, True)]
    )
    def test_no_plugin_installed_when_at_threshold(self, count, enabled, structured):
        """整图未启用：目录、元工具、两条中间件都未构造和安装，完整绑定不变。"""
        settings.set("BKAI_TOOL_LAZY_LOADING_ENABLED", enabled)
        builder = _builder_for_lazy(_named_tools(count, prefix="biz"))
        if structured:
            builder._model_context_options = ModelContextSettings(llm_code_agent_type="deepseek_r1")
        try:
            with (
                _capture_lazy_catalog() as lazy,
                _capture_assembly() as assembly,
                patch.object(graph_module, "LazyToolCatalog") as catalog_factory,
                patch.object(graph_module, "make_meta_tools") as meta_factory,
            ):
                graph, cfg = builder.build()
            catalog_factory.assert_not_called()
            meta_factory.assert_not_called()
            assert lazy["catalog"] is None
            assert _lazy_middleware_types(assembly["node_options"]) == set()
            assert [tool.name for tool in assembly["tools"]] == [f"biz_{i}" for i in range(count)]
            node = assembly["tool_node"]
            assert (set(node.tools_by_name) if node else set()) == {f"biz_{i}" for i in range(count)}
            if not structured:
                _invoke_graph(graph, cfg, "gate-off")
                assert "# 可延迟加载的工具" not in builder._llm.message_batches[0][0].content
        finally:
            settings.reset()

    @pytest.mark.parametrize("threshold", [1, 5, 30, 50])
    def test_threshold_counts_after_assembly_filtering(self, threshold):
        """阈值按最终原始工具计数，不计追加的 SDK 元工具。"""
        settings.set("BKAI_TOOL_LAZY_LOADING_THRESHOLD", threshold)
        try:
            at_limit, at_builtin, at_catalog = _prepared_tools(_builder_for_lazy(_named_tools(threshold, prefix="biz")))
            assert len(at_limit) == threshold and at_builtin == [] and at_catalog is None
            over, builtin, catalog = _prepared_tools(_builder_for_lazy(_named_tools(threshold + 1, prefix="biz")))
            assert catalog is not None and len(over) == threshold + 3
            assert [tool.name for tool in builtin] == ["tool_describe", "tool_call"]
            assert [tool.name for tool in catalog.deferred()] == [f"biz_{i}" for i in range(threshold + 1)]
            assert all(tool is expected for tool, expected in zip(over[-2:], builtin))
        finally:
            settings.reset()

    def test_meta_tools_not_counted_toward_threshold(self):
        settings.set("BKAI_TOOL_LAZY_LOADING_THRESHOLD", 3)
        try:
            tools, builtin, catalog = _prepared_tools(_builder_for_lazy(_named_tools(3, prefix="biz")))
            assert len(tools) == 3 and builtin == [] and catalog is None
        finally:
            settings.reset()

    def test_patch_target_observes_graph_plugin_construction(self):
        from aidev_agent.core.tools.tool_lazy_loading.meta_tools import ToolCallTool, ToolDescribeTool

        settings.set("BKAI_TOOL_LAZY_LOADING_THRESHOLD", 2)
        business = _named_tools(3, prefix="biz")
        pair = ToolDescribeTool(), ToolCallTool()
        try:
            with (
                patch.object(graph_module, "LazyToolCatalog", wraps=graph_module.LazyToolCatalog) as catalog_factory,
                patch.object(graph_module, "make_meta_tools", return_value=pair) as meta_factory,
            ):
                tools, builtin, catalog = _prepared_tools(_builder_for_lazy(business))
            meta_factory.assert_called_once_with()
            catalog_factory.assert_called_once()
            assert catalog.deferred() == business
            assert pair[0].catalog is pair[1].catalog is catalog
            assert builtin == list(pair) and tools == [*business, *pair]
        finally:
            settings.reset()

    def test_structured_chat_over_threshold_still_gated_off(self):
        settings.set("BKAI_TOOL_LAZY_LOADING_THRESHOLD", 1)
        try:
            builder = _builder_for_lazy(_named_tools(100, prefix="biz"))
            tools, builtin, catalog = builder._prepare_agent_tools(
                extra_tools=builder._extra_tools, ignore_errors=True, langchain_middleware=()
            )
            assert len(tools) == 100 and builtin == [] and catalog is None
        finally:
            settings.reset()

    def test_disabled_switch_over_threshold_is_gated_off(self):
        settings.set("BKAI_TOOL_LAZY_LOADING_THRESHOLD", 1)
        settings.set("BKAI_TOOL_LAZY_LOADING_ENABLED", False)
        try:
            tools, builtin, catalog = _prepared_tools(_builder_for_lazy(_named_tools(100, prefix="biz")))
            assert len(tools) == 100 and builtin == [] and catalog is None
        finally:
            settings.reset()

    def test_all_builtin_over_threshold_installs_plugins(self):
        """真实 SDK 工具注入全为内置且超阈值，仍安装两条插件并完整绑定。"""
        settings.set("BKAI_TOOL_LAZY_LOADING_THRESHOLD", 2)
        builtin_tools = _named_tools(3, prefix="Task")
        builder = _builder_for_lazy([]).enable_task(True)
        try:
            with (
                _capture_lazy_catalog() as captured,
                _capture_assembly() as assembly,
                patch.object(graph_module, "get_task_tools", return_value=builtin_tools) as task_factory,
            ):
                graph, cfg = builder.build()
            task_factory.assert_called_once()
            catalog = captured["catalog"]
            assert catalog is not None and catalog.deferred() == []
            assert all(catalog.executable(tool.name) is None for tool in builtin_tools)
            assert _lazy_middleware_types(assembly["node_options"]) == {ToolDirectoryMiddleware}
            _invoke_graph(graph, cfg, "all-builtin")
            assert builder._llm.tool_batches[0] == ["Task_0", "Task_1", "Task_2", "tool_describe", "tool_call"]
            assert "# 可延迟加载的工具" in builder._llm.message_batches[0][0].content
            assert "- Task_" not in builder._llm.message_batches[0][0].content
        finally:
            settings.reset()

    def test_settings_change_after_build_does_not_affect_installed_plugins(self):
        """装配后改配置（关开关 + 拉高阈值）不影响已装配图的绑定与目录。"""
        business = _named_tools(30, prefix="biz")
        _, graph, cfg, llm = _build_recording_graph(business, [AIMessage(content="done")])
        settings.set("BKAI_TOOL_LAZY_LOADING_ENABLED", False)
        settings.set("BKAI_TOOL_LAZY_LOADING_THRESHOLD", 1000)
        try:
            _invoke_graph(graph, cfg, "gate-after-build")
        finally:
            settings.reset()
        assert llm.tool_batches[0] == ["ask_user_question", "tool_describe", "tool_call"]
        assert "# 可延迟加载的工具" in llm.message_batches[0][0].content

    def test_settings_change_after_build_keeps_assembly_shape(self):
        """同一场景的结构侧：中间件仍在、bind_tools 只拿到内置 + 两个元工具。"""
        settings.set("BKAI_TOOL_LAZY_LOADING_THRESHOLD", 2)
        try:
            builder = _builder_for_lazy(_named_tools(3, prefix="biz"))
            with _capture_assembly() as assembly:
                builder.build()
            settings.set("BKAI_TOOL_LAZY_LOADING_ENABLED", False)
            settings.set("BKAI_TOOL_LAZY_LOADING_THRESHOLD", 1000)
            assert _lazy_middleware_types(assembly["node_options"]) == {ToolDirectoryMiddleware}
        finally:
            settings.reset()


@pytest.mark.usefixtures("lazy_loading_enabled")
class TestToolFilteringAtAssembly:
    """请求级过滤（deny / allow / depth）在装配期对所有 builder 生效。"""

    @staticmethod
    def _assemble(builder, extra_tools, middleware_tools=()):
        return builder._prepare_agent_tools(
            extra_tools=extra_tools, langchain_middleware=[CustomMiddlewareWithTools(tools=list(middleware_tools))]
        )

    @staticmethod
    def _patch_builtins():
        return patch.multiple(
            "aidev_agent.core.graphs.react.graph",
            get_client_tools_with_runtime=MagicMock(return_value=[_NamedTool(name="read_file", description="runtime")]),
            get_task_tools=MagicMock(return_value=[_NamedTool(name="TaskCreate", description="task")]),
            get_agent_tools=MagicMock(return_value=[_NamedTool(name="Agent"), _NamedTool(name="sendMessages")]),
        )

    def test_deny_allow_depth_cover_all_sources(self):
        """extra / middleware / 内置三类来源同时被 deny；depth 只移除 Agent 工具。"""
        builder = _builder_with_security().enable_task(True).set_enable_runtime_tool(True)
        builder._runtime_backend_resolver = MagicMock()
        builder._a2a_specs = [AgentSpec(name="helper", description="helper", backend_type="bkai")]
        builder._a2a_resolver = MagicMock()
        extra = [_NamedTool(name="biz_a", description="业务"), _NamedTool(name="biz_b", description="业务")]
        middleware_tool = _NamedTool(name="mw_tool", description="中间件")
        request = ExecuteKwargs(tool_deny=["biz_a", "mw_tool", "read_file"], spawn_depth=1, max_spawn_depth=1)
        builder = builder.set_bkai_options(
            AgentExecutorKwargs(security_settings=_DEFAULT_SECURITY, execute_kwargs=request)
        )
        with self._patch_builtins():
            tools, builtin, catalog = self._assemble(builder, extra, [middleware_tool])
        assert [t.name for t in tools] == ["biz_b", "ask_user_question", "TaskCreate"]
        # 内置集合是过滤后的真实实例（按对象身份核对），目录未启用
        assert [t.name for t in builtin] == ["ask_user_question", "TaskCreate"]
        assert builtin[0] is graph_module._ask_user_question_tool
        assert builtin[1] is tools[2]
        assert tools == [extra[1], *builtin] and catalog is None

    def test_allow_keeps_only_declared_names(self):
        """tool_allow 只保留声明名，内置工具同样受约束。"""
        builder = _builder_with_security()
        extra = [_NamedTool(name="biz_a", description="业务"), _NamedTool(name="biz_b", description="业务")]
        builder = builder.set_bkai_options(
            AgentExecutorKwargs(security_settings=_DEFAULT_SECURITY, execute_kwargs=ExecuteKwargs(tool_allow=["biz_b"]))
        )
        tools, builtin, _catalog = self._assemble(builder, extra)
        assert [t.name for t in tools] == ["biz_b"]
        assert builtin == []

    @pytest.mark.parametrize("denied, expected_active", [(0, True), (1, False), (2, False)])
    def test_threshold_counts_after_request_filter(self, denied, expected_active):
        """阈值判定发生在过滤之后：30 个业务工具 + 内置 ask = 31 进入延迟模式，deny 掉 1 个后等于 30 就不进。"""
        business = _named_tools(30, prefix="biz")
        filters = {"tool_deny": [f"biz_{index}" for index in range(denied)]} if denied else {}
        with _capture_lazy_catalog() as captured:
            builder, graph, cfg, llm = _build_recording_graph(business, [AIMessage(content="done")], **filters)
        catalog = captured["catalog"]
        # 阈值以下已不构造 catalog：False 用例连对象都不存在
        assert (catalog is not None) is expected_active
        _invoke_graph(graph, cfg, f"threshold-after-filter-{denied}")
        bound = llm.tool_batches[0]
        assert ("tool_call" in bound) is expected_active
        assert "biz_0" not in bound

    def test_filtered_builtin_disappears_everywhere(self):
        """过滤后的内置集合、原始目录快照与真实绑定/注册一致。"""
        llm = _RecordingLlm([])
        builder = _builder_with_security().set_llm(llm).set_tools(_named_tools(31, prefix="biz"))
        options = AgentExecutorKwargs(
            security_settings=_DEFAULT_SECURITY,
            knowledge_query_options=KnowledgeSettings(enable_agentic_rag_tool=True),
            execute_kwargs=ExecuteKwargs(tool_deny=["knowledge_retrieval"]),
        )
        builder.set_bkai_options(options)
        with (
            _capture_lazy_catalog() as captured,
            _capture_assembly() as assembly,
            _capture_meta_tools() as metas,
            patch.object(
                graph_module, "make_knowledge_retrieval_tool", return_value=_NamedTool(name="knowledge_retrieval")
            ),
        ):
            graph, cfg = builder.build()
        _invoke_graph(graph, cfg, "filtered-builtin")
        catalog = captured["catalog"]
        describe_tool, call_tool = metas["pair"]
        assert [tool.name for tool in assembly["tools"]] == llm.tool_batches[0]
        assert catalog.executable("ask_user_question") is None
        assert _directory_names(assembly["node_options"]) == (describe_tool.name, call_tool.name)
        assert not hasattr(catalog, "tool_node")
        registered = set(assembly["tool_node"].tools_by_name) - {describe_tool.name, call_tool.name}
        assert registered == {"ask_user_question", *(tool.name for tool in catalog.deferred())}
        assert llm.tool_batches[0] == ["ask_user_question", "tool_describe", "tool_call"]
        assert "knowledge_retrieval" not in registered


@pytest.mark.usefixtures("lazy_loading_enabled")
class TestToolLazyLoadingThreadLoop:
    """线程级闭环：目录 → describe → tool_call，重复调用与跨会话隔离。"""

    def test_describe_then_tool_call_then_reuse(self):
        """同一 thread 内 describe → 单工具代理执行，下一请求无需再次 describe。"""
        responses = [
            _tool_response("tool_describe", {"names": ["biz_0"]}, "call_describe"),
            _tool_response("tool_call", {"name": "biz_0", "arguments": {}}, "call_bridge"),
            AIMessage(content="完成"),
            _tool_response("tool_call", {"name": "biz_0", "arguments": {}}, "call_bridge_2"),
            AIMessage(content="再次完成"),
        ]
        _, graph, cfg, llm = _build_recording_graph(_named_tools(31, prefix="biz"), responses)
        first = _invoke_graph(graph, cfg, "loop-thread")
        results = {m.tool_call_id: m for m in first["messages"] if isinstance(m, ToolMessage)}
        assert "biz 描述 0" in results["call_describe"].content
        assert (results["call_bridge"].content, results["call_bridge"].status) == ("ok", "success")
        second = _invoke_graph(graph, cfg, "loop-thread", text="再来一次")
        messages = {m.tool_call_id: m for m in second["messages"] if isinstance(m, ToolMessage)}
        assert (messages["call_bridge_2"].content, messages["call_bridge_2"].status) == ("ok", "success")
        assert llm.tool_batches[0] == llm.tool_batches[3]
        assert llm.message_batches[0][0].content == llm.message_batches[3][0].content

    def test_cross_session_isolation(self):
        """AC-10：另一 session 首请求的 tools 与目录段与前一会话相同，无跨会话残留。"""
        business = _named_tools(31, prefix="biz")
        responses = [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "tool_describe",
                        "args": {"names": ["biz_1"]},
                        "id": "call_describe",
                        "type": "tool_call",
                    }
                ],
            ),
            AIMessage(content="完成"),
            AIMessage(content="另一个会话"),
        ]
        builder, graph, cfg, llm = _build_recording_graph(business, responses)

        _invoke_graph(graph, cfg, "session-a")
        _invoke_graph(graph, cfg, "session-b")

        assert llm.tool_batches[0] == llm.tool_batches[2]
        assert llm.message_batches[0][0].content == llm.message_batches[2][0].content


@pytest.mark.usefixtures("lazy_loading_enabled")
class TestToolLazyLoadingNameCollisions:
    """元工具 / 内置工具的名字冲突与来源识别（review F3 / F4）。"""

    def test_business_tool_named_like_meta_tool_survives(self):
        """业务侧存在 tool_call / tool_describe：副本让名后仍在快照里、仍是可代理执行的延迟工具。"""
        business = _named_tools(30, prefix="biz") + [
            _NamedTool(name="tool_call", description="业务 tool_call"),
            _NamedTool(name="tool_describe", description="业务 tool_describe"),
        ]
        with _capture_assembly() as assembly, _capture_lazy_catalog() as lazy:
            _, graph, cfg, llm = _build_recording_graph(business, [AIMessage(content="done")])

        _invoke_graph(graph, cfg, "collision-thread")

        bound = llm.tool_batches[0]
        assert bound.count("tool_call") == 1 and bound.count("tool_describe") == 1
        assert bound == ["ask_user_question", "tool_describe", "tool_call"]
        assert _directory_names(assembly["node_options"]) == META_NAME_PAIR
        business_names = {tool.name for tool in lazy["catalog"].deferred()}
        assert {"Tool001__tool_call", "Tool001__tool_describe"} <= business_names
        content = llm.message_batches[0][0].content
        assert "- Tool001__tool_call: 业务 tool_call" in content
        assert "- Tool001__tool_describe: 业务 tool_describe" in content

    def test_inactive_path_keeps_tool_names_and_objects(self):
        """开关关闭时重映射不发生：100 个业务工具（含元工具同名）名字与对象身份逐项不变。"""
        settings.set("BKAI_TOOL_LAZY_LOADING_ENABLED", False)
        try:
            business = _named_tools(98, prefix="biz") + [_NamedTool(name="tool_call"), _NamedTool(name="tool_describe")]
            expected = [*[t.name for t in business], "ask_user_question"]
            with _capture_lazy_catalog() as captured, _capture_assembly() as assembly:
                _, graph, cfg, llm = _build_recording_graph(business, [AIMessage(content="done")])
            assert captured["catalog"] is None
            assert [t.name for t in assembly["tools"]] == expected
            assert [id(t) for t in assembly["tools"][: len(business)]] == [id(t) for t in business]
            _invoke_graph(graph, cfg, "inactive-identity")
            assert llm.tool_batches[0] == expected
        finally:
            settings.reset()

    @pytest.mark.parametrize("name", ["tool_call", "tool_describe"])
    def test_conflicting_business_copy_remains_proxy_executable(self, name):
        business = [*_named_tools(30, prefix="biz"), _NamedTool(name=name)]
        response = _tool_response("tool_call", {"name": f"Tool001__{name}", "arguments": {}}, "proxy")
        with _capture_lazy_catalog() as captured:
            _, graph, cfg, llm = _build_recording_graph(business, [response, AIMessage(content="done")])
        result = _invoke_graph(graph, cfg, "business-copy")
        msg = next(m for m in result["messages"] if isinstance(m, ToolMessage) and m.tool_call_id == "proxy")
        assert (msg.name, msg.status, msg.content) == ("tool_call", "success", "ok")
        assert business[-1].name == name
        assert captured["catalog"].executable(f"Tool001__{name}") is not business[-1]
        assert llm.tool_batches[0] == ["ask_user_question", "tool_describe", "tool_call"]

    def test_model_tool_list_reorder_does_not_change_directory_names_or_bridge(self):
        original = ReActAgentBuilder._prepare_agent_model_node

        def rewritten(builder, **kwargs):
            kwargs["tools"].reverse()
            return original(builder, **kwargs)

        response = _tool_response("tool_call", {"name": "biz_0", "arguments": {}}, "proxy")
        with patch.object(ReActAgentBuilder, "_prepare_agent_model_node", new=rewritten):
            _, graph, cfg, llm = _build_recording_graph(
                _named_tools(30, prefix="biz"), [response, AIMessage(content="done")]
            )
        result = _invoke_graph(graph, cfg, "reordered-tools")
        message = next(m for m in result["messages"] if isinstance(m, ToolMessage) and m.tool_call_id == "proxy")
        assert message.status == "success" and message.content == "ok"
        header = llm.message_batches[0][0].content.split("# 可延迟加载的工具")[1].split("\n")[1]
        assert " tool_describe(names=" in header and " tool_call(name=" in header

    @pytest.mark.parametrize("name", ["tool_call", "tool_describe"])
    def test_sdk_builtin_name_conflict_fails_loud(self, name):
        """SDK 内置工具与固定元工具同名时不能改名消解：装配期直接报错，而不是静默丢一个。"""
        sdk = _NamedTool(name=name)
        builder = _builder_with_security().enable_task(True).set_llm(_RecordingLlm([]))
        builder.set_tools(_named_tools(30, prefix="biz"))
        with (
            patch.object(graph_module, "get_task_tools", return_value=[sdk]),
            pytest.raises(ValueError, match=name),
        ):
            builder.build()
        assert sdk.name == name

    def test_original_tools_are_not_mutated(self):
        """重映射只改副本：用户持有的 tool_call 实例名字与 metadata 在 build() 之后不变。"""
        user_tool = _NamedTool(name="tool_call", description="业务 tool_call", metadata={"keep": 1})
        business = [*_named_tools(30, prefix="biz"), user_tool]
        with _capture_lazy_catalog() as captured:
            _build_recording_graph(business, [AIMessage(content="done")])
        assert user_tool.name == "tool_call" and user_tool.metadata == {"keep": 1}
        remapped = next(tool for tool in captured["catalog"].deferred() if tool.name.startswith("Tool001__"))
        assert remapped is not user_tool and remapped.metadata == {"keep": 1}

    def test_business_tool_colliding_with_builtin_yields_name(self):
        """业务工具与内置 ask_user_question 同名：内置保持原名，业务副本改名后进入延迟集合。"""
        business = _named_tools(29, prefix="biz") + [_NamedTool(name="ask_user_question", description="业务版")]
        llm = _RecordingLlm([])
        builder = _builder_with_security().set_llm(llm).set_tools(business)
        with _capture_lazy_catalog() as captured, _capture_assembly() as assembly:
            graph, cfg = builder.build()
        _invoke_graph(graph, cfg, "builtin-collision")

        catalog = captured["catalog"]
        assert catalog is not None
        builtin_names = [t.name for t in assembly["tools"] if t.name not in META_NAME_PAIR]
        deferred_names = [t.name for t in catalog.deferred()]
        ask_user = [name for name in builtin_names + deferred_names if "ask_user_question" in name]
        assert len(ask_user) == 2, ask_user
        renamed = [name for name in ask_user if name != "ask_user_question"]
        # 内置实例按对象身份保留原名，业务副本（改名副本）是延迟工具
        assert builtin_names == ["ask_user_question"]
        assert renamed == ["Tool001__ask_user_question"] and renamed == deferred_names[-1:]
        assert assembly["tools"][0] is graph_module._ask_user_question_tool
        assert [tool.name for tool in assembly["tools"]] == llm.tool_batches[0]
        assert llm.tool_batches[0] == ["ask_user_question", "tool_describe", "tool_call"]
        # 业务工具对象本体名字与 metadata 都不被改写
        assert business[-1].name == "ask_user_question"
        assert "sdk_builtin_tool" not in (business[-1].metadata or {})

    @pytest.mark.parametrize("enabled", [False, True])
    def test_builtin_name_protected_even_without_lazy_plugins(self, enabled):
        settings.set("BKAI_TOOL_LAZY_LOADING_ENABLED", enabled)
        external = _NamedTool(name="ask_user_question", metadata={"origin": "business"})
        try:
            tools, builtin, catalog = _builder_with_security()._prepare_agent_tools(
                extra_tools=[external], langchain_middleware=()
            )
            assert catalog is None
            assert [tool.name for tool in tools] == ["Tool001__ask_user_question", "ask_user_question"]
            assert builtin == [ask_user_question] and builtin[0] is ask_user_question
            assert tools[0] is not external and tools[1] is ask_user_question
            assert external.name == "ask_user_question" and external.metadata == {"origin": "business"}
        finally:
            settings.reset()
