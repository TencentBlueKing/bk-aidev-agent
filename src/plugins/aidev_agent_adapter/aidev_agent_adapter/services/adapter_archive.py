"""与 Launcher 和模板打包流水线对齐的首次发布契约。"""

import io
import json
import re
import stat
from zipfile import ZipFile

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
