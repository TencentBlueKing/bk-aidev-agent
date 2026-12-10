"""Runtime 配置规范注册表（供配置同步层按引擎名称查询，不依赖服务层）。"""

from .acp import ACPRuntime
from .base import RuntimeSpec
from .hermes.acp import HermesACP
from .hermes.spec import HermesSpec
from .openclaw.acp import OpenClawACP
from .openclaw.spec import OpenClawSpec
from .opencode.acp import OpenCodeACP
from .opencode.spec import OpenCodeSpec
from .pi.spec import PiSpec
from ..enums import EngineType

_RUNTIMES: dict[str, tuple[RuntimeSpec, type[ACPRuntime]]] = {
    EngineType.OPENCLAW: (OpenClawSpec(), OpenClawACP),
    EngineType.HERMES: (HermesSpec(), HermesACP),
    EngineType.OPENCODE: (OpenCodeSpec(), OpenCodeACP),
    EngineType.PI: (PiSpec(), ACPRuntime),
}


def _runtime(engine: str) -> tuple[RuntimeSpec, type[ACPRuntime]]:
    try:
        return _RUNTIMES[engine]
    except KeyError:
        raise ValueError(f"unsupported runtime engine: {engine}") from None


def get_runtime_spec(engine: str) -> RuntimeSpec:
    return _runtime(engine)[0]


def create_acp_runtime(engine: str) -> ACPRuntime:
    _, runtime_type = _runtime(engine)
    return runtime_type()
