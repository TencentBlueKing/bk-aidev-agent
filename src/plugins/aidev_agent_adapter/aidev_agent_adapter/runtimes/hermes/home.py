"""Materialize Hermes' mutable runtime home from an immutable configuration snapshot."""

import json
import tempfile
from pathlib import Path

import yaml

from .spec import HermesSpec
from ..assets import copy_resource
from ...packages.isolation import grant_engine_access
from ...packages.storage import engine_writable_directory


def prepare_runtime_home(root: Path, snapshot: Path, mcp_urls: dict[str, str] | None = None) -> Path:
    """Keep state.db/session state across generations; never let Hermes write to the source."""
    if snapshot.is_symlink():
        raise ValueError("unexpected Hermes snapshot symlink")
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
        # Hermes seeds bundled skills in this directory after the first launch.
        # Replace only entries installed by a snapshot; leave engine-owned siblings intact.
        manifest = ".aidev-managed-skills.json"
        ledger = home / manifest
        if ledger.is_symlink():
            raise ValueError("symlinked Hermes skill manifest")
        previous = json.loads(ledger.read_text()) if ledger.exists() else []
        if not isinstance(previous, list) or any(
            not isinstance(name, str) or Path(name).name != name or name in ("", ".", "..") for name in previous
        ):
            raise ValueError("invalid Hermes skill manifest")
        staged_skills = stage / "skills"
        staged_skills.mkdir(exist_ok=True)
        current = sorted(child.name for child in staged_skills.iterdir())
        (stage / manifest).write_text(json.dumps(current))
        skills = engine_writable_directory(home / "skills", boundary=root, recursive=False)
        migrate_legacy = not ledger.exists() and any(skills.iterdir())
        legacy = home / ".aidev-pre-manifest-skills"
        # Retain the pre-manifest tree outside discovery because its ownership is unknown.
        if migrate_legacy and (legacy.exists() or legacy.is_symlink()):
            raise ValueError("ambiguous legacy Hermes skills")
        for name in set(current) - set(previous):
            if not migrate_legacy and ((skills / name).exists() or (skills / name).is_symlink()):
                raise ValueError(f"Hermes skill already exists outside the snapshot: {name}")
        names = [name for name in names if name != "skills"]
        names.extend(f"skills/{name}" for name in sorted(set(previous) | set(current)))
        names.append(manifest)
        (backup / "skills").mkdir()
        moved, installed = [], []
        legacy_moved = False
        try:
            if migrate_legacy:
                skills.rename(legacy)
                legacy_moved = True
                engine_writable_directory(skills, boundary=root, recursive=False)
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
            if legacy_moved:
                if skills.exists():
                    skills.rmdir()
                legacy.rename(skills)
            raise
    for name in installed:
        grant_engine_access(home / name, boundary=root)
    return home
