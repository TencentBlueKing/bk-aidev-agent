"""Validate both commands before allowing a native wheel to replace the running adapter."""

import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path

COMMANDS = ("aidev-agent-adapter", "aidev-openclaw-adapter")


def verify(package: Path, target: str) -> Path:
    root = package / "_native"
    manifest = root / "manifest.json"
    if root.is_symlink() or manifest.is_symlink() or not manifest.is_file():
        raise ValueError("missing native manifest")
    data = json.loads(manifest.read_bytes())
    if data["version"] != target or set(data["sha256"]) != set(COMMANDS):
        raise ValueError("wrong native release")
    for name in COMMANDS:
        binary = root / name
        mode = binary.lstat().st_mode
        if not stat.S_ISREG(mode) or mode & 0o022 or not os.access(binary, os.X_OK):
            raise ValueError("unsafe binary")
        with binary.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != data["sha256"][name]:
                raise ValueError("invalid binary digest")
    for name in COMMANDS:
        result = subprocess.run(
            [root / name, "--version"], cwd=root, env={}, capture_output=True, check=True, timeout=5
        )
        if result.stdout != f"{name} {target}\n".encode():
            raise ValueError("invalid running version")
    return root
