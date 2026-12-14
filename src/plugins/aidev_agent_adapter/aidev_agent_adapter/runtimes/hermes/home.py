"""Materialize Hermes' mutable runtime home from an immutable configuration snapshot."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from .install_home import install as _install
from .spec import HermesSpec
from ..assets import copy_resource
from ...packages.isolation import engine_identity, grant_engine_access, wrap_engine_command
from ...packages.storage import engine_writable_directory


def prepare_runtime_home(root: Path, snapshot: Path, mcp_urls: dict[str, str] | None = None) -> Path:
    """Keep state.db/session state across generations; never let Hermes write to the source."""
    if snapshot.is_symlink():
        raise ValueError("unexpected Hermes snapshot symlink")
    # The privileged staging parent must be exclusively controlled by the adapter.
    if engine_identity() is not None and (
        root.is_symlink() or root.stat().st_uid != os.geteuid() or root.stat().st_mode & 0o022
    ):
        raise ValueError("unsafe Hermes staging directory")
    home = engine_writable_directory(root / "hermes-runtime", boundary=root, recursive=False)
    names = HermesSpec().managed_files()
    with tempfile.TemporaryDirectory(prefix=".hermes-home-", dir=root) as directory:
        stage, backup = Path(directory) / "next", Path(directory) / "previous"
        stage.mkdir()
        backup.mkdir()
        for name in names:
            copy_resource(snapshot / name, stage / name)
        config_path = stage / "config.yaml"
        if mcp_urls and config_path.exists():
            config = yaml.safe_load(config_path.read_text())
            for name, url in mcp_urls.items():
                server = config["mcp_servers"][name]
                server["url"] = url
                server.pop("headers", None)
            config_path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False))
        if engine_identity() is not None:
            # Prepare the snapshot privately. Only the engine UID may touch the live tree.
            grant_engine_access(stage, boundary=Path(directory))
            grant_engine_access(backup, boundary=Path(directory))
            # Hot upgrades use a private PYTHONPATH. Feed this version's packaged
            # helper directly so the child cannot import a stale wheel or project code.
            command = [sys.executable, "-I", "-S", "-", str(home), str(stage), str(backup), *names]
            with Path(__file__).with_name("install_home.py").open("rb") as helper:
                subprocess.run(wrap_engine_command(command), env={}, check=True, timeout=30, stdin=helper)
        else:
            _install(home, stage, backup, names)
    return home
