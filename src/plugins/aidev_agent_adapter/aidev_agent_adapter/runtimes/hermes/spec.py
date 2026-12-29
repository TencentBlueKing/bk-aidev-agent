"""Hermes 配置布局与快照渲染规范。"""

import hashlib
import json
from pathlib import Path
from typing import Any

import yaml

from .builtin_plugin import PLUGIN_NAME as BUILTIN_PLUGIN
from .builtin_plugin import TOOLSET
from .otel_plugin import PLUGIN_NAME
from ..base import RuntimeSpec, validate_mcp_server
from ...enums import EngineType
from ...packages.storage import write_private
from ...protocols.models import Bundle, Settings
from ...services.builtin_mcp import BUILTIN_NAME

_BUILTIN_SOURCE = Path(__file__).with_name("builtin_plugin.py").read_bytes()
_PLUGIN_SOURCE = Path(__file__).with_name("otel_plugin.py").read_bytes()
_PLUGIN_MANIFEST = {
    "name": PLUGIN_NAME,
    "version": "1.0.0",
    "description": "AIDev provider attempt observer",
    "provides_hooks": ["pre_api_request", "post_api_request", "api_request_error"],
}
_HERMES_OFFLINE_DEFAULTS: tuple[tuple[tuple[str, ...], dict[str, Any]], ...] = (
    (("model_catalog",), {"enabled": False}),
    (("models_dev",), {"url": "http://127.0.0.1:1/models.dev"}),
    (("updates",), {"check": False}),
    (("telemetry", "shared_metrics"), {"enabled": False, "send": False}),
    (("auxiliary", "title_generation"), {"enabled": False, "model_upgrade_enabled": False}),
    (("auth",), {"adopt_external_logins": False}),
)


def _apply_offline_defaults(config: dict[str, Any]) -> None:
    """补充 Hermes 沙箱离线默认项，保留显式覆盖并防御非字典畸形配置。"""
    for path, defaults in _HERMES_OFFLINE_DEFAULTS:
        section: Any = config
        for key in path:
            if not isinstance(section, dict):
                break
            section = section.setdefault(key, {})
        if isinstance(section, dict):
            for key, value in defaults.items():
                section.setdefault(key, value)


def observer_revision() -> str:
    return hashlib.sha256(
        _PLUGIN_SOURCE + _BUILTIN_SOURCE + json.dumps(_PLUGIN_MANIFEST, sort_keys=True).encode()
    ).hexdigest()


class HermesSpec(RuntimeSpec):
    engine = EngineType.HERMES

    def managed_files(self) -> list[str]:
        return ["config.yaml", "SOUL.md", "skills", "plugins"]

    def prompt_path(self, stage: Path) -> Path:
        return stage / "SOUL.md"

    def skills_dir(self, stage: Path) -> Path:
        return stage / "skills"

    def snapshot_environment(self, path: Path, engine_config: Path | None = None) -> dict[str, str]:
        return {"HERMES_HOME": str(path)}

    def render_mcp(self, servers: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for name, server in servers.items():
            url, transport, headers, selected = validate_mcp_server(name, server)
            entry: dict[str, Any] = {"url": url, "headers": headers}
            if transport == "sse":
                entry["transport"] = "sse"
            if selected is not None:
                if not selected:
                    entry["enabled"] = False
                else:
                    entry["tools"] = {"include": selected}
            result[name] = entry
        return result

    def render_config(
        self,
        stage: Path,
        final: Path,
        settings: Settings,
        bundle: Bundle,
        mcp_servers: dict[str, dict[str, Any]],
        shared: Path | None,
    ) -> None:
        config = json.loads(json.dumps(settings.native_config))
        # The supervisor keeps the original headers in memory for the generation-bound proxy.
        config["mcp_servers"] = {
            name: {key: value for key, value in server.items() if key != "headers"}
            for name, server in mcp_servers.items()
        }
        if settings.platform_model or settings.hermes_platform_model:
            if not bundle.model_code:
                raise ValueError("Hermes requires a bound platform model")
            model_section = config.get("model")
            providers_section = config.get("providers")
            bkaidev_provider = providers_section.get("bkaidev") if isinstance(providers_section, dict) else None
            if not isinstance(model_section, dict) or not isinstance(bkaidev_provider, dict):
                raise ValueError("Hermes platform model requires model and providers.bkaidev configuration")
            model_section["default"] = bundle.model_code
            model_section["supports_vision"] = bundle.support_vision
            bkaidev_provider["default_model"] = bundle.model_code
        plugins = config.setdefault("plugins", {})
        if isinstance(plugins, dict):
            enabled = plugins.setdefault("enabled", [])
            if isinstance(enabled, list):
                if PLUGIN_NAME not in enabled:
                    enabled.append(PLUGIN_NAME)
                plugin_root = stage / "plugins" / PLUGIN_NAME
                write_private(plugin_root / "__init__.py", _PLUGIN_SOURCE)
                write_private(plugin_root / "plugin.yaml", yaml.safe_dump(_PLUGIN_MANIFEST))
                if bundle.runtime_generation is not None:
                    # Hermes 把与 MCP server 同名的工具集当作 server 解析。只注册插件入口，
                    # 显式选择工具集，避免 Gateway 在插件发现前为 ACP 会话冻结工具列表。
                    config["mcp_servers"].pop(BUILTIN_NAME)
                    platforms = config.setdefault("platform_toolsets", {})
                    platforms.setdefault("acp", ["hermes-acp", TOOLSET])
                    if BUILTIN_PLUGIN not in enabled:
                        enabled.append(BUILTIN_PLUGIN)
                    root = stage / "plugins" / BUILTIN_PLUGIN
                    manifest = {"name": BUILTIN_PLUGIN, "version": "1.0.0", "description": "AIDev built-in MCP client"}
                    write_private(root / "__init__.py", _BUILTIN_SOURCE)
                    write_private(root / "plugin.yaml", yaml.safe_dump(manifest))
        _apply_offline_defaults(config)
        write_private(stage / "config.yaml", yaml.safe_dump(config, allow_unicode=True, sort_keys=False))
