"""OpenClaw 配置布局与快照渲染规范。"""

import json
from pathlib import Path
from typing import Any

from ..base import RuntimeSpec, validate_mcp_server
from ...enums import EngineType
from ...exceptions import PlatformError
from ...packages.storage import PROJECT_WORKSPACE, write_private
from ...protocols.models import Bundle, Settings


class OpenClawSpec(RuntimeSpec):
    engine = EngineType.OPENCLAW
    agent_dir = Path("/app/agent")
    mounted_config_name = "openclaw.json"
    mounted_resources = ("SOUL.md", "skills", "plugins")

    def managed_files(self) -> list[str]:
        return ["openclaw.json", "workspace/SOUL.md", "workspace/skills"]

    def prompt_path(self, stage: Path) -> Path:
        return stage / "workspace" / "SOUL.md"

    def skills_dir(self, stage: Path) -> Path:
        return stage / "workspace" / "skills"

    def snapshot_environment(self, path: Path, engine_config: Path | None = None) -> dict[str, str]:
        return {"OPENCLAW_CONFIG_PATH": str(engine_config or path / "openclaw.json")}

    def render_mcp(self, servers: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for name, server in servers.items():
            url, transport, headers, selected = validate_mcp_server(name, server)
            # Native config belongs to a dedicated engine profile, not the user's global config.
            entry: dict[str, Any] = {
                "url": url,
                "headers": dict(headers),
                "transport": "streamable-http" if transport == "http" else transport,
            }
            if selected is not None:
                if not selected:
                    entry["enabled"] = False
                else:
                    entry["toolFilter"] = {"include": selected}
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
        if isinstance(config.get("logging"), dict):
            config["logging"].pop("redactSensitive", None)
        agents_cfg = config.get("agents") if isinstance(config.get("agents"), dict) else {}
        config["agents"] = agents_cfg
        defaults = agents_cfg.get("defaults") if isinstance(agents_cfg.get("defaults"), dict) else {}
        agents_cfg["defaults"] = defaults
        if settings.mounted_storage:
            directories = {"workspace": str(self.agent_dir), "cwd": str(PROJECT_WORKSPACE)}
            defaults.update(directories)
            # 显式登记的引擎 Agent 会优先使用自身目录，多 Agent 的缺省 workspace 还会追加 Agent ID。
            entries = agents_cfg.get("entries", {})
            legacy = agents_cfg.get("list", [])
            if not isinstance(entries, dict) or not isinstance(legacy, list):
                raise PlatformError("invalid OpenClaw agent roster")
            for entry in (*entries.values(), *legacy):
                if not isinstance(entry, dict):
                    raise PlatformError("invalid OpenClaw agent entry")
                entry.update(directories)
            for index, name in enumerate(sorted(mcp_servers)):
                server = mcp_servers[name]
                for position, (key, value) in enumerate(sorted(server["headers"].items())):
                    if key.lower() == "x-bkapi-authorization":
                        settings.engine_env["AIDEV_ACCESS_TOKEN"] = settings.access_token.get_secret_value()
                        server["headers"][key] = json.dumps({"access_token": "${AIDEV_ACCESS_TOKEN}"})
                        continue
                    variable = f"AIDEV_MCP_{index}_HEADER_{position}"
                    settings.engine_env[variable] = value
                    server["headers"][key] = "${" + variable + "}"
            write_private(stage / "mcp.json", json.dumps({"mcpServers": mcp_servers}, ensure_ascii=False, indent=2))
        else:
            defaults["workspace"] = str(final / "workspace")
        defaults["skipBootstrap"] = True
        if bundle.model_code:
            name = settings.openclaw_model_provider
            models_cfg = config.get("models") if isinstance(config.get("models"), dict) else {}
            providers_cfg = models_cfg.get("providers") if isinstance(models_cfg.get("providers"), dict) else {}
            provider = providers_cfg.get(name)
            if not isinstance(provider, dict) or not provider.get("baseUrl"):
                raise PlatformError("configure a trusted OpenClaw model provider first")
            provider.setdefault("headers", {})["X-Model-Name"] = bundle.model_code
            provider["models"] = [{"id": bundle.model_code, "name": bundle.model_code}]
            defaults["model"] = f"{name}/{bundle.model_code}"
        config.setdefault("mcp", {})["servers"] = mcp_servers
        write_private(stage / "openclaw.json", json.dumps(config, ensure_ascii=False, indent=2))
