# -*- coding: utf-8 -*-
"""内置提示词开关（enable_builtin_prompt）行为测试。

覆盖两条主路径：
- flag 默认 True：装配产物与 HEAD 存量构造逐字节一致（存量零变化）；
- flag False：四个内置段（角色定义/北京时间/图片渲染/防复述）被剔除，
  场景 NOTES 仅保留注意行（*_NOTES_CORE），其余中间件（历史 system 包装）不受影响。

注：general tool_calling 场景下生产链（代码拼接 \\n\\n）与 tests 内预构建基线模板
存在 Jinja2 trim 语义差异（{%- %} 吞掉模板字面量换行），为既有事实（HEAD 上即如此），
故 general 回归以 HEAD 存量构造产物为基准，private/clarifying 两者一致、任选其一。
"""

from aidev_agent.core.graphs.react import prompts as react_prompts
from aidev_agent.core.nodes.model.context_assembly import ContextAssembly
from aidev_agent.core.nodes.model.prompt_middleware import (
    BeijingTimeMiddleware,
    DecisionSystemMiddleware,
    HistorySystemPromptMiddleware,
    ImageRenderingMiddleware,
    NoSystemInThinkingMiddleware,
    RoleDefinitionMiddleware,
    StructuredChatFormatMiddleware,
)
from aidev_agent.core.nodes.model.pydantic_models import ProcessorContext
from aidev_agent.enums import Decision

from .test_context_processor_template_middleware import DEFAULT_QA_PROMPT_TEMPLATES, _render_prompt_contents

_VARIABLES = {
    "query": "hi",
    "role_prompt": "",
    "rejection_response": "no",
    "beijing_now": "2026-01-01",
    "timestamp": 1735689660,
    "use_general_knowledge_on_miss": False,
    "chat_history": [],
    "agent_scratchpad": [],
    "context_type": "private",
    "context": "kctx",
    "qa_context": "qactx",
}


def _build_pipeline(*, enable_builtin_prompt: bool = True, decision: Decision = Decision.PRIVATE_QA) -> tuple:
    """按 node.py 的装配顺序构建 ContextAssembly，返回 (assembly, processor_context)。"""
    ca = ContextAssembly()
    ca.add_middleware("template", StructuredChatFormatMiddleware(use_structured_response=False))
    ca.add_middleware("template", RoleDefinitionMiddleware(enable_builtin_prompt=enable_builtin_prompt))
    ca.add_middleware(
        "template",
        DecisionSystemMiddleware(enable_query_clarification=True, enable_builtin_prompt=enable_builtin_prompt),
    )
    ca.add_middleware("template", HistorySystemPromptMiddleware())
    ca.add_middleware("template", BeijingTimeMiddleware(enable_builtin_prompt=enable_builtin_prompt))
    ca.add_middleware("template", ImageRenderingMiddleware(enable_builtin_prompt=enable_builtin_prompt))
    ca.add_middleware("template", NoSystemInThinkingMiddleware(enable_builtin_prompt=enable_builtin_prompt))
    ctx = ProcessorContext(state={"decision": decision}, config={}, store=None)
    return ca, ctx


def _build_legacy_pipeline(*, decision: Decision) -> tuple:
    """HEAD 存量构造方式（不带任何 enable_builtin_prompt 参数）作为回归基准。"""
    ca = ContextAssembly()
    ca.add_middleware("template", StructuredChatFormatMiddleware(use_structured_response=False))
    ca.add_middleware("template", RoleDefinitionMiddleware())
    ca.add_middleware("template", DecisionSystemMiddleware(enable_query_clarification=True))
    ca.add_middleware("template", HistorySystemPromptMiddleware())
    ca.add_middleware("template", BeijingTimeMiddleware())
    ca.add_middleware("template", ImageRenderingMiddleware())
    ca.add_middleware("template", NoSystemInThinkingMiddleware())
    ctx = ProcessorContext(state={"decision": decision}, config={}, store=None)
    return ca, ctx


class TestBuiltinPromptDefaultOn:
    """flag 默认 True：装配产物与 HEAD 存量构造逐字节一致（存量零变化）。"""

    def test_private_qa_default_on_matches_head(self):
        got = _build_pipeline(enable_builtin_prompt=True, decision=Decision.PRIVATE_QA)
        legacy = _build_legacy_pipeline(decision=Decision.PRIVATE_QA)
        got_contents = _render_prompt_contents(got[0].get_chat_prompt_template(got[1]), _VARIABLES)
        legacy_contents = _render_prompt_contents(legacy[0].get_chat_prompt_template(legacy[1]), _VARIABLES)
        assert got_contents == legacy_contents

    def test_general_qa_default_on_matches_head(self):
        got = _build_pipeline(enable_builtin_prompt=True, decision=Decision.GENERAL_QA)
        legacy = _build_legacy_pipeline(decision=Decision.GENERAL_QA)
        got_contents = _render_prompt_contents(got[0].get_chat_prompt_template(got[1]), _VARIABLES)
        legacy_contents = _render_prompt_contents(legacy[0].get_chat_prompt_template(legacy[1]), _VARIABLES)
        assert got_contents == legacy_contents

    def test_clarifying_qa_default_on_matches_head(self):
        got = _build_pipeline(enable_builtin_prompt=True, decision=Decision.QUERY_CLARIFICATION)
        legacy = _build_legacy_pipeline(decision=Decision.QUERY_CLARIFICATION)
        got_contents = _render_prompt_contents(got[0].get_chat_prompt_template(got[1]), _VARIABLES)
        legacy_contents = _render_prompt_contents(legacy[0].get_chat_prompt_template(legacy[1]), _VARIABLES)
        assert got_contents == legacy_contents

    def test_private_qa_default_on_matches_baseline_template(self):
        """private 场景下生产链与预构建基线模板本就一致，额外锚定一层。"""
        got = _build_pipeline(enable_builtin_prompt=True, decision=Decision.PRIVATE_QA)
        contents = _render_prompt_contents(got[0].get_chat_prompt_template(got[1]), _VARIABLES)
        baseline = DEFAULT_QA_PROMPT_TEMPLATES["private_qa_prompt_tool_calling"]
        assert contents == _render_prompt_contents(baseline, _VARIABLES)


class TestBuiltinPromptOff:
    """flag=False：四个内置段被剔除，场景 NOTES 仅保留注意行。"""

    def _render_system(self, *, decision: Decision, **extra_variables) -> str:
        got = _build_pipeline(enable_builtin_prompt=False, decision=decision)
        contents = _render_prompt_contents(got[0].get_chat_prompt_template(got[1]), {**_VARIABLES, **extra_variables})
        return contents[0]

    def test_role_definition_skipped_when_off(self):
        system = self._render_system(decision=Decision.GENERAL_QA)
        assert react_prompts.ATOM_ROLE_DEFINITION not in system

    def test_beijing_time_skipped_when_off(self):
        system = self._render_system(decision=Decision.GENERAL_QA)
        assert "2026-01-01" not in system
        assert "北京时间" not in system

    def test_no_system_in_thinking_skipped_when_off(self):
        system = self._render_system(decision=Decision.PRIVATE_QA)
        assert react_prompts.ATOM_NO_SYSTEM_IN_THINKING not in system

    def test_image_rendering_skipped_when_off(self):
        system = self._render_system(decision=Decision.PRIVATE_QA)
        assert react_prompts.ATOM_IMAGE_RENDERING not in system

    def test_private_qa_notes_core_only_when_off(self):
        """场景 NOTES 仅保留注意行（务必严格遵循/简洁/中文），不拼内嵌三段。"""
        system = self._render_system(decision=Decision.PRIVATE_QA)
        assert react_prompts.ATOM_PRIVATE_NOTES_CORE.strip() in system
        assert react_prompts.ATOM_NO_SYSTEM_IN_THINKING not in system
        assert react_prompts.ATOM_BEIJING_NOW not in system
        assert react_prompts.ATOM_IMAGE_RENDERING not in system

    def test_clarifying_notes_core_only_when_off(self):
        system = self._render_system(decision=Decision.QUERY_CLARIFICATION)
        assert react_prompts.ATOM_CLARIFYING_NOTES_CORE.strip() in system
        assert react_prompts.ATOM_NO_SYSTEM_IN_THINKING not in system

    def test_history_system_prompt_kept_when_off(self):
        """自定义提示词包装（历史 system）不受开关控制，照常拼入。"""
        system = self._render_system(decision=Decision.PRIVATE_QA, history_system_prompt="MY-CUSTOM-SYSTEM-PROMPT")
        assert "MY-CUSTOM-SYSTEM-PROMPT" in system
        assert "以下是用户自定义的 system 提示词" in system


class TestBuiltinPromptSettings:
    """ModelNodeSettings / ModelContextSettings 默认值与 NOTES 拆分一致性。"""

    def test_model_node_settings_default_true(self):
        from aidev_agent.core.nodes.model.pydantic_models import ModelNodeSettings

        assert ModelNodeSettings().enable_builtin_prompt is True

    def test_model_context_settings_default_true(self):
        from aidev_agent.pydantic_models import ModelContextSettings

        assert ModelContextSettings().enable_builtin_prompt is True

    def test_notes_split_byte_identical(self):
        """拆分后 CORE + 三段的拼接结果与完整 NOTES 逐字节一致。"""
        expect_private = (
            react_prompts.ATOM_PRIVATE_NOTES_CORE
            + "\n\n"
            + react_prompts.ATOM_NO_SYSTEM_IN_THINKING
            + "\n\n"
            + react_prompts.ATOM_BEIJING_NOW
            + react_prompts.ATOM_IMAGE_RENDERING
        )
        assert react_prompts.ATOM_PRIVATE_NOTES == expect_private

        expect_clarifying = (
            react_prompts.ATOM_CLARIFYING_NOTES_CORE
            + "\n\n"
            + react_prompts.ATOM_NO_SYSTEM_IN_THINKING
            + "\n\n"
            + react_prompts.ATOM_BEIJING_NOW
            + react_prompts.ATOM_IMAGE_RENDERING
        )
        assert react_prompts.ATOM_CLARIFYING_NOTES == expect_clarifying


class TestBuiltinPromptPreview:
    """preview 组装函数：清单/顺序/分隔符单点定义的锚定测试。"""

    def test_preview_matches_atom_join(self):
        """preview 与四个 atom 按 "\n\n" 拼接逐字节一致，且清单顺序即注入顺序。"""
        from aidev_agent.core.graphs.react import (
            ATOM_BEIJING_NOW,
            ATOM_IMAGE_RENDERING,
            ATOM_NO_SYSTEM_IN_THINKING,
            ATOM_ROLE_DEFINITION,
            BUILTIN_PROMPT_ATOMS,
            get_builtin_prompt_preview,
        )

        assert BUILTIN_PROMPT_ATOMS == [
            ATOM_ROLE_DEFINITION,
            ATOM_BEIJING_NOW,
            ATOM_IMAGE_RENDERING,
            ATOM_NO_SYSTEM_IN_THINKING,
        ]
        assert get_builtin_prompt_preview() == "\n\n".join(BUILTIN_PROMPT_ATOMS)

    def test_preview_contains_all_four_atoms(self):
        """preview 完整包含四段内置文案。"""
        from aidev_agent.core.graphs.react import BUILTIN_PROMPT_ATOMS, get_builtin_prompt_preview

        preview = get_builtin_prompt_preview()
        for atom in BUILTIN_PROMPT_ATOMS:
            assert atom in preview


class TestStructuredChatBuiltinPrompt:
    """structured_chat 模式（deepseek 类无 function calling 模型）：模板尾部内嵌的防复述/北京时间两段同样受开关控制。

    - flag 默认 True：模板渲染产物与 HEAD 存量构造逐字节一致（{% if %} 包裹不改变 True 分支输出）；
    - flag False：内嵌两段消失；角色定义/图片渲染本就不在 structured 模板内（存量事实，开关只移除不补加）。
    """

    _STRUCTURED_VARIABLES = {
        **_VARIABLES,
        "enable_parallel_tool_calls": False,
        "tool_names": "",
        "tools": "",
    }

    def _render_system(self, *, enable_builtin_prompt: bool, decision: Decision) -> str:
        ca = ContextAssembly()
        ca.add_middleware("template", StructuredChatFormatMiddleware(use_structured_response=True))
        ca.add_middleware("template", RoleDefinitionMiddleware(enable_builtin_prompt=enable_builtin_prompt))
        ca.add_middleware(
            "template",
            DecisionSystemMiddleware(enable_query_clarification=True, enable_builtin_prompt=enable_builtin_prompt),
        )
        ca.add_middleware("template", HistorySystemPromptMiddleware())
        ca.add_middleware("template", BeijingTimeMiddleware(enable_builtin_prompt=enable_builtin_prompt))
        ca.add_middleware("template", ImageRenderingMiddleware(enable_builtin_prompt=enable_builtin_prompt))
        ca.add_middleware("template", NoSystemInThinkingMiddleware(enable_builtin_prompt=enable_builtin_prompt))
        ctx = ProcessorContext(state={"decision": decision}, config={}, store=None)
        contents = _render_prompt_contents(
            ca.get_chat_prompt_template(ctx),
            {**self._STRUCTURED_VARIABLES, "enable_builtin_prompt": enable_builtin_prompt},
        )
        return contents[0]

    def _render_legacy_system(self, *, decision: Decision) -> str:
        """HEAD 存量构造（中间件不带 flag 参数）；变量口径与生产链对齐（enable_builtin_prompt=True）。"""
        legacy_ca = ContextAssembly()
        legacy_ca.add_middleware("template", StructuredChatFormatMiddleware(use_structured_response=True))
        legacy_ca.add_middleware("template", RoleDefinitionMiddleware())
        legacy_ca.add_middleware("template", DecisionSystemMiddleware(enable_query_clarification=True))
        legacy_ca.add_middleware("template", HistorySystemPromptMiddleware())
        legacy_ca.add_middleware("template", BeijingTimeMiddleware())
        legacy_ca.add_middleware("template", ImageRenderingMiddleware())
        legacy_ca.add_middleware("template", NoSystemInThinkingMiddleware())
        legacy_ctx = ProcessorContext(state={"decision": decision}, config={}, store=None)
        return _render_prompt_contents(
            legacy_ca.get_chat_prompt_template(legacy_ctx),
            {**self._STRUCTURED_VARIABLES, "enable_builtin_prompt": True},
        )[0]

    def test_structured_general_default_on_matches_head(self):
        """general structured：flag True 渲染产物与 HEAD 存量构造（变量 True）逐字节一致。"""
        got = self._render_system(enable_builtin_prompt=True, decision=Decision.GENERAL_QA)
        legacy = self._render_legacy_system(decision=Decision.GENERAL_QA)
        assert got == legacy

    def test_structured_private_default_on_matches_head(self):
        """private structured：flag True 与 HEAD 存量构造（变量 True）逐字节一致。"""
        got = self._render_system(enable_builtin_prompt=True, decision=Decision.PRIVATE_QA)
        legacy = self._render_legacy_system(decision=Decision.PRIVATE_QA)
        assert got == legacy

    def test_structured_general_off_removes_embedded_atoms(self):
        """general structured flag False：内嵌的防复述/北京时间两段消失。"""
        system = self._render_system(enable_builtin_prompt=False, decision=Decision.GENERAL_QA)
        assert "复述system message" not in system
        assert "北京时间" not in system
        assert "2026-01-01" not in system

    def test_structured_private_off_removes_embedded_atoms(self):
        """private structured flag False：内嵌的防复述/北京时间两段消失，模板主体仍在。"""
        system = self._render_system(enable_builtin_prompt=False, decision=Decision.PRIVATE_QA)
        assert "复述system message" not in system
        assert "北京时间" not in system
        assert "你是一个智能的决策者" in system

    def test_structured_off_keeps_template_body(self):
        """general structured flag False：四情况决策主体与 $JSON_BLOB 格式要求保留。"""
        system = self._render_system(enable_builtin_prompt=False, decision=Decision.GENERAL_QA)
        assert "你只能选择上述4种情况中的1种进行输出" in system
        assert "Final Answer" in system
