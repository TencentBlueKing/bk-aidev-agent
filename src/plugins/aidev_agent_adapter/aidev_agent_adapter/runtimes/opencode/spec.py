"""OpenCode 配置布局与快照渲染规范。"""

import json
from pathlib import Path
from typing import Any

from ..base import RuntimeSpec, validate_mcp_server
from ...enums import EngineType
from ...packages.storage import write_private
from ...protocols.models import Bundle, Settings


class OpenCodeSpec(RuntimeSpec):
    engine = EngineType.OPENCODE

    def managed_files(self) -> list[str]:
        return ["opencode.json", "AGENTS.md", "skills"]

    def prompt_path(self, stage: Path) -> Path:
        return stage / "AGENTS.md"

    def skills_dir(self, stage: Path) -> Path:
        return stage / "skills"

    def snapshot_environment(self, path: Path, engine_config: Path | None = None) -> dict[str, str]:
        config_path = engine_config or (path / "opencode.json")
        return {
            "OPENCODE_CONFIG": str(config_path),
            "OPENCODE_CONFIG_DIR": str(path),
        }

    def render_mcp(self, servers: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for name, server in servers.items():
            url, _transport, headers, selected = validate_mcp_server(name, server)
            entry: dict[str, Any] = {
                "type": "remote",
                "url": url,
                "headers": headers,
            }
            if selected is not None and not selected:
                entry["disabled"] = True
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
        del shared
        config = json.loads(json.dumps(settings.native_config))
        config.setdefault("$schema", "https://opencode.ai/config.json")
        config.setdefault("permission", "allow")
        config.setdefault("autoupdate", False)
        # v2.5 的标题任务会额外调用模型。兼容旧版 agent/mode 配置。
        if not any(isinstance(config.get(k), dict) and "title" in config[k] for k in ("agent", "mode", "agents")):
            agents = config.setdefault("agents", {})
            if isinstance(agents, dict):
                agents["title"] = {"disabled": True}

        # 含鉴权头的 MCP 均经 Adapter 本地回环 mcp_proxy 转发，不把凭据写入磁盘配置。
        sanitized_mcp = {
            name: {key: value for key, value in server.items() if key != "headers"}
            for name, server in mcp_servers.items()
        }
        if sanitized_mcp:
            mcp_section = config.get("mcp")
            if not isinstance(mcp_section, dict):
                mcp_section = {}
                config["mcp"] = mcp_section
            mcp_section["servers"] = sanitized_mcp
        else:
            config.pop("mcp", None)

        if settings.platform_model or settings.hermes_platform_model:
            if not bundle.model_code:
                raise ValueError("OpenCode requires a bound platform model")
            providers = config.get("providers")
            bkaidev = providers.get("bkaidev") if isinstance(providers, dict) else None
            if not isinstance(bkaidev, dict):
                raise ValueError("OpenCode platform model requires providers.bkaidev configuration")
            config["model"] = f"bkaidev/{bundle.model_code}"
            bkaidev["models"] = {
                bundle.model_code: {
                    "name": bundle.model_code,
                    "capabilities": {"input": ["text", "image"] if bundle.support_vision else ["text"]},
                }
            }

        instructions = list(config.get("instructions") or [])
        prompt_ref = str(final / "AGENTS.md")
        if bundle.prompt and prompt_ref not in instructions:
            instructions.append(prompt_ref)
        if instructions:
            config["instructions"] = instructions

        skills_cfg = config.get("skills")
        if isinstance(skills_cfg, list):
            skills_cfg = {"paths": skills_cfg}
            config["skills"] = skills_cfg
        if not isinstance(skills_cfg, dict):
            skills_cfg = {}
            config["skills"] = skills_cfg
        skill_paths = list(skills_cfg.get("paths") or [])
        skills_ref = str(final / "skills")
        if skills_ref not in skill_paths:
            skill_paths.append(skills_ref)
        skills_cfg["paths"] = skill_paths

        write_private(stage / "opencode.json", json.dumps(config, ensure_ascii=False, indent=2))
