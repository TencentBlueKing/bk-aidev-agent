"""Install a staged Hermes snapshot as the engine UID. Keep this helper stdlib-only."""

import json
import shutil
import sys
import tempfile
from pathlib import Path


def install(home: Path, stage: Path, backup: Path, names: list[str]) -> None:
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
