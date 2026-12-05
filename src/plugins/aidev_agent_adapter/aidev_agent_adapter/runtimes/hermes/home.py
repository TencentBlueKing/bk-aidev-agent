"""Materialize Hermes' mutable runtime home from an immutable configuration snapshot."""

import shutil
import tempfile
from pathlib import Path

import yaml

from .spec import HermesSpec
from ...packages.storage import private_directory


def _copy(source: Path, destination: Path) -> None:
    if source.is_symlink():
        raise ValueError("unexpected Hermes snapshot symlink")
    if source.is_dir():
        destination.mkdir(mode=0o700)
        for child in source.iterdir():
            _copy(child, destination / child.name)
    elif source.is_file():
        shutil.copyfile(source, destination, follow_symlinks=False)
        destination.chmod(source.stat().st_mode & 0o700)
    elif source.exists():
        raise ValueError("unexpected Hermes snapshot file type")


def prepare_runtime_home(root: Path, snapshot: Path, mcp_urls: dict[str, str] | None = None) -> Path:
    """Keep state.db/session state across generations; never let Hermes write to the source."""
    home = private_directory(root / "hermes-runtime")
    names = HermesSpec().managed_files()
    with tempfile.TemporaryDirectory(prefix=".hermes-home-", dir=root) as directory:
        stage, backup = Path(directory) / "next", Path(directory) / "previous"
        stage.mkdir()
        backup.mkdir()
        for name in names:
            _copy(snapshot / name, stage / name)
        if mcp_urls:
            config_path = stage / "config.yaml"
            config = yaml.safe_load(config_path.read_text())
            for name, url in mcp_urls.items():
                server = config["mcp_servers"][name]
                server["url"] = url
                server.pop("headers", None)
            config_path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False))
        moved, installed = [], []
        try:
            for name in names:
                destination = home / name
                if destination.exists() or destination.is_symlink():
                    destination.rename(backup / name)
                    moved.append(name)
                if (stage / name).exists():
                    (stage / name).rename(destination)
                    installed.append(name)
        except OSError:
            for name in reversed(installed):
                (home / name).rename(stage / name)
            for name in reversed(moved):
                (backup / name).rename(home / name)
            raise
    return home
