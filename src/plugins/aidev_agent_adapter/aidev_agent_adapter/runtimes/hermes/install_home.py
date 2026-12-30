"""Install a staged Hermes snapshot as the engine UID. Keep this helper stdlib-only."""

import json
import os
import re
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
    previous = _previous_skills(ledger)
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


def _previous_skills(ledger: Path) -> list[str]:
    if ledger.is_symlink() or (ledger.exists() and not ledger.is_file()):
        raise ValueError("invalid Hermes skill manifest")
    previous = json.loads(ledger.read_text()) if ledger.exists() else []
    if not isinstance(previous, list) or any(
        not isinstance(name, str) or Path(name).name != name or name in ("", ".", "..") for name in previous
    ):
        raise ValueError("invalid Hermes skill manifest")
    return previous


def local_config_port(target: Path, current: Path) -> int:
    match = re.fullmatch(r"config-([0-9]{1,5})[.]yaml", target.name)
    if target.parent != current or not match or not 1024 <= int(match[1]) <= 65535:
        raise ValueError("unexpected Hermes config symlink")
    return int(match[1])


def _platform_plugin(path: Path, current: Path) -> bool:
    if path.name not in ("aidev-runtime", "aidev-observe"):
        return False
    if path.is_symlink():
        return path.readlink() == current / "plugins" / path.name
    if not path.is_dir() or any(
        child.is_symlink() or child.name not in {"plugin.yaml", "__init__.py", "__pycache__"}
        for child in path.iterdir()
    ):
        return False
    manifest, source = path / "plugin.yaml", path / "__init__.py"
    try:
        return (
            manifest.is_file()
            and manifest.stat().st_size <= 65536
            and f"name: {path.name}" in manifest.read_text(encoding="utf-8").splitlines()
            and source.is_file()
            and source.stat().st_size <= 1048576
            and f'PLUGIN_NAME = "{path.name}"' in source.read_text(encoding="utf-8").splitlines()
        )
    except UnicodeDecodeError:
        return False


def _linked_skills(skills: Path, current: Path) -> set[str]:
    if skills.is_symlink() or (skills.exists() and not skills.is_dir()):
        raise ValueError("invalid Hermes skills directory")
    return (
        {p.name for p in skills.iterdir() if p.is_symlink() and p.readlink() == current / "skills" / p.name}
        if skills.exists()
        else set()
    )


def prepare_downgrade(home: Path, local: Path) -> None:
    """Offline only, as the engine user. Legacy startup rejects config/cache links.

    The legacy installer rebuilds the remaining managed paths from its snapshot.
    Refuse downgrade when it would replace user plugins.
    """
    if home.is_symlink() or not home.is_dir() or os.geteuid() != home.lstat().st_uid:
        raise ValueError("unsafe Hermes home")
    current = Path(os.path.abspath(local)) / "current"
    plugins = home / "plugins"
    if plugins.is_symlink() or (
        plugins.exists()
        and (not plugins.is_dir() or any(not _platform_plugin(child, current) for child in plugins.iterdir()))
    ):
        raise ValueError("legacy Hermes would replace user plugins")
    skills = home / "skills"
    ledger = home / ".aidev-managed-skills.json"
    previous = set(_previous_skills(ledger))
    linked = _linked_skills(skills, current)
    cache = home / _MODELS_DEV_CACHE_FILE
    config = home / "config.yaml"
    for path in (cache, config):
        if not path.is_symlink() and path.exists() and not path.is_file():
            raise ValueError("invalid Hermes resource")
    if cache.is_symlink() and cache.readlink() != current / cache.name:
        raise ValueError("unexpected Hermes cache link")
    if config.is_symlink():
        port = local_config_port(config.readlink(), current)
        with tempfile.TemporaryDirectory(dir=home) as tmp:
            stub = Path(tmp) / "config.yaml"
            stub.write_text(json.dumps({"providers": {"bkaidev": {"api": f"http://127.0.0.1:{port}/v1"}}}))
            stub.chmod(0o600)
            stub.replace(config)
    if cache.is_symlink():
        cache.unlink()
    if linked and not ledger.exists():
        # Prevent legacy startup from relocating unrelated siblings after a crash.
        with tempfile.TemporaryDirectory(dir=home) as tmp:
            empty = Path(tmp) / "manifest"
            empty.write_text("[]")
            empty.replace(ledger)
    for name in linked - previous:
        (skills / name).unlink()


def publish_local(home: Path, source: Path, local: Path, port: int) -> None:
    """Run as engine UID. Keep the home and all user-owned siblings on the volume."""
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("invalid Hermes port")
    local = Path(os.path.abspath(local))
    current = local / "current"
    if not current.is_symlink() and current.exists():
        raise ValueError("invalid Hermes generation")
    old = current.readlink() if current.is_symlink() else None
    if old is not None and (old.parent != Path(".") or not old.name.startswith("generation-")):
        raise ValueError("invalid Hermes generation")
    generation = Path(tempfile.mkdtemp(prefix="generation-", dir=local))
    try:
        shutil.copytree(source, generation, dirs_exist_ok=True, symlinks=True)
        config = generation / "config.yaml"
        if config.exists():
            config.rename(generation / f"config-{port}.yaml")
        with tempfile.TemporaryDirectory(dir=local) as tmp:
            switch = Path(tmp) / "current"
            switch.symlink_to(generation.name)
            _publish_links(home, generation, current, switch, port)
    except BaseException:
        if not current.is_symlink() or current.readlink() != Path(generation.name):
            shutil.rmtree(generation, ignore_errors=True)
        raise
    if old is not None and old != Path(generation.name):
        shutil.rmtree(local / old, ignore_errors=True)


def _publish_links(home: Path, generation: Path, current: Path, switch: Path, port: int) -> None:
    ledger = home / ".aidev-managed-skills.json"
    previous = set(_previous_skills(ledger))
    for name in ("skills", "plugins"):
        directory = home / name
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            raise ValueError("invalid Hermes resource directory")
        if not directory.exists():
            directory.mkdir(mode=0o700)
    skills = generation / "skills"
    skills.mkdir(exist_ok=True)
    requested = {child.name for child in skills.iterdir()}
    entries = {"config.yaml": f"config-{port}.yaml", "SOUL.md": "SOUL.md"}
    # A killed publisher may have installed a link before committing the ledger.
    installed = home / "skills"
    linked = _linked_skills(installed, current)
    legacy = home / ".aidev-pre-manifest-skills"
    migrate = not ledger.exists() and not linked and any(installed.iterdir())
    if migrate and (legacy.exists() or legacy.is_symlink()):
        raise ValueError("ambiguous legacy Hermes skills")
    for name in previous | requested | linked:
        entries[f"skills/{name}"] = f"skills/{name}"
    for name in ("aidev-runtime", "aidev-observe"):
        entries[f"plugins/{name}"] = f"plugins/{name}"
    cache = home / _MODELS_DEV_CACHE_FILE
    # Only a byte-identical previous platform seed is safe to rebuild.
    seed = _MODELS_DEV_CACHE_SEED.encode()
    if (
        cache.is_symlink()
        or not cache.exists()
        or (
            cache.is_file()
            and (not cache.stat().st_size or (cache.stat().st_size == len(seed) and cache.read_bytes() == seed))
        )
    ):
        _write_models_dev_cache_seed(generation / cache.name)
        entries[cache.name] = cache.name
    else:
        _validate_models_dev_cache(cache)

    # Only membership changes require volume writes. A single local rename
    # publishes the new contents for all unchanged paths after turns drain.
    changes = {}
    for name, relative in entries.items():
        path = home / name
        target = current / relative
        present = (generation / relative).exists()
        if migrate and name.startswith("skills/"):
            changes[path] = target
            continue
        if path.is_symlink():
            old_target = path.readlink()
            if name == "config.yaml" and old_target != target:
                local_config_port(old_target, current)
                changes[path] = target if present else None
                continue
            if old_target != target:
                raise ValueError("unexpected Hermes resource symlink")
            if present:
                continue
        elif path.exists():
            if name.startswith("skills/") and path.name not in previous:
                raise ValueError("Hermes skill already exists outside the snapshot")
            if name.startswith("plugins/") and not _platform_plugin(path, current):
                raise ValueError("unexpected Hermes plugin contents")
            if name in ("config.yaml", "SOUL.md") and not path.is_file():
                raise ValueError("invalid Hermes resource")
        elif not present:
            continue
        changes[path] = target if present else None

    if not changes and requested == previous and ledger.exists():
        switch.replace(current)
        return
    with tempfile.TemporaryDirectory(prefix=".hermes-install-", dir=home) as tmp:
        backup = Path(tmp)
        undo = []
        moved_legacy = False
        try:
            if migrate:
                installed.rename(legacy)
                moved_legacy = True
                installed.mkdir(mode=0o700)
            if requested != previous or not ledger.exists():
                changes[ledger] = None
            for index, (path, target) in enumerate(changes.items()):
                saved = backup / str(index)
                if path.is_symlink() or path.exists():
                    path.rename(saved)
                undo.append((path, saved))
                if path == ledger:
                    pending = backup / "manifest"
                    pending.write_text(json.dumps(sorted(requested)))
                    pending.replace(path)
                elif target is not None:
                    path.symlink_to(target)
            switch.replace(current)
        except BaseException:
            for path, saved in reversed(undo):
                path.unlink(missing_ok=True)
                if saved.is_symlink() or saved.exists():
                    saved.rename(path)
            if moved_legacy:
                if installed.exists():
                    installed.rmdir()
                legacy.rename(installed)
            raise


if __name__ == "__main__":
    if sys.argv[1:2] == ["--prepare-downgrade"]:
        prepare_downgrade(Path(sys.argv[2]), Path(sys.argv[3]))
    elif sys.argv[3:4] == ["--local"]:
        publish_local(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[4]), int(sys.argv[5]))
    else:
        install_from_snapshot(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:])
