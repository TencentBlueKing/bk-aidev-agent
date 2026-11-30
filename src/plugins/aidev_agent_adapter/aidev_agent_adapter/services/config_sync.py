"""配置先完整构建，再发布版本快照。消费端固定快照路径，更新不扰动运行。"""

import asyncio
import fcntl
import hashlib
import io
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from ..api.platform import PlatformClient
from ..exceptions import PlatformError
from ..packages.storage import directory_fd, private_directory, write_private
from ..protocols.models import Bundle, Settings
from ..runtimes.base import NAME
from ..runtimes.openclaw.spec import OpenClawSpec
from ..runtimes.specs import get_runtime_spec

AGENT_VOLUME = Path("/app/.storage/agent")
_READ_CHUNK_SIZE = 65536


def _read_bounded_entry(archive: zipfile.ZipFile, item: zipfile.ZipInfo, remaining: int) -> bytes:
    buf = bytearray()
    with archive.open(item) as source:
        while chunk := source.read(_READ_CHUNK_SIZE):
            if len(buf) + len(chunk) > remaining:
                raise ValueError("Skill archive exceeds extraction limits")
            buf.extend(chunk)
    return bytes(buf)


def unpack_skill(data: bytes, destination: Path, limit: int) -> None:
    """只支持平台 ZIP 包；拒绝链接、路径穿越、重复项与展开炸弹（按实际解压字节限额）。"""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        files = [item for item in archive.infolist() if not item.is_dir()]
        if len(files) > 4096 or sum(item.file_size for item in files) > limit:
            raise ValueError("Skill archive exceeds extraction limits")
        paths = [PurePosixPath(item.filename) for item in files]
        for item, path in zip(files, paths, strict=True):
            mode = item.external_attr >> 16
            if (
                "\x00" in item.filename
                or path.is_absolute()
                or ".." in path.parts
                or "\\" in item.filename
                or ":" in item.filename
                or not path.parts
                or stat.S_ISLNK(mode)
                or stat.S_IFMT(mode) not in (0, stat.S_IFREG)
            ):
                raise ValueError("unsafe Skill archive entry")
        prefix = None
        if PurePosixPath("SKILL.md") not in paths:
            roots = {path.parts[0] for path in paths}
            if len(roots) != 1 or PurePosixPath(next(iter(roots)), "SKILL.md") not in paths:
                raise ValueError("Skill archive must contain a single SKILL.md root")
            prefix = next(iter(roots))
        seen: set[str] = set()
        remaining = limit
        for item, path in zip(files, paths, strict=True):
            relative = path.relative_to(prefix) if prefix else path
            key = str(relative).casefold()
            if key in seen:
                raise ValueError("duplicate Skill archive entry")
            seen.add(key)
            content = _read_bounded_entry(archive, item, remaining)
            remaining -= len(content)
            target = destination / relative
            write_private(target, content)
            if (item.external_attr >> 16) & 0o100:
                target.chmod(0o700)  # retain owner execute only, never group/world/setuid bits
        if not (destination / "SKILL.md").read_text(encoding="utf-8").strip():
            raise ValueError("empty SKILL.md")


def render_mcp(servers: dict[str, dict[str, Any]], engine: str) -> dict[str, dict[str, Any]]:
    return get_runtime_spec(engine).render_mcp(servers)


@dataclass(frozen=True)
class Snapshot:
    path: Path
    revision: str
    engine: str
    engine_config: Path | None = None

    @property
    def workspace(self) -> Path:
        return self.path / "workspace"

    @property
    def environment(self) -> dict[str, str]:
        return get_runtime_spec(self.engine).snapshot_environment(self.path, self.engine_config)


class ConfigSynchronizer:
    def __init__(self, settings: Settings, platform: PlatformClient):
        self.settings = settings
        self.platform = platform
        self.spec = get_runtime_spec(settings.engine)
        self.mounted_openclaw = settings.mounted_storage and isinstance(self.spec, OpenClawSpec)
        root = settings.root
        if self.mounted_openclaw:
            root = OpenClawSpec.agent_dir.parent / ".agent-config"
            if (
                not root.is_dir()
                or not OpenClawSpec.agent_dir.is_symlink()
                or (OpenClawSpec.agent_dir.readlink() != root / "current")
            ):
                raise ValueError("OpenClaw sandbox image requires /app/agent linked to /app/.agent-config/current")
        self.root = private_directory(root)
        self._lock = asyncio.Lock()

    async def sync(self) -> Snapshot:
        async with self._lock:
            # flock serializes publishers across processes, acquired without blocking the event loop.
            lock_flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
            lock_fd = os.open(self.root / ".sync.lock", lock_flags, 0o600)
            with os.fdopen(lock_fd, "a", encoding="utf-8") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise RuntimeError("configuration sync already in progress") from None
                owner = self.root / "owner.json"
                if owner.is_symlink():
                    raise ValueError("invalid configuration owner file")
                if owner.exists():
                    if json.loads(owner.read_text(encoding="utf-8")).get("identity") != self.settings.identity:
                        raise ValueError("configuration identity mismatch; use a separate instance directory")
                else:
                    write_private(owner, json.dumps({"identity": self.settings.identity}))
                bundle = await self.platform.fetch()
                shared = self._shared_workspace()
                packages = []
                if not self.mounted_openclaw or shared is None:
                    packages = [(skill, await self.platform.download(skill)) for skill in bundle.skills]
                return self._publish(bundle, packages, shared)

    def _shared_workspace(self) -> Path | None:
        if not self.settings.mounted_storage or self.platform.preview_config is not None:
            return None
        shared = (AGENT_VOLUME / "current").resolve(strict=True)
        if shared.parent != AGENT_VOLUME / "revisions" or not re.fullmatch(r"[a-f0-9]{64}", shared.name):
            raise PlatformError("invalid platform resource revision")
        manifest = yaml.safe_load((shared / "agent.yaml").read_text(encoding="utf-8"))
        if (manifest["tenant_id"], manifest["agent_code"], manifest["version"]) != (
            self.settings.tenant_id,
            self.settings.agent_code,
            self.settings.version,
        ):
            raise PlatformError("platform resource revision belongs to a different agent or version")
        return shared

    def _compute_revision(self, bundle: Bundle, packages: list[tuple[dict, bytes]], shared: Path | None) -> str:
        # Avoid storing signed artifact URLs in metadata or fingerprint; archive digest suffices.
        identity: dict[str, Any] = {
            "renderer_version": 2,
            "agent_code": bundle.agent_code,
            "version": bundle.version,
            "tenant": self.settings.tenant_id,
            "engine": self.settings.engine,
            "prompt": bundle.prompt,
            "mcp": bundle.mcp_servers,
            "native": self.settings.native_config,
            "skills": [
                (s["id"], s["version"], s.get("skill_code"), hashlib.sha256(b).hexdigest()) for s, b in packages
            ],
        }
        if shared:
            identity["resource_revision"] = shared.name
        if bundle.model_code:
            identity["model"] = [self.settings.openclaw_model_provider, bundle.model_code]
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode("utf-8")).hexdigest()

    def _publish(self, bundle: Bundle, packages: list[tuple[dict, bytes]], shared: Path | None) -> Snapshot:
        stage = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.root))
        try:
            revision = self._compute_revision(bundle, packages, shared)
            final = self.root / revision
            self._render(stage, final, bundle, packages, shared)
            write_private(
                stage / "manifest.json",
                json.dumps(
                    {
                        "revision": revision,
                        "version": bundle.version,
                        "agent_code": bundle.agent_code,
                        "engine": self.settings.engine,
                    }
                ),
            )
            if final.exists():
                if final.is_symlink():
                    raise ValueError("invalid snapshot path")
                self._verify_managed_files(stage, final)
            else:
                stage.rename(final)
            temporary_link = self.root / ".next"
            temporary_link.unlink(missing_ok=True)
            temporary_link.symlink_to(final.name, target_is_directory=True)
            os.replace(temporary_link, self.root / "current")
            with directory_fd(self.root) as descriptor:
                os.fsync(descriptor)
            engine_config = OpenClawSpec.agent_dir / "openclaw.json" if self.mounted_openclaw else None
            return Snapshot(final, revision, self.settings.engine, engine_config)
        finally:
            if stage.exists():
                shutil.rmtree(stage)

    def _verify_managed_files(self, stage: Path, final: Path) -> None:
        managed = [*self.spec.managed_files(), "manifest.json"]
        if self.mounted_openclaw:
            managed = ["manifest.json", "openclaw.json", "mcp.json", "AGENTS.md", "SOUL.md", "skills", "plugins"]
        for name in managed:
            expected, actual = stage / name, final / name
            if any(part.is_symlink() for part in (actual, *actual.parents)):
                raise ValueError("managed snapshot was modified: symlink")
            if expected.exists() != actual.exists():
                raise ValueError("managed snapshot was modified")
            if not expected.exists():
                continue
            expected_paths = {Path("."): expected, **{p.relative_to(expected): p for p in expected.rglob("*")}}
            actual_paths = {Path("."): actual, **{p.relative_to(actual): p for p in actual.rglob("*")}}
            if expected_paths.keys() != actual_paths.keys():
                raise ValueError("managed snapshot was modified")
            for relative, source in expected_paths.items():
                target = actual_paths[relative]
                if target.is_symlink() or source.is_dir() != target.is_dir() or source.is_file() != target.is_file():
                    raise ValueError("managed snapshot was modified")
                if source.is_file() and (
                    source.read_bytes() != target.read_bytes()
                    or stat.S_IMODE(source.stat().st_mode) != stat.S_IMODE(target.stat().st_mode)
                ):
                    raise ValueError("managed snapshot was modified")

    def _render(
        self, stage: Path, final: Path, bundle: Bundle, packages: list[tuple[dict, bytes]], shared: Path | None
    ) -> None:
        if self.mounted_openclaw:
            if shared is not None:
                for name in ("AGENTS.md", "SOUL.md", "skills", "plugins"):
                    self._copy_published_resource(shared / name, stage / name)
            elif bundle.prompt is not None:
                write_private(stage / "AGENTS.md", bundle.prompt)
            skills_dir = stage / "skills"
        else:
            (stage / "workspace").mkdir(mode=0o700)
            if bundle.prompt is not None:
                write_private(self.spec.prompt_path(stage), bundle.prompt)
            skills_dir = self.spec.skills_dir(stage)
        for skill, data in packages:
            name = skill.get("skill_code", "")
            if not NAME.fullmatch(name) or (skills_dir / name).exists():
                raise PlatformError("invalid or duplicate Skill code")
            unpack_skill(data, skills_dir / name, self.settings.max_download_bytes)
        servers = self.spec.render_mcp(bundle.mcp_servers)
        self.spec.render_config(stage, final, self.settings, bundle, servers, shared)

    @classmethod
    def _copy_published_resource(cls, source: Path, target: Path) -> None:
        """从固定的已发布资源版本复制文件，拒绝越出卷中快照的链接。"""
        if source.is_symlink():
            raise PlatformError("unexpected symlink in published agent resource")
        if source.is_dir():
            target.mkdir(mode=0o700)
            for item in source.iterdir():
                cls._copy_published_resource(item, target / item.name)
        elif source.is_file():
            write_private(target, source.read_bytes())
            if source.stat().st_mode & stat.S_IXUSR:
                target.chmod(0o700)
        elif source.exists():
            raise PlatformError("unexpected file type in published agent resource")
