# -*- coding: utf-8 -*-
"""react graph 包：正式导出内置提示词 atom 与展示文本组装，供应用层（如 bk-aidev）读取展示。

仅导出稳定 atom 常量与 preview 组装函数；模板拼装逻辑仍在 prompt_middleware / ContextAssembly 内部。
清单、顺序、分隔符在本包单点定义，与 node.py 内置段中间件注册顺序保持一致。
"""

from aidev_agent.core.graphs.react.prompts import (
    ATOM_BEIJING_NOW,
    ATOM_IMAGE_RENDERING,
    ATOM_NO_SYSTEM_IN_THINKING,
    ATOM_ROLE_DEFINITION,
)

# 内置提示词有序清单：与 node.py 内置段中间件注册顺序一致（角色定义/北京时间/图片渲染/防复述）。
# enable_builtin_prompt 开关的控制对象与本清单同源，SDK 增删内置段时同步维护此列表。
BUILTIN_PROMPT_ATOMS = [ATOM_ROLE_DEFINITION, ATOM_BEIJING_NOW, ATOM_IMAGE_RENDERING, ATOM_NO_SYSTEM_IN_THINKING]

# 展示文本段间分隔符，与 node.py 运行时注入的 "\n\n" 拼接保持一致
_BUILTIN_PROMPT_SEPARATOR = "\n\n"


def get_builtin_prompt_preview() -> str:
    """内置提示词展示文本：受 enable_builtin_prompt 控制的四段按注入顺序拼接。

    供应用层（bk-aidev 抽屉展示接口）直接调用，避免其复刻清单/顺序/分隔符导致漂移。
    """
    return _BUILTIN_PROMPT_SEPARATOR.join(BUILTIN_PROMPT_ATOMS)

__all__ = [
    "ATOM_ROLE_DEFINITION",
    "ATOM_BEIJING_NOW",
    "ATOM_NO_SYSTEM_IN_THINKING",
    "ATOM_IMAGE_RENDERING",
    "BUILTIN_PROMPT_ATOMS",
    "get_builtin_prompt_preview",
]
