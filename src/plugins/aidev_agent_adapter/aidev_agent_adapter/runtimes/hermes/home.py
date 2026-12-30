"""Materialize Hermes' mutable runtime home from an immutable configuration snapshot."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from .builtin_plugin import PLUGIN_NAME
from .install_home import install as _install
from .install_home import publish_local
from .model_proxy import configured_port
from .spec import HermesSpec
from ..assets import copy_resource
from ...packages.isolation import engine_identity, grant_engine_readonly_access, wrap_engine_command
from ...packages.storage import _open_directory_nofollow, engine_writable_directory
from ...services.builtin_mcp import BUILTIN_NAME


def prepare_runtime_home(
    root: Path, snapshot: Path, mcp_urls: dict[str, str] | None = None, *, staging_root: Path | None = None
) -> Path:
    """Keep state.db/session state across generations; never let Hermes write to the source."""
    if snapshot.is_symlink():
        raise ValueError("unexpected Hermes snapshot symlink")
    # The privileged staging parent must be exclusively controlled by the adapter.
    isolated = engine_identity() is not None
    staging = staging_root if staging_root is not None else root
    persistent = staging.absolute() != root.absolute()
    if isolated:
        if staging.is_symlink():
            raise ValueError("unsafe Hermes staging directory")
        try:
            staging_fd, staging_st = _open_directory_nofollow(staging, symlink_error="unsafe Hermes staging directory")
        except OSError as exc:
            raise ValueError("unsafe Hermes staging directory") from exc
        try:
            if staging_st.st_uid != os.geteuid() or staging_st.st_mode & 0o022:
                raise ValueError("unsafe Hermes staging directory")
        finally:
            os.close(staging_fd)
    home = engine_writable_directory(root / "hermes-runtime", boundary=root, recursive=False)
    names = HermesSpec().managed_files()
    with tempfile.TemporaryDirectory(prefix=".hermes-home-", dir=staging) as directory:
        stage = Path(directory) / "next"
        stage.mkdir(mode=0o700)
        for name in names:
            copy_resource(snapshot / name, stage / name)
        config_path = stage / "config.yaml"
        if mcp_urls and config_path.exists():
            config = yaml.safe_load(config_path.read_text())
            for name, url in mcp_urls.items():
                if name == BUILTIN_NAME and name not in config["mcp_servers"]:
                    # 专用插件仅通过进程环境得到内置路由，原生配置不再重复注册。
                    if PLUGIN_NAME not in config["plugins"]["enabled"]:
                        raise ValueError("missing Hermes MCP plugin")
                    continue
                server = config["mcp_servers"][name]
                server["url"] = url
                server.pop("headers", None)
            config_path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False))
        local = None
        if persistent:
            local = engine_writable_directory(staging / "hermes-assets", boundary=staging, recursive=False)
            port = configured_port(config_path)
        if isolated:
            grant_engine_readonly_access(stage, boundary=staging)
            # Hot upgrades use a private PYTHONPATH. Feed this version's packaged
            # helper directly so the child cannot import a stale wheel or project code.
            args = ["--local", str(local), str(port)] if local else names
            command = [sys.executable, "-I", "-S", "-", str(home), str(stage), *args]
            with Path(__file__).with_name("install_home.py").open("rb") as helper:
                subprocess.run(
                    wrap_engine_command(command),
                    env={},
                    check=True,
                    timeout=30,
                    stdin=helper,
                    start_new_session=True,
                )
        elif local:
            publish_local(home, stage, local, port)
        else:
            backup = Path(directory) / "previous"
            backup.mkdir()
            _install(home, stage, backup, names)
    return home
