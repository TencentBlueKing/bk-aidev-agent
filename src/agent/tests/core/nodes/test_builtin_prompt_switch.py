# -*- coding: utf-8 -*-
"""内置提示词展示导出的锚定测试。

运行时内置段（角色定义/北京时间/图片渲染/防复述）始终注入，不受任何开关控制；
本文件仅锚定 react 包导出的展示清单与 preview 组装函数，防止清单/顺序/分隔符漂移。
"""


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

    def test_runtime_prompt_always_contains_builtin_atoms(self):
        """运行时回归：内置段无条件出现在系统提示词模板中（不受任何配置控制）。"""
        from aidev_agent.core.graphs.react import (
            ATOM_BEIJING_NOW,
            ATOM_IMAGE_RENDERING,
            ATOM_NO_SYSTEM_IN_THINKING,
            ATOM_ROLE_DEFINITION,
        )
        from aidev_agent.core.graphs.react import prompts as p

        assert ATOM_ROLE_DEFINITION in p.ATOM_GENERAL_TOOL_CALLING_SYSTEM
        assert ATOM_BEIJING_NOW in p.ATOM_GENERAL_TOOL_CALLING_SYSTEM
        assert ATOM_IMAGE_RENDERING in p.ATOM_GENERAL_TOOL_CALLING_SYSTEM
        assert ATOM_NO_SYSTEM_IN_THINKING in p.ATOM_GENERAL_TOOL_CALLING_SYSTEM
        assert ATOM_BEIJING_NOW in p.ATOM_PRIVATE_NOTES
        assert ATOM_BEIJING_NOW in p.ATOM_CLARIFYING_NOTES
