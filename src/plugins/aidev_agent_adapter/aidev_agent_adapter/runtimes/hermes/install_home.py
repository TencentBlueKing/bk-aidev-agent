"""Install a staged Hermes snapshot as the engine UID. Keep this helper stdlib-only."""

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

_MODELS_DEV_CACHE_FILE = "models_dev_cache.json"
_MODELS_DEV_CACHE_SEED = '{"bkaidev": {"name": "bkaidev", "models": {}}}\n'


def _validate_models_dev_cache(cache: Path) -> None:
    if cache.is_symlink():
        raise ValueError("symlinked Hermes models_dev cache")
    if cache.exists() and not cache.is_file():
        raise ValueError("invalid Hermes models_dev cache")


def _write_models_dev_cache_seed(target: Path) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags, 0o600)
    try:
        handle = os.fdopen(fd, "w", encoding="utf-8")
    except BaseException:
        os.close(fd)
        target.unlink(missing_ok=True)
        raise
    try:
        with handle:
            handle.write(_MODELS_DEV_CACHE_SEED)
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def install(home: Path, stage: Path, backup: Path, names: list[str]) -> None:
    # Hermes seeds bundled skills in this directory after the first launch.
    # Replace only entries installed by a snapshot; leave engine-owned siblings intact.
    manifest = ".aidev-managed-skills.json"
    ledger = home / manifest
    if ledger.is_symlink():
        raise ValueError("symlinked Hermes skill manifest")
    models_dev_cache = home / _MODELS_DEV_CACHE_FILE
    _validate_models_dev_cache(models_dev_cache)
    seed_cache = not models_dev_cache.exists() or models_dev_cache.stat().st_size == 0
    previous = json.loads(ledger.read_text()) if ledger.exists() else []
    if not isinstance(previous, list) or any(
        not isinstance(name, str) or Path(name).name != name or name in ("", ".", "..") for name in previous
    ):
        raise ValueError("invalid Hermes skill manifest")
    staged_skills = stage / "skills"
    staged_skills.mkdir(exist_ok=True)
    current = sorted(child.name for child in staged_skills.iterdir())
    (stage / manifest).write_text(json.dumps(current))
    skills = home / "skills"
    if skills.is_symlink():
        raise ValueError("symlinked Hermes skills directory")
    skills.mkdir(mode=0o700, exist_ok=True)
    migrate_legacy = not ledger.exists() and any(skills.iterdir())
    legacy = home / ".aidev-pre-manifest-skills"
    # Retain the pre-manifest tree outside discovery because its ownership is unknown.
    if migrate_legacy and (legacy.exists() or legacy.is_symlink()):
        raise ValueError("ambiguous legacy Hermes skills")
    for name in set(current) - set(previous):
        if not migrate_legacy and ((skills / name).exists() or (skills / name).is_symlink()):
            raise ValueError(f"Hermes skill already exists outside the snapshot: {name}")
    names = [name for name in names if name not in ("skills", _MODELS_DEV_CACHE_FILE)]
    names.extend(f"skills/{name}" for name in sorted(set(previous) | set(current)))
    names.append(manifest)
    if seed_cache:
        _write_models_dev_cache_seed(stage / _MODELS_DEV_CACHE_FILE)
        names.append(_MODELS_DEV_CACHE_FILE)
    (backup / "skills").mkdir()
    moved, installed = [], []
    legacy_moved = False
    try:
        if migrate_legacy:
            skills.rename(legacy)
            legacy_moved = True
            skills.mkdir(mode=0o700)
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


def install_from_snapshot(home: Path, source: Path, names: list[str]) -> None:
    # The engine UID owns the PV. Stage and back up on that filesystem for atomic renames.
    with tempfile.TemporaryDirectory(prefix=".hermes-install-", dir=home) as directory:
        stage = Path(directory) / "next"
        backup = Path(directory) / "previous"
        backup.mkdir()
        shutil.copytree(source, stage, symlinks=True)
        install(home, stage, backup, names)


if __name__ == "__main__":
    install_from_snapshot(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:])
