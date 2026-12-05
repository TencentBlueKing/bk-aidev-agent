"""Runtime 配置规范注册表（供配置同步层按引擎名称查询，不依赖服务层）。"""

from .base import RuntimeSpec
from .hermes.spec import HermesSpec
from .openclaw.spec import OpenClawSpec
from ..enums import EngineType

_SPECS: dict[str, RuntimeSpec] = {
    EngineType.OPENCLAW: OpenClawSpec(),
    EngineType.HERMES: HermesSpec(),
}


def get_runtime_spec(engine: str) -> RuntimeSpec:
    try:
        return _SPECS[engine]
    except KeyError:
        raise ValueError(f"unsupported runtime engine: {engine}") from None
