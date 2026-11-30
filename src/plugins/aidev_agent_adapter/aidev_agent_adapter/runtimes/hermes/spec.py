"""Hermes 配置布局与快照渲染规范。"""

import json
from pathlib import Path
from typing import Any

import yaml

from ..base import RuntimeSpec, validate_mcp_server
from ...enums import EngineType
from ...packages.storage import write_private
from ...protocols.models import Bundle, Settings


class HermesSpec(RuntimeSpec):
    engine = EngineType.HERMES

    def managed_files(self) -> list[str]:
        return ["config.yaml", "SOUL.md", "skills"]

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
        config["mcp_servers"] = mcp_servers
        write_private(stage / "config.yaml", yaml.safe_dump(config, allow_unicode=True, sort_keys=False))
