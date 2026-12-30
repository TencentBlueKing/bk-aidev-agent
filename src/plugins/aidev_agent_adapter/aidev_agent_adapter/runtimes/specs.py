"""Runtime 配置规范注册表（供配置同步层按引擎名称查询，不依赖服务层）。"""

from .acp import ACPRuntime
from .base import RuntimeSpec
from .driver import get_provider


def get_runtime_spec(engine: str) -> RuntimeSpec:
    return get_provider(engine).spec


def create_acp_runtime(engine: str) -> ACPRuntime:
    return get_provider(engine).create_runtime()
