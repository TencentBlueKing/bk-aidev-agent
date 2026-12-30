"""引擎能力模型、梯队声明与 EngineDriver 统一抽象及注册表。"""

from __future__ import annotations

from abc import ABC
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .acp import ACPRuntime
from .base import RuntimeSpec
from .hermes.acp import HermesACP
from .hermes.edit_permission import can_edit, has_explicit_denial
from .hermes.resident import HermesGateway
from .hermes.spec import HermesSpec, observer_revision
from .local_protocols import CodeBuddyClient, CodexClient, LocalProvider
from .openclaw.acp import OpenClawACP
from .openclaw.reload import ResidentGateway
from .openclaw.spec import OpenClawSpec
from .opencode.acp import OpenCodeACP
from .opencode.spec import OpenCodeSpec
from .pi.spec import PiSpec
from ..enums import EngineType

if TYPE_CHECKING:
    from acp.schema import PermissionOption, ToolCallUpdate

    from ..protocols.models import Settings

COMMON_RUNTIME_SUBDIRS: frozenset[str] = frozenset({"engine-home", "sessions"})


class EngineTier(StrEnum):
    """引擎支持梯队：Tier1 一等公民（OpenClaw、OpenCode）；Tier2 二档（Hermes、Pi）。"""

    TIER1 = "tier1"
    TIER2 = "tier2"


@dataclass(frozen=True)
class EngineCapabilities:
    """声明引擎协议与核心运行时能力，替代共享核心层的引擎名硬编码判断。"""

    protocol: str
    supports_session_model: bool = False
    supports_resident_handoff: bool = False
    reads_mounted_snapshot: bool = False
    supports_mcp_proxy: bool = True
    supports_platform_model: bool = True


class EngineDriver(ABC):
    """单引擎驱动抽象：封装梯队、运行目录清单、配置同步钩子、Handoff 接管与 Adapter 生命周期特化。"""

    engine: EngineType
    tier: EngineTier
    capabilities: EngineCapabilities
    runtime_subdirs: frozenset[str] = frozenset()

    def edit_permission(
        self, root: Path | None, call: ToolCallUpdate, options: list[PermissionOption], approved: set[str]
    ) -> str | None:
        """默认取消审批，仅由识别具体协议的驱动选择选项。"""
        return None

    def reads_snapshot_directly(self, settings: Settings) -> bool:
        """引擎在当前存储布局下是否直接读取 Adapter 快照目录（而非消费独立运行副本）。"""
        return not settings.mounted_storage or self.capabilities.reads_mounted_snapshot

    def supports_session_model_for(self, settings: Settings) -> bool:
        """当前配置下是否允许按会话/轮次动态覆盖模型。"""
        del settings
        return self.capabilities.supports_session_model

    def supports_mcp_routes(self) -> bool:
        """是否通过 Adapter 本地回环 MCP 代理接管鉴权/白名单 MCP 路由。"""
        return self.capabilities.supports_mcp_proxy

    def requires_mcp_proxy(self, server: Mapping[str, Any]) -> bool:
        """判定单个外部 MCP 是否必须经由 Adapter 本地回环 mcp_proxy 转发。"""
        return bool(server.get("headers") or server.get("selected_tools") is not None)

    def revision_identity_extras(self, settings: Settings) -> dict[str, Any]:
        """返回需纳入配置快照 revision 指纹的引擎专属字段。"""
        del settings
        return {}

    def should_enable_handoff(self, profile: Mapping[str, Any], environ: Mapping[str, str]) -> bool:
        """在热升级/重启前是否需要启用 handoff_v1 常驻网关接管。"""
        del profile, environ
        return False

    def adopt_handoff_gateway(self, incoming: dict[str, Any]) -> Any:
        """从 handoff_v1 负载接管上一代常驻引擎网关。"""
        del incoming
        raise ValueError(f"{self.engine} does not support resident handoff")

    def is_handoff_target_compatible(self, gateway: Any, package_dir: Path) -> bool:
        """校验目标升级包是否支持接管当前常驻网关。"""
        del gateway
        return (package_dir / "packages/handoff_v1.py").is_file()


class OpenClawDriver(EngineDriver):
    engine = EngineType.OPENCLAW
    tier = EngineTier.TIER1
    capabilities = EngineCapabilities(
        protocol="gateway_ws",
        supports_session_model=True,
        supports_resident_handoff=True,
        reads_mounted_snapshot=True,
        supports_mcp_proxy=True,
        supports_platform_model=True,
    )
    runtime_subdirs = frozenset({"openclaw-user", "openclaw-state", "openclaw-tmp", "openclaw-cache"})

    def revision_identity_extras(self, settings: Settings) -> dict[str, Any]:
        del settings
        return {"openclaw_models_schema": 1}

    def supports_session_model_for(self, settings: Settings) -> bool:
        return bool(settings.openclaw_model_provider)

    def should_enable_handoff(self, profile: Mapping[str, Any], environ: Mapping[str, str]) -> bool:
        del profile
        return bool(environ.get("SANDBOX_ID"))

    def adopt_handoff_gateway(self, incoming: dict[str, Any]) -> ResidentGateway:
        return ResidentGateway.adopt(incoming)


class OpenCodeDriver(EngineDriver):
    engine = EngineType.OPENCODE
    tier = EngineTier.TIER1
    capabilities = EngineCapabilities(
        protocol="acp",
        supports_session_model=False,
        supports_resident_handoff=False,
        reads_mounted_snapshot=False,
        supports_mcp_proxy=True,
        supports_platform_model=True,
    )
    runtime_subdirs = frozenset({"opencode-runtime", "opencode-data", "opencode-cache", "opencode-tmp"})

    def revision_identity_extras(self, settings: Settings) -> dict[str, Any]:
        del settings
        return {"opencode_config_schema": 4}


class HermesDriver(EngineDriver):
    engine = EngineType.HERMES
    tier = EngineTier.TIER2
    capabilities = EngineCapabilities(
        protocol="acp",
        supports_session_model=False,
        supports_resident_handoff=True,
        reads_mounted_snapshot=False,
        supports_mcp_proxy=True,
        supports_platform_model=True,
    )
    runtime_subdirs = frozenset({"hermes-runtime", "hermes-tmp", "hermes-cache"})

    def edit_permission(
        self, root: Path | None, call: ToolCallUpdate, options: list[PermissionOption], approved: set[str]
    ) -> str | None:
        if root is not None and can_edit(root, call, options) and call.tool_call_id not in approved:
            approved.add(call.tool_call_id)
            return "allow_once"
        return "deny" if has_explicit_denial(options) else None

    def revision_identity_extras(self, settings: Settings) -> dict[str, Any]:
        del settings
        return {
            "hermes_observer": observer_revision(),
            "hermes_mcp_schema": 2,
            "hermes_config_schema": 4,
        }

    def should_enable_handoff(self, profile: Mapping[str, Any], environ: Mapping[str, str]) -> bool:
        del profile
        return environ.get("AIDEV_HERMES_MANAGED_GATEWAY") == "1" and bool(environ.get("SANDBOX_ID"))

    def adopt_handoff_gateway(self, incoming: dict[str, Any]) -> HermesGateway:
        return HermesGateway.adopt(incoming)

    def is_handoff_target_compatible(self, gateway: Any, package_dir: Path) -> bool:
        del gateway
        return (package_dir / "packages/handoff_v1.py").is_file() and (
            package_dir / "runtimes/hermes/resident.py"
        ).is_file()


class PiDriver(EngineDriver):
    engine = EngineType.PI
    tier = EngineTier.TIER2
    capabilities = EngineCapabilities(
        protocol="jsonl_rpc",
        supports_session_model=False,
        supports_resident_handoff=False,
        reads_mounted_snapshot=False,
        supports_mcp_proxy=True,
        supports_platform_model=True,
    )
    runtime_subdirs = frozenset({"pi-runtime", "pi-tmp", "pi-cache"})

    def revision_identity_extras(self, settings: Settings) -> dict[str, Any]:
        del settings
        return {"pi_mcp_schema": 2, "pi_settings_schema": 2, "pi_models_schema": 1}

    def requires_mcp_proxy(self, server: Mapping[str, Any]) -> bool:
        """Pi 所有启用的外部 MCP 均经本地回环 mcp_proxy 转发，由插件侧严格限制只连回环端点。"""
        selected = server.get("selected_tools")
        return selected is None or bool(selected)


@dataclass(frozen=True)
class EngineProvider:
    driver: EngineDriver | None = None
    spec: RuntimeSpec | None = None
    runtime: type[ACPRuntime] | None = None
    local: LocalProvider | None = None

    @property
    def engine(self):
        return self.driver.engine if self.driver else self.local.command[0]

    def __post_init__(self):
        if self.driver and (not self.spec or not self.runtime or self.spec.engine != self.driver.engine):
            raise ValueError("engine provider mismatch")
        if self.local and self.local.command[0] != self.engine:
            raise ValueError("local provider mismatch")


_CATALOG = (
    EngineProvider(OpenClawDriver(), OpenClawSpec(), OpenClawACP),
    EngineProvider(OpenCodeDriver(), OpenCodeSpec(), OpenCodeACP, LocalProvider(("opencode", "acp"))),
    EngineProvider(HermesDriver(), HermesSpec(), HermesACP),
    EngineProvider(PiDriver(), PiSpec(), ACPRuntime),
    EngineProvider(local=LocalProvider(("agy", "acp"))),
    EngineProvider(local=LocalProvider(("grok", "agent", "stdio"))),
    EngineProvider(local=LocalProvider(("codebuddy", "--acp"), CodeBuddyClient, cancel_delay=0.55)),
    EngineProvider(local=LocalProvider(("codex", "app-server"), CodexClient)),
)
_PROVIDERS = {provider.engine: provider for provider in _CATALOG if provider.driver}
LOCAL_PROVIDERS = {provider.engine: provider.local for provider in _CATALOG if provider.local}


def get_provider(engine: str) -> EngineProvider:
    try:
        return _PROVIDERS[engine]
    except KeyError:
        raise ValueError(f"unsupported runtime engine: {engine}") from None


def get_engine_driver(engine: str) -> EngineDriver:
    return get_provider(engine).driver


def all_engine_drivers() -> tuple[EngineDriver, ...]:
    return tuple(provider.driver for provider in _PROVIDERS.values())


def all_runtime_subdirs() -> frozenset[str]:
    """汇总公共与全部已注册引擎声明的运行态子目录，供 ConfigSynchronizer 跳过权限回收。"""
    subdirs = set(COMMON_RUNTIME_SUBDIRS)
    for driver in all_engine_drivers():
        subdirs.update(driver.runtime_subdirs)
    return frozenset(subdirs)
