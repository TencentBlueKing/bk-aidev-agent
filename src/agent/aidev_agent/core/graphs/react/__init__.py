# -*- coding: utf-8 -*-
"""react graph 包：正式导出内置提示词 atom，供应用层（如 bk-aidev）读取展示。

仅导出稳定 atom 常量；模板拼装逻辑仍在 prompt_middleware / ContextAssembly 内部。
"""

from aidev_agent.core.graphs.react.prompts import (
    ATOM_BEIJING_NOW,
    ATOM_IMAGE_RENDERING,
    ATOM_NO_SYSTEM_IN_THINKING,
    ATOM_ROLE_DEFINITION,
)

__all__ = [
    "ATOM_ROLE_DEFINITION",
    "ATOM_BEIJING_NOW",
    "ATOM_NO_SYSTEM_IN_THINKING",
    "ATOM_IMAGE_RENDERING",
]
