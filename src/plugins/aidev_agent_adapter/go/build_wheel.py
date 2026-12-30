"""Explicit host-platform build. The default hatch build stays Python-only."""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sysconfig
import tempfile
import tomllib
from pathlib import Path

from hatchling.builders.wheel import WheelBuilder

ROOT = Path(__file__).resolve().parent
ARCH = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64"}


def build(output: Path, version: str | None = None) -> str:
    project = (ROOT.parent / "pyproject.toml").read_text()
    metadata = tomllib.loads(project)["project"]
    version = version or metadata["version"]
    if len(version) > 32 or not re.fullmatch(
        r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}(?:(?:a|b|rc)(?:0|[1-9][0-9]*))?", version
    ):
        raise ValueError("invalid release version")
    system = platform.system().lower()
    if system not in {"darwin", "linux"}:
        raise ValueError("unsupported platform")
    env = {
        **os.environ,
        "GOARCH": ARCH[platform.machine()],
        "GOOS": system,
        "CGO_ENABLED": "1",
        "GOPROXY": "off",
        "GOWORK": "off",
        "GOFLAGS": "",
    }
    if system == "darwin":
        env.update(CC="clang", MACOSX_DEPLOYMENT_TARGET=sysconfig.get_platform().split("-")[1])
    tag = sysconfig.get_platform().replace("-", "_").replace(".", "_")
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        project = project.replace(f'version = "{metadata["version"]}"', f'version = "{version}"', 1)
        if tomllib.loads(project)["project"]["version"] != version:
            raise ValueError("wheel metadata version mismatch")
        (stage / "pyproject.toml").write_text(project)
        shutil.copyfile(ROOT.parent / "readme.md", stage / "readme.md")
        package = stage / "aidev_agent_adapter"
        source = ROOT.parent / package.name
        for path in source.rglob("*"):
            if path.suffix in {".py", ".js"} and path.is_file() and not path.is_symlink():
                dest = package / path.relative_to(source)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)
        native = package / "_native"
        native.mkdir()
        digests = {}
        for name in ("aidev-agent-adapter", "aidev-openclaw-adapter"):
            binary = native / name
            subprocess.run(
                [
                    "go",
                    "build",
                    "-trimpath",
                    "-buildvcs=false",
                    "-mod=readonly",
                    "-ldflags",
                    f"-X aidev/adapter/internal/runner.Version={version}",
                    "-o",
                    str(binary),
                    f"./cmd/{name}",
                ],
                cwd=ROOT,
                env=env,
                check=True,
            )
            if (
                subprocess.check_output([binary, "--version"], env={}, timeout=5, text=True).strip()
                != f"{name} {version}"
            ):
                raise ValueError("incorrect binary version")
            with binary.open("rb") as stream:
                digests[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        (native / "manifest.json").write_text(json.dumps({"version": version, "sha256": digests, "hermes_handoff": 1}))
        builder = WheelBuilder(str(stage))
        data = builder.get_default_build_data()
        data.update(tag=f"py3-none-{tag}", pure_python=False)
        return builder.build_standard(str(output.resolve()), **data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--version")
    args = parser.parse_args()
    build(args.output, args.version)
