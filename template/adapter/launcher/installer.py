"""离线安装和进程组检查。"""

import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

from packaging.version import Version

ROOT = Path("/app/adapter")


def installed_version(run):
    files = ("manifest.json",)
    if run.is_symlink() or not run.is_dir():
        raise ValueError("invalid installation")
    for name in files:
        path = run / name
        if not path.is_file() or path.resolve() != path or not path.stat().st_size:
            raise ValueError("invalid installation")
    return manifest_version(run)


def manifest_version(run):
    path = run / "manifest.json"
    if path.resolve() != path or path.stat().st_size > 4096:
        raise ValueError("invalid manifest path")
    manifest = json.loads(path.read_bytes(), object_pairs_hook=unique)
    version = manifest["version"]
    if not re.fullmatch(
        r"(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}(?:(?:a|b|rc)(?:0|[1-9]\d*))?",
        version,
        re.ASCII,
    ):
        raise ValueError("invalid version")
    if (
        type(manifest.get("launcher_contract_version")) is not int
        or type(manifest.get("schema_version")) is not int
        or manifest
        != {
            "schema_version": 1,
            "launcher_contract_version": 1,
            "version": version,
            "default_impl": "python",
        }
    ):
        raise ValueError("unsupported manifest")
    return version


def claim_group(root):
    """Supervisor 为每次启动新建进程组。旧组仍在时禁止启动第二个引擎。"""
    group = os.getpgrp()
    if group != os.getpid():
        raise RuntimeError("Adapter needs a dedicated process group")
    state = root / ".runner-group"
    if state.exists():
        previous = int(state.read_text())
        if previous <= 1:
            raise RuntimeError("invalid previous group")
        try:
            os.killpg(previous, 0)
        except ProcessLookupError:
            pass
        else:
            raise RuntimeError("previous Adapter process group still exists")
        uid = os.environ.get("AIDEV_ENGINE_UID")
        if uid and sys.platform == "linux":
            # 引擎可能自建会话。无法证明归属时隔离，不杀死未知进程。
            for proc in Path("/proc").glob("[0-9]*"):
                try:
                    if proc.stat().st_uid == int(uid):
                        raise RuntimeError("engine user still has live processes")
                except FileNotFoundError:
                    continue
    temp = state.with_suffix(".tmp")
    temp.write_text(str(group))
    temp.replace(state)


def record_start(root, now):
    state = root / ".starts"
    recent = json.loads(state.read_bytes()) if state.exists() else []
    recent = [ts for ts in recent if 0 <= now - ts < 300]
    if len(recent) >= 3:
        raise RuntimeError("Adapter restart limit reached")
    temp = state.with_suffix(".tmp")
    temp.write_text(json.dumps([*recent, now]))
    temp.replace(state)
    return len(recent)


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(json.dumps(data, sort_keys=True).encode())
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)


STARTUP = (
    "supervisord.conf",
    "launcher/__main__.py",
    "launcher/installer.py",
    "launcher/recovery.py",
    "launcher/diagnostics.py",
)


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate field")
    return dict(pairs)


def validate_archive(archive, version):
    entries = archive.infolist()
    names = set(archive.namelist())
    wheel = f"python/aidev_agent_adapter-{version}-py3-none-any.whl"
    deps = {n for n in names if re.fullmatch(r"python/deps/[A-Za-z0-9_][A-Za-z0-9_.+-]*[.]whl", n)}
    if (
        not re.fullmatch(r"[0-9]+(?:[.][0-9]+){2}(?:(?:a|b|rc)[0-9]+)?", version)
        or len(version) > 32
        or not deps
        or names != {*STARTUP, "manifest.json", wheel} | deps
        or len(entries) != len(names)
        or len(entries) > 512
        or sum(i.file_size for i in entries) > 256 * 1024**2
        or any(
            i.orig_filename != i.filename or stat.S_IFMT(i.external_attr >> 16) not in (0, stat.S_IFREG)
            for i in entries
        )
        or any(not 0 < archive.getinfo(n).file_size <= 256 * 1024 for n in STARTUP)
        or archive.getinfo("manifest.json").file_size > 4096
    ):
        raise ValueError("invalid Adapter archive")
    manifest = json.loads(archive.read("manifest.json"), object_pairs_hook=unique)
    if manifest != dict(version=version, schema_version=1, launcher_contract_version=1, default_impl="python") or any(
        type(manifest[k]) is not int for k in ("schema_version", "launcher_contract_version")
    ):
        raise ValueError("unsupported Adapter manifest")
    expanded = 0
    for name in [wheel, *deps]:
        with ZipFile(io.BytesIO(archive.read(name))) as package:
            paths = package.namelist()
            expanded += sum(i.file_size for i in package.infolist())
            if (
                expanded > 512 * 1024**2
                or not paths
                or len(set(paths)) != len(paths)
                or any(
                    i.orig_filename != i.filename
                    or stat.S_IFMT(i.external_attr >> 16) not in (0, stat.S_IFREG)
                    or "\\" in i.filename
                    or ":" in i.filename
                    or any(part in ("", ".", "..") for part in i.filename.split("/"))
                    for i in package.infolist()
                )
                or package.testzip()
            ):
                raise ValueError("unsafe wheel")
    return wheel, deps


def verified_archive(path, digest, stage):
    if path.is_symlink() or path.stat().st_size > 256 * 1024**2:
        raise ValueError("invalid archive")
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise ValueError("invalid archive digest")
        with ZipFile(source) as archive:
            if archive.getinfo("manifest.json").file_size > 4096:
                raise ValueError("invalid manifest")
            version = json.loads(archive.read("manifest.json"), object_pairs_hook=unique)["version"]
            wheel, deps = validate_archive(archive, version)
            if str(Version(version)) != version:
                raise ValueError("invalid version")
            archive.extractall(stage, members=["manifest.json", wheel, *deps])
    for name in [wheel, *deps]:
        with ZipFile(stage / name) as package:
            paths = package.namelist()
            dist, release, *_ = Path(name).name.split("-")
            keys = [path for path in paths if re.fullmatch(r"[^/]+[.]dist-info/METADATA", path)]
            if len(keys) != 1 or keys[0].lower() != f"{dist}-{release}.dist-info/metadata".lower():
                raise ValueError("invalid wheel metadata path")
            key = keys[0]
            if package.getinfo(key).file_size > 1024**2:
                raise ValueError("wheel metadata too large")
            meta = BytesParser().parsebytes(package.read(key))
            if (
                re.sub(r"[-_.]+", "_", meta["Name"]).lower() != dist.lower()
                or meta["Version"] != release
                or (name != wheel and dist.lower() == "aidev_agent_adapter")
            ):
                raise ValueError("invalid wheel metadata")
    return version, stage / wheel


def install_environment(root, stage, wheel, digest):
    # venv 内的脚本带有绝对路径，始终在最终位置创建。最后才发布安装标记。
    env = root / ".venv"
    if env.is_symlink():
        raise ValueError("unsafe Adapter environment")
    if env.exists():
        (env / ".digest").unlink(missing_ok=True)
        shutil.rmtree(env)
    clean = {"PATH": os.defpath, "PIP_CONFIG_FILE": os.devnull}
    subprocess.run(
        [sys.executable, "-I", "-m", "venv", str(env)],
        check=True,
        timeout=60,
        env=clean,
    )
    subprocess.run(
        [
            str(env / "bin/python"),
            "-I",
            "-m",
            "pip",
            "install",
            "--isolated",
            "--disable-pip-version-check",
            "--no-index",
            "--no-deps",
            "--no-compile",
            "--no-cache-dir",
            str(wheel),
            *map(str, sorted((stage / "python/deps").glob("*.whl"))),
        ],
        check=True,
        timeout=120,
        env=clean,
    )
    if not os.access(env / "bin/aidev-agent-adapter", os.X_OK):
        raise ValueError("missing Adapter CLI")
    atomic(env / ".digest", digest)


def ensure_environment(root):
    """损坏时禁止按缓存猜测版本。"""
    run = root / "run"
    version = installed_version(run)
    env = root / ".venv"
    digest = json.loads((run / ".digest").read_bytes())
    if not re.fullmatch("[a-f0-9]{64}", digest) or env.is_symlink():
        raise ValueError("invalid Adapter environment")
    site = env / f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
    if (
        os.access(env / "bin/python", os.X_OK)
        and os.access(env / "bin/aidev-agent-adapter", os.X_OK)
        and (site / "aidev_agent_adapter/cli.py").is_file()
        and (site / f"aidev_agent_adapter-{version}.dist-info/METADATA").is_file()
        and (env / ".digest").is_file()
        and (env / ".digest").read_bytes() == json.dumps(digest).encode()
    ):
        return
    raise ValueError("incomplete installation")


def install(root, archive, digest, expected=None):
    target = root / "run.next"
    target.mkdir()
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)
        version, wheel = verified_archive(archive, digest, stage)
        if expected and version != expected:
            raise ValueError("unexpected candidate")
        for name in ("manifest.json",):
            (stage / name).rename(target / name)
        install_environment(root, stage, wheel, digest)
    installed_version(target)
    atomic(target / ".digest", digest)
    return version


def probe(root, version):
    subprocess.run(
        [
            str(root / ".venv/bin/python"),
            "-I",
            "-c",
            "from importlib.metadata import version; import sys; assert version('aidev-agent-adapter') == sys.argv.pop(1); from aidev_agent_adapter.cli import main; main()",
            version,
            "serve",
            "--help",
        ],
        env={"PATH": os.defpath},
        check=True,
        timeout=30,
        stdout=subprocess.DEVNULL,
    )
