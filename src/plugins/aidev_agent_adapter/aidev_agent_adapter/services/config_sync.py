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
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from opentelemetry import trace

from .builtin_mcp import BUILTIN_NAME, BuiltinRoute
from .platform import PlatformConfigService
from .references import ReferenceTurns
from ..exceptions import PlatformError
from ..packages.isolation import engine_identity, reclaim_adapter_directory
from ..packages.storage import (
    PROJECT_WORKSPACE,
    directory_fd,
    engine_writable_directory,
    private_directory,
    write_private,
)
from ..protocols.models import Bundle, GenerationOptions, Settings
from ..runtimes.base import NAME
from ..runtimes.driver import all_runtime_subdirs, get_engine_driver
from ..runtimes.specs import get_runtime_spec
from ..telemetry.startup import startup_span

tracer = trace.get_tracer(__name__)
AGENT_VOLUME = Path("/app/.storage/agent")
_ENGINE_RUNTIME_SUBDIRS = all_runtime_subdirs()
_READ_CHUNK_SIZE = 65536
MAX_SKILL_UNPACK_BYTES = 40 * 1024 * 1024 * 10  # 400 MiB，与平台 MAX_ZIP_SIZE * MAX_ZIP_UNCOMPRESSED_RATIO 对齐
_SECRET_HEADER_NAMES = frozenset({"x-bkapi-authorization", "authorization", "x-api-key", "x-agent-access-token"})


def _sanitize_mcp_for_revision(mcp_servers: dict[str, dict[str, Any]], secret_token: str) -> dict[str, dict[str, Any]]:
    """计算配置 revision 哈希前剥离明文凭据，避免 access_token 轮换引起伪配置变更或凭据熵进入快照目录名。"""
    sanitized: dict[str, dict[str, Any]] = {}
    for name, server in mcp_servers.items():
        if not isinstance(server, dict):
            sanitized[name] = server
            continue
        cleaned = dict(server)
        headers = server.get("headers")
        if isinstance(headers, dict):
            cleaned_headers: dict[str, Any] = {}
            for key, value in headers.items():
                key_lower = key.lower() if isinstance(key, str) else ""
                if key_lower in _SECRET_HEADER_NAMES or (
                    secret_token and isinstance(value, str) and secret_token in value
                ):
                    cleaned_headers[key] = "<redacted>"
                else:
                    cleaned_headers[key] = value
            cleaned["headers"] = cleaned_headers
        sanitized[name] = cleaned
    return sanitized


def _read_bounded_entry(archive: zipfile.ZipFile, item: zipfile.ZipInfo, remaining: int) -> bytes:
    buf = bytearray()
    with archive.open(item) as source:
        while chunk := source.read(_READ_CHUNK_SIZE):
            if len(buf) + len(chunk) > remaining:
                raise ValueError("Skill archive exceeds extraction limits")
            buf.extend(chunk)
    return bytes(buf)


def unpack_skill(data: bytes, destination: Path, limit: int = MAX_SKILL_UNPACK_BYTES) -> None:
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
    model_code: str | None = None
    mcp_routes: dict = field(default_factory=dict, repr=False, compare=False)
    skill_env: dict[str, str] = field(default_factory=dict, repr=False, kw_only=True)
    skill_versions: tuple[tuple[str, str, str], ...] = field(default=(), repr=False)
    # 仅在内存中随快照换代和回滚，不从引擎可写的运行目录读取预期值。
    framework_system_prompt: str | None = field(default=None, repr=False)
    expected_prompt: str | None = field(default=None, repr=False, compare=False)
    fallback_model: str | None = None
    support_vision: bool = False
    fallback_vision_model: str | None = None
    generation_options: GenerationOptions = field(default_factory=GenerationOptions)
    agent_id: str | None = None
    agent_name: str | None = None
    agent_type: str | None = None
    service_catalogue: str | None = None
    updated_by: str | None = None
    agent_description: str | None = None
    mcp_tool_bindings: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False, compare=False)

    @property
    def workspace(self) -> Path:
        return self.path / "workspace"

    @property
    def environment(self) -> dict[str, str]:
        return get_runtime_spec(self.engine).snapshot_environment(self.path, self.engine_config)


class ConfigSynchronizer:
    def __init__(self, settings: Settings, platform: PlatformConfigService):
        self.settings = settings
        self.platform = platform
        self.spec = get_runtime_spec(settings.engine)
        self.driver = get_engine_driver(settings.engine)
        self.mounted_layout = settings.mounted_storage and self.spec.agent_dir is not None
        # 沙箱与独立 CLI 的快照布局分离。引擎可写的 home、缓存、旧 current
        # 都不是配置同步器的资产，不能递归接管整个 settings.root。
        root = settings.root
        self.direct_layout = settings.mounted_storage
        if self.mounted_layout:
            agent_dir = self.spec.agent_dir
            if agent_dir.is_symlink():
                # 仅保留旧 OpenClaw 镜像的入口兼容。新镜像使用普通目录。
                self.direct_layout = False
                root = agent_dir.parent / ".agent-config"
                if settings.ephemeral_state or not root.is_dir() or agent_dir.readlink() != root / "current":
                    raise ValueError("unsupported agent workspace layout for this sandbox")
            else:
                # Keep the workspace inode stable; the Runner drains a generation before reconfiguring it.
                root = agent_dir
        elif self.direct_layout:
            root = settings.root / "runtime"
        if any(parent.is_symlink() for parent in root.absolute().parents):
            raise ValueError("symlinked configuration parent is not allowed")
        excluded = set() if self.direct_layout else {*all_runtime_subdirs(), "engine-storage"}
        if self.mounted_layout and self.direct_layout and not root.is_symlink():
            # 旧 .revisions 布局由 _install_agent_files 在锁内整体替换。
            # 不沿链接收回权限，也不允许任意目标混入白名单。
            legacy = root / ".revisions"
            if not legacy.is_symlink() and legacy.is_dir():
                links = {
                    name
                    for name in self._mounted_names()
                    if (root / name).is_symlink() and (root / name).readlink() == Path(".revisions/current") / name
                }
                if links:
                    excluded.update(links | {".revisions"})
        reclaim_adapter_directory(root, exclude_names=excluded)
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
                shared = None if self.settings.config_source == "agent_info" else self._shared_workspace()
                if self.settings.source_revision and self.settings.config_source != "agent_info":
                    manifest = yaml.safe_load((shared / "agent.yaml").read_text(encoding="utf-8"))
                    private = (self.platform.preview_config or {}).get("mcp_server_config") or {}
                    public = json.loads((shared / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]
                    servers = private.get("mcpServers") or {}
                    if public.keys() != servers.keys() or any(
                        public[name]["url"] != servers[name].get("url") for name in public
                    ):
                        raise PlatformError("MCP configuration does not match resource revision")
                    self.platform.preview_config = {
                        "allowed_access": True,
                        "agent_code": self.settings.agent_app_code,
                        "prompt_setting": {**manifest["model"], "content": []},
                        "mcp_server_config": private,
                    }
                bundle = await self.platform.fetch()
                packages: list[tuple[dict, bytes]] = []
                volume_skills: list[tuple[dict, Path, str]] = []
                if self.settings.config_source == "agent_info" and bundle.skills:
                    with tempfile.TemporaryDirectory(prefix=".skills-", dir=self.root) as scratch:
                        volume_skills = await self._resolve_volume_skills(bundle.skills, Path(scratch))
                        env = await self.fingerprint_skills(
                            self.platform,
                            bundle.skills,
                            {skill["skill_code"]: digest for skill, _, digest in volume_skills},
                        )
                        return replace(self._publish(bundle, packages, shared, volume_skills), skill_env=env)
                if self.settings.config_source != "agent_info" and (not self.mounted_layout or shared is None):
                    packages = [(skill, await self.platform.download(skill)) for skill in bundle.skills]
                return self._publish(bundle, packages, shared, volume_skills)

    async def _resolve_volume_skills(self, skills: list[dict[str, Any]], scratch: Path) -> list[tuple[dict, Path, str]]:
        """优先读取只读卷中的最新版本目录（skills/<skill_code>/）；不可见时直接从下载接口安装最新版本。"""
        skills_root = AGENT_VOLUME / "skills"
        seen: set[str] = set()
        resolved: list[tuple[dict, Path, str]] = []
        for skill in skills:
            code = skill.get("skill_code", "")
            pinned_version = (skill.get("version") or "").strip() if isinstance(skill.get("version"), str) else ""
            if not NAME.fullmatch(code) or code in seen:
                raise PlatformError("invalid or duplicate Skill code")
            seen.add(code)
            attrs = {"aidev.skill.code": code}
            with startup_span(tracer, "adapter.skill.visibility", attributes=attrs) as span:
                visible = False
                skill_dir = skills_root / code
                volume_version = ""
                for attempt, delay in enumerate((0, 0.1, 0.3), start=1):
                    if delay:
                        await asyncio.sleep(delay)
                    span.set_attribute("aidev.skill.checks", attempt)
                    if self._skill_visible(skill_dir):
                        volume_version = self._volume_skill_version(code)
                        # 无版本标记时无法匹配 Skill Detail，等待卷就绪后仍缺失则走绑定下载。
                        if volume_version and (not pinned_version or volume_version == pinned_version):
                            span.set_attributes({"aidev.skill.visible": True, "aidev.skill.source": "volume"})
                            visible = True
                            break
                if visible:
                    skill["version"] = pinned_version or volume_version
                    staged_dir = scratch / code
                    self._copy_published_resource(skill_dir, staged_dir)
                    skill_dir = staged_dir
                else:
                    span.set_attributes({"aidev.skill.visible": False, "aidev.skill.source": "download"})
                    skill_dir = scratch / code
                    with startup_span(
                        tracer, "adapter.skill.download", kind=trace.SpanKind.CLIENT, attributes=attrs
                    ) as download:
                        async with asyncio.timeout(60):
                            content = await self.platform.download_bound_skill(skill, download)
                        unpack_skill(content, skill_dir, MAX_SKILL_UNPACK_BYTES)
            resolved.append((skill, skill_dir, self.skill_digest(skill_dir)))
        return resolved

    @staticmethod
    def skill_digest(skill_dir: Path) -> str:
        digest = hashlib.sha256()
        for entry in sorted(skill_dir.rglob("*")):
            if entry.is_symlink() or not (entry.is_file() or entry.is_dir()):
                raise PlatformError("invalid entry in agent volume skill")
            checksum = None
            if entry.is_file():
                with entry.open("rb") as stream:
                    checksum = hashlib.file_digest(stream, "sha256").hexdigest()
            digest.update(
                json.dumps([entry.relative_to(skill_dir).as_posix(), checksum, entry.stat().st_mode & 0o777]).encode()
            )
        return digest.hexdigest()

    @classmethod
    async def fingerprint_skills(cls, client, skills, installed=None) -> dict[str, str]:
        """安装时必须取得精确版本环境，只有复用探测允许降级至完整重载。"""
        settings = client.settings
        if not skills or (installed is None and not settings._effective_config):
            return {}
        merged = {}
        try:
            values = []
            for skill in skills:
                code = skill["skill_code"]
                if not NAME.fullmatch(code) or not skill.get("id"):
                    raise PlatformError("invalid Skill identity")
                if installed is None:
                    directory = AGENT_VOLUME / "skills" / code
                    if not cls._skill_visible(directory):
                        raise PlatformError("unavailable Skill")
                    digest = await asyncio.to_thread(cls.skill_digest, directory)
                    version = cls._volume_skill_version(code)
                else:
                    digest = installed[code]
                    version = skill.get("version")
                if not version:
                    raise PlatformError("unknown Skill version")
                detail = await client.api.skill_detail(skill["id"], version, settings.version)
                envs = (detail.get("sandbox") or {}).get("envs")
                if (detail.get("id"), detail.get("skill_code"), detail.get("version")) != (
                    skill["id"],
                    code,
                    version,
                ) or not isinstance(envs, dict):
                    raise PlatformError("unknown Skill environment")
                merge_skill_env(merged, envs, settings.engine_env)
                values.append((code, version, digest, envs))
            if not settings._effective_config:
                return merged
            settings._effective_config["skill_environment"] = hashlib.sha256(
                json.dumps(values, sort_keys=True).encode()
            ).hexdigest()
            return merged
        except Exception:
            settings._effective_config = None
            if installed is not None:
                raise
            return {}

    @staticmethod
    def _volume_skill_version(code: str) -> str:
        versions_root = AGENT_VOLUME / ".skill-versions"
        marker = versions_root / code
        if versions_root.is_symlink() or marker.is_symlink():
            raise PlatformError("unexpected symlink in agent volume skills")
        try:
            return marker.read_text(encoding="utf-8").strip() if marker.is_file() else ""
        except OSError:
            return ""

    @staticmethod
    def _skill_visible(directory: Path) -> bool:
        manifest = directory / "SKILL.md"
        for path in (AGENT_VOLUME, directory.parent, directory, manifest):
            if path.is_symlink():
                raise PlatformError("unexpected symlink in agent volume skills")
        try:
            return directory.is_dir() and manifest.is_file() and bool(manifest.read_text(encoding="utf-8").strip())
        except FileNotFoundError:
            return False

    def _shared_workspace(self) -> Path | None:
        root = AGENT_VOLUME
        if self.settings.source_revision:
            root = root / "preview"
            shared = (root / "revisions" / self.settings.source_revision).resolve(strict=True)
            if shared.name != self.settings.source_revision:
                raise PlatformError("unexpected preview resource revision")
        elif self.settings.mounted_storage and self.platform.preview_config is None:
            shared = (root / "current").resolve(strict=True)
        else:
            return None
        if shared.parent != root / "revisions" or not re.fullmatch(r"[a-f0-9]{64}", shared.name):
            raise PlatformError("invalid platform resource revision")
        if self.settings.source_revision:
            digest = hashlib.sha256()
            for entry in sorted(shared.rglob("*")):
                if entry.is_symlink() or not (entry.is_file() or entry.is_dir()):
                    raise PlatformError("invalid entry in pinned agent revision")
                checksum = None
                if entry.is_file():
                    with entry.open("rb") as stream:
                        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
                digest.update(
                    json.dumps([entry.relative_to(shared).as_posix(), checksum, entry.stat().st_mode & 0o777]).encode()
                )
            if digest.hexdigest() != self.settings.source_revision:
                raise PlatformError("agent revision checksum mismatch")
        manifest = yaml.safe_load((shared / "agent.yaml").read_text(encoding="utf-8"))
        if (manifest["tenant_id"], manifest["agent_code"], manifest["version"]) != (
            self.settings.tenant_id,
            self.settings.agent_code,
            self.settings.version,
        ):
            raise PlatformError("platform resource revision belongs to a different agent or version")
        return shared

    def _compute_revision(
        self,
        bundle: Bundle,
        packages: list[tuple[dict, bytes]],
        shared: Path | None,
        volume_skills: list[tuple[dict, Path, str]] | None = None,
    ) -> str:
        # Avoid storing signed artifact URLs or plaintext tokens in metadata or fingerprint; archive digest suffices.
        secret_token = self.settings.access_token.get_secret_value()
        identity: dict[str, Any] = {
            "renderer_version": 3 if self.mounted_layout else 2,
            "agent_code": bundle.agent_code,
            "version": bundle.version,
            "tenant": self.settings.tenant_id,
            "engine": self.settings.engine,
            "framework_system_prompt": bundle.framework_system_prompt,
            "prompt": bundle.prompt,
            "mcp": _sanitize_mcp_for_revision(bundle.mcp_servers, secret_token),
            "native": self.settings.native_config,
            "skills": [
                (s["id"], s["version"], s.get("skill_code"), hashlib.sha256(b).hexdigest()) for s, b in packages
            ],
        }
        identity.update(self.driver.revision_identity_extras(self.settings))
        if volume_skills:
            identity["volume_skills"] = [
                (s.get("id"), s["version"], s["skill_code"], digest) for s, _path, digest in volume_skills
            ]
        if shared:
            identity["resource_revision"] = shared.name
        if bundle.model_code:
            identity["model"] = [self.settings.openclaw_model_provider, bundle.model_code]
        if bundle.runtime_generation is not None:
            identity["runtime_generation"] = bundle.runtime_generation
            identity["runtime_knowledge"] = bundle.runtime_knowledge
            identity["knowledge_summary"] = bundle.knowledge_summary
            identity["runtime_tools"] = bundle.runtime_tools
        if options := bundle.generation_options.model_dump(exclude_none=True):
            identity["generation_options"] = options
        if bundle.fallback_model:
            identity["fallback_model"] = bundle.fallback_model
        if bundle.support_vision:
            identity["support_vision"] = True
        if bundle.fallback_vision_model:
            identity["fallback_vision_model"] = bundle.fallback_vision_model
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode("utf-8")).hexdigest()

    def _publish(
        self,
        bundle: Bundle,
        packages: list[tuple[dict, bytes]],
        shared: Path | None,
        volume_skills: list[tuple[dict, Path, str]] | None = None,
    ) -> Snapshot:
        stage = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.root))
        try:
            revision = self._compute_revision(bundle, packages, shared, volume_skills)
            final = self.root if self.direct_layout else self.root / revision
            self._render(stage, final, bundle, packages, shared, volume_skills or [])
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
            routes = {}
            if self.driver.supports_mcp_routes():
                routes = {
                    name: server
                    for name, server in bundle.mcp_servers.items()
                    if self.driver.requires_mcp_proxy(server)
                }
            if bundle.runtime_generation is not None:
                routes[BUILTIN_NAME] = BuiltinRoute(
                    self.settings,
                    bundle.runtime_generation,
                    ReferenceTurns() if bundle.runtime_knowledge else None,
                    knowledge=bundle.runtime_knowledge,
                    knowledge_summary=bundle.knowledge_summary,
                    has_tools=bundle.runtime_tools,
                )
            mcp_tool_bindings = {
                name: {
                    "transport": server.get("transport") or "unknown",
                    "selected_tools": list(server["selected_tools"]),
                }
                for name, server in bundle.mcp_servers.items()
                if isinstance(server, dict) and isinstance(server.get("selected_tools"), list)
            }
            expected_prompt = (bundle.prompt or "").strip() or None
            if self.direct_layout:
                self._install_agent_files(stage)
                return Snapshot(
                    final,
                    revision,
                    self.settings.engine,
                    final / self.spec.mounted_config_name if self.mounted_layout else None,
                    bundle.model_code,
                    routes,
                    framework_system_prompt=bundle.framework_system_prompt,
                    expected_prompt=expected_prompt,
                    fallback_model=bundle.fallback_model,
                    support_vision=bundle.support_vision,
                    fallback_vision_model=bundle.fallback_vision_model,
                    generation_options=bundle.generation_options,
                    agent_id=bundle.agent_id,
                    agent_name=bundle.agent_name,
                    agent_type=bundle.agent_type,
                    service_catalogue=bundle.service_catalogue,
                    updated_by=bundle.updated_by,
                    agent_description=bundle.agent_description,
                    mcp_tool_bindings=mcp_tool_bindings,
                    skill_versions=tuple(
                        sorted(
                            (skill["skill_code"], skill["version"], digest) for skill, _, digest in volume_skills or []
                        )
                    ),
                )
            if final.exists():
                if final.is_symlink():
                    raise ValueError("invalid snapshot path")
                self._verify_managed_files(stage, final)
            else:
                stage.rename(final)
            self._activate_revision(final)
            engine_config = self.spec.agent_dir / self.spec.mounted_config_name if self.mounted_layout else None
            return Snapshot(
                final,
                revision,
                self.settings.engine,
                engine_config,
                bundle.model_code,
                routes,
                framework_system_prompt=bundle.framework_system_prompt,
                expected_prompt=expected_prompt,
                fallback_model=bundle.fallback_model,
                support_vision=bundle.support_vision,
                fallback_vision_model=bundle.fallback_vision_model,
                generation_options=bundle.generation_options,
                agent_id=bundle.agent_id,
                agent_name=bundle.agent_name,
                agent_type=bundle.agent_type,
                service_catalogue=bundle.service_catalogue,
                updated_by=bundle.updated_by,
                agent_description=bundle.agent_description,
                mcp_tool_bindings=mcp_tool_bindings,
            )
        finally:
            if stage.exists():
                shutil.rmtree(stage)

    def _install_agent_files(self, stage: Path) -> None:
        """Replace just the managed entries under the sync lock. Keep the old files until commit."""
        names = self._mounted_names()
        revisions = self.root / ".revisions"
        if self.mounted_layout and (revisions.exists() or revisions.is_symlink()):
            # Only retire the layout installed by the previous adapter image.
            if (
                revisions.is_symlink()
                or not revisions.is_dir()
                or not any(
                    (self.root / name).is_symlink()
                    and (self.root / name).readlink() == Path(".revisions/current") / name
                    for name in names
                )
            ):
                raise ValueError("unexpected legacy agent configuration directory")
            names.append(".revisions")
        for name in names:
            target = self.root / name
            if target.is_symlink() and (
                ".revisions" not in names or target.readlink() != Path(".revisions/current") / name
            ):
                raise ValueError("unexpected symlink in managed agent configuration")
        with tempfile.TemporaryDirectory(prefix=".previous-", dir=self.root) as tmp:
            backup = Path(tmp)
            moved, installed = [], []
            try:
                for name in names:
                    target = self.root / name
                    if target.exists() or target.is_symlink():
                        target.rename(backup / name)
                        moved.append(name)
                    source = stage / name
                    if source.exists():
                        source.rename(target)
                        installed.append(name)
                with directory_fd(self.root) as descriptor:
                    os.fsync(descriptor)
            except OSError:
                for name in reversed(installed):
                    (self.root / name).rename(stage / name)
                for name in reversed(moved):
                    (backup / name).rename(self.root / name)
                raise

    def capture_applied(self, snapshot: Snapshot, checkpoint: Path) -> Path | None:
        """Copy only rendered assets of the applied direct layout before its engine starts."""
        if not self.direct_layout:
            return None
        if snapshot.path != self.root:
            raise ValueError("rollback snapshot belongs to another configuration")
        checkpoint.mkdir(mode=0o700)
        for name in self._mounted_names():
            source = snapshot.path / name
            if source.exists() or source.is_symlink():
                self._copy_published_resource(source, checkpoint / name)
        return checkpoint

    def restore_applied(self, snapshot: Snapshot, checkpoint: Path | None) -> Snapshot:
        """Restore an already rendered generation; never re-resolve the draft or Skills."""
        lock_flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        lock_fd = os.open(self.root / ".sync.lock", lock_flags, 0o600)
        with os.fdopen(lock_fd, "a", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("configuration sync already in progress") from None
            if self.direct_layout:
                if checkpoint is None or snapshot.path != self.root:
                    raise ValueError("applied rollback snapshot unavailable")
                manifest = checkpoint / "manifest.json"
                if (
                    manifest.is_symlink()
                    or not manifest.is_file()
                    or json.loads(manifest.read_bytes())["revision"] != snapshot.revision
                ):
                    raise ValueError("applied rollback snapshot unavailable")
                with tempfile.TemporaryDirectory(prefix=".rollback-", dir=self.root) as directory:
                    stage = Path(directory)
                    for name in self._mounted_names():
                        source = checkpoint / name
                        if source.exists() or source.is_symlink():
                            self._copy_published_resource(source, stage / name)
                    self._install_agent_files(stage)
            else:
                if (
                    snapshot.path != self.root / snapshot.revision
                    or snapshot.path.is_symlink()
                    or not snapshot.path.is_dir()
                ):
                    raise ValueError("applied rollback snapshot unavailable")
                self._activate_revision(snapshot.path)
        return snapshot

    def _mounted_names(self) -> list[str]:
        if not self.mounted_layout:
            return [*self.spec.managed_files(), "manifest.json"]
        return [*self.spec.mounted_resources, self.spec.mounted_config_name, "mcp.json", "manifest.json", "AGENTS.md"]

    def _activate_revision(self, final: Path) -> None:
        temporary_link = self.root / ".next"
        temporary_link.unlink(missing_ok=True)
        temporary_link.symlink_to(final.name, target_is_directory=True)
        os.replace(temporary_link, self.root / "current")
        with directory_fd(self.root) as descriptor:
            os.fsync(descriptor)

    def _verify_managed_files(self, stage: Path, final: Path) -> None:
        managed = [*self.spec.managed_files(), "manifest.json"]
        if self.mounted_layout:
            managed = ["manifest.json", self.spec.mounted_config_name, "mcp.json", *self.spec.mounted_resources]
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
                if source.is_file():
                    expected_mode = stat.S_IMODE(source.stat().st_mode)
                    actual_mode = stat.S_IMODE(target.stat().st_mode)
                    allowed_modes = {expected_mode}
                    # 双 UID 模式下 grant_engine_readonly_access 将只读快照文件从 0o600/0o700 开放为 0o644/0o755，
                    # 保持组与其他用户不可写；再次同版本同步必须接受该合法只读模式。
                    if engine_identity() is not None:
                        allowed_modes.add(0o755 if (expected_mode & stat.S_IXUSR) else 0o644)
                    if source.read_bytes() != target.read_bytes() or actual_mode not in allowed_modes:
                        raise ValueError("managed snapshot was modified")

    def _render(
        self,
        stage: Path,
        final: Path,
        bundle: Bundle,
        packages: list[tuple[dict, bytes]],
        shared: Path | None,
        volume_skills: list[tuple[dict, Path, str]] | None = None,
    ) -> None:
        if self.mounted_layout:
            if shared is not None:
                for name in self.spec.mounted_resources:
                    self._copy_published_resource(shared / name, stage / name)
                if not (stage / "SOUL.md").exists():
                    self._copy_published_resource(shared / "AGENTS.md", stage / "SOUL.md")
            else:
                if bundle.prompt and bundle.prompt.strip():
                    write_private(stage / "SOUL.md", bundle.prompt)
                (stage / "skills").mkdir(mode=0o700, exist_ok=True)
                (stage / "plugins").mkdir(mode=0o700, exist_ok=True)
            skills_dir = stage / "skills"
        else:
            if not self.direct_layout:
                (stage / "workspace").mkdir(mode=0o700)
            if bundle.prompt and bundle.prompt.strip():
                write_private(self.spec.prompt_path(stage), bundle.prompt)
            skills_dir = self.spec.skills_dir(stage)
            skills_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        for skill, skill_dir, _digest in volume_skills or []:
            name = skill.get("skill_code", "")
            if not NAME.fullmatch(name) or (skills_dir / name).exists():
                raise PlatformError("invalid or duplicate Skill code")
            self._copy_published_resource(skill_dir, skills_dir / name)
        for skill, data in packages:
            name = skill.get("skill_code", "")
            if not NAME.fullmatch(name) or (skills_dir / name).exists():
                raise PlatformError("invalid or duplicate Skill code")
            unpack_skill(data, skills_dir / name, MAX_SKILL_UNPACK_BYTES)
        definitions = dict(bundle.mcp_servers)
        if bundle.runtime_generation is not None:
            if BUILTIN_NAME in definitions:
                raise PlatformError("reserved runtime MCP name already in use")
            # 启动引擎时与其他代理路由一起换成随机回环 URL，快照不保存可访问的端点。
            definitions[BUILTIN_NAME] = {"url": "https://aidev-runtime.invalid/mcp"}
        servers = self.spec.render_mcp(definitions)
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


_DEPLOYMENT = (
    "BK_API_URL_TMPL",
    "BKPAAS_APP_ID",
    "BKPAAS_BK_DOMAIN",
    "BKPAAS_ENGINE_REGION",
    "BKPAAS_ENVIRONMENT",
    "BKPAAS_MAJOR_VERSION",
)
_RESERVED = {
    *_DEPLOYMENT,
    "ACCESS_TOKEN",
    "BKAI_USERNAME",
    "TENANT_ID",
    "WORKSPACE",
    "STORAGE_PATH",
    "HOME",
    "PATH",
    "SHELL",
    "USER",
    "LOGNAME",
    "PWD",
    "OLDPWD",
    "ENV",
    "BASH_ENV",
    "IFS",
    "CDPATH",
    "TMP",
    "TEMP",
    "TMPDIR",
    "LANG",
    "TZ",
    "TERM",
    "BASHOPTS",
    "SHELLOPTS",
    "GCONV_PATH",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "OPENSSL_CONF",
    "OPENSSL_MODULES",
    "JAVA_HOME",
    "CLASSPATH",
    "LOCPATH",
    "HOSTALIASES",
    "LOCALDOMAIN",
    "RES_OPTIONS",
    "TZDIR",
    "NLSPATH",
    "VIRTUAL_ENV",
    "POSIXLY_CORRECT",
    "BROWSER",
    "PAGER",
    "EDITOR",
    "VISUAL",
    "RUBYOPT",
    "PERL5OPT",
    "JAVA_TOOL_OPTIONS",
    "JDK_JAVA_OPTIONS",
    "ZDOTDIR",
    "SANDBOX_ID",
}
_CONTROL_PREFIXES = (
    "AIDEV_",
    "CHANNEL_",
    "OPENCLAW_",
    "HERMES_",
    "OPENCODE_",
    "PI_",
    "OPENAI_",
    "ANTHROPIC_",
    "OTEL_",
    "LD_",
    "DYLD_",
    "PYTHON",
    "NODE_",
    "NPM_",
    "BUN_",
    "XDG_",
    "LC_",
    "SSL_",
    "GIT_",
    "MALLOC_",
    "PERL",
    "RUBY",
    "PIP_",
    "UV_",
    "GEM_",
    "SSH_",
    "ZSH_",
    "KRB5_",
    "BASH_",
    "GLIBC_",
    "BKPAAS_",
)


def merge_skill_env(merged, envs, engine):
    for key, value in envs.items():
        if value is None:
            continue
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise PlatformError("invalid Skill environment key")
        if key.upper() in _RESERVED or key.upper().startswith(_CONTROL_PREFIXES) or key in engine:
            continue
        if not isinstance(value, str) or "\x00" in value:
            raise PlatformError(f"invalid Skill environment: {key}")
        if key in merged and merged[key] != value:
            raise PlatformError(f"conflicting Skill environment: {key}")
        merged[key] = value


def runtime_environment(settings: Settings, snapshot: Snapshot) -> dict[str, str]:
    """仅在启动子进程时合并，快照的公开 environment 仍可供 CLI 展示。"""
    storage = (
        Path("/app/.storage")
        if settings.mounted_storage
        else engine_writable_directory(settings.root / "engine-storage", boundary=settings.root, recursive=False)
    )
    settings._engine_has_token = True
    return {
        **snapshot.skill_env,
        **{key: value for key, value in settings.engine_env.items() if key != "AIDEV_ACCESS_TOKEN"},
        **{key: os.environ.get(key, "") for key in _DEPLOYMENT},
        "BKAI_USERNAME": settings.subject_id,
        "TENANT_ID": settings.tenant_id,
        "ACCESS_TOKEN": settings.access_token.get_secret_value(),
        "WORKSPACE": str(PROJECT_WORKSPACE if settings.mounted_storage else snapshot.workspace),
        "STORAGE_PATH": str(storage),
    }
