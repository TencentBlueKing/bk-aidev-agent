"""守护模式仅缓存 Channel 指定的 ZIP，收到本次申请的许可后才退出。"""

import asyncio
import hashlib
import json
import logging
import os
import random
import tempfile
import time
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from .adapter_archive import validate_archive
from .upgrade import CURRENT_VERSION, parse_version
from ..packages.isolation import engine_identity
from ..packages.runtime_log import record

ROOT = Path("/app/adapter")
logger = logging.getLogger(__name__)


def atomic(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(json.dumps(value).encode())
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)


def restore_profile(profile):
    saved = ROOT / ".revision"
    if saved.is_file():
        profile.update(
            {
                k: v
                for k, v in json.loads(saved.read_bytes()).items()
                if k in ("version", "source_revision", "generation")
            }
        )
    receipt = ROOT / ".upgrade.json"
    if receipt.is_file():
        data = json.loads(receipt.read_bytes())
        publication = data["claims"].get("publication")
        if publication and data["phase"] == "attempted":
            profile.update(
                version=publication["agent_version"],
                source_revision=publication["revision"],
                generation=publication["generation"],
            )
    return profile


def registration():
    if os.environ.get("AIDEV_ADAPTER_SUPERVISED") != "1" or not engine_identity():
        return {}
    result = {"lifecycle": 1}
    receipt = ROOT / ".upgrade.json"
    if receipt.exists():
        data = json.loads(receipt.read_bytes())
        if data["phase"] != "attempted":
            raise ValueError("candidate not ready")
        result.update(operation=data["claims"]["operation"])
    elif (ROOT / ".epoch").is_file():
        result["no_permit_epoch"] = json.loads((ROOT / ".epoch").read_bytes())
    return result


def waiting_trial():
    """只报告当前进程实际运行的候选版本，正式注册后再清除本地回执。"""
    if not registration().get("operation"):
        return {}
    data = json.loads((ROOT / ".upgrade.json").read_bytes())
    claims = data["claims"]
    if (
        data["phase"] != "attempted"
        or claims["target"] != CURRENT_VERSION
        or claims["sandbox"] != os.environ["SANDBOX_ID"]
        or any(json.loads((ROOT / subdir / ".digest").read_bytes()) != claims["sha256"] for subdir in ("run", ".venv"))
    ):
        raise ValueError("installed trial mismatch")
    trial = {k: claims[k] for k in ("operation", "sandbox", "epoch", "target", "sha256", "launcher_contract_version")}
    if claims.get("publication"):
        trial["publication"] = {k: claims["publication"][k] for k in ("agent_version", "generation", "revision")}
    return {"trial": trial}


def confirm(ready, selected):
    receipt = ROOT / ".upgrade.json"
    if not registration():
        return
    if receipt.exists() and ready.get("confirmed") != registration()["operation"]:
        raise ValueError("unconfirmed registration")
    if type(ready.get("epoch")) is not int or ready["epoch"] <= 0:
        raise ValueError("invalid registration epoch")
    if selected.source_revision:
        atomic(
            ROOT / ".revision",
            dict(version=selected.version, source_revision=selected.source_revision, generation=selected.generation),
        )
    atomic(ROOT / ".epoch", ready["epoch"])
    if receipt.exists():
        receipt.unlink()


def check_zip(path, digest, version):
    if path.is_symlink() or path.stat().st_size > 256 * 1024**2:
        raise ValueError("invalid archive")
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise ValueError("invalid digest")
        with ZipFile(f) as z:
            validate_archive(z, version)


def download(offer):
    version = offer["version"]
    if not parse_version(version) or parse_version(version) <= parse_version(CURRENT_VERSION):
        raise ValueError("not an upgrade")
    url = urlsplit(offer["url"])
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None or url.fragment:
        raise ValueError("invalid URL")
    path = ROOT / "bundle" / (version + ".zip")
    if path.exists() or path.is_symlink():
        try:
            check_zip(path, offer["sha256"], version)
            return
        except (ValueError, BadZipFile, KeyError, TypeError):
            path.unlink()
    for other in path.parent.glob("*.zip"):
        if parse_version(other.stem):
            other.unlink()
    part = path.with_suffix(".part")
    try:
        transport = HTTPSConnection if url.scheme == "https" else HTTPConnection
        connection = transport(url.hostname, url.port, timeout=30)
        try:
            connection.request("GET", (url.path or "/") + ("?" + url.query if url.query else ""))
            with connection.getresponse() as response:
                if response.status != 200:
                    raise ValueError("download failed")
                with part.open("wb") as out:
                    while block := response.read(256 * 1024):
                        if out.tell() + len(block) > 256 * 1024**2:
                            raise ValueError("bundle too large")
                        out.write(block)
        finally:
            connection.close()
        check_zip(part, offer["sha256"], version)
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)


class Lifecycle:
    def __init__(self, epoch, adapter):
        self.epoch = epoch
        self.adapter = adapter
        self.idle = time.monotonic()
        self.next_check = self.idle
        self.candidate = None
        self.pending = None
        self.sent_at = 0.0
        self.enabled = bool(registration())

    def busy(self):
        return not self.adapter.can_reuse_configuration()

    def due(self, now):
        self.idle = max(self.idle, getattr(self.adapter, "last_finished_at", 0))
        if self.busy():
            self.idle = now
            return False
        return bool(self.candidate and not self.pending and (self.candidate["immediate"] or now - self.idle >= 600))

    async def prepare(self, frame):
        self.candidate = None
        try:
            await asyncio.to_thread(download, frame)
        except Exception as exc:
            logger.warning("Adapter prefetch failed: %s", type(exc).__name__)
            return
        self.candidate = {k: frame[k] for k in ("version", "sha256", "immediate")}

    async def tick(self, writer):
        now = time.monotonic()
        if self.pending and now - self.sent_at >= 30:
            self.pending = None
        check = now >= self.next_check
        if check:
            self.next_check = now + 60 + random.uniform(-3, 0)
        if self.due(now):
            self.sent_at = now
            self.pending = self.candidate
            await writer.send_control(
                "adapter.request", epoch=self.epoch, version=self.pending["version"], sha256=self.pending["sha256"]
            )
        return check

    def accept(self, permit):
        pending, self.pending = self.pending, None
        if pending and not permit:
            # 旧候选被替换或被拒时，下一次心跳重新核对目标，不能一直重发旧版本。
            self.next_check = 0
            self.candidate = None
        if not pending or not permit or self.busy():
            return False
        claims = permit["claims"]
        if (
            claims["epoch"] != self.epoch
            or claims["sandbox"] != os.environ["SANDBOX_ID"]
            or claims["source"] != CURRENT_VERSION
            or claims["target"] != pending["version"]
            or claims["sha256"] != pending["sha256"]
            or claims["expires"] <= time.time()
        ):
            return False
        if (
            not claims.get("operation")
            or type(claims.get("launcher_contract_version")) is not int
            or claims["launcher_contract_version"] != 1
        ):
            return False
        saved = {
            k: claims[k] for k in ("operation", "sandbox", "epoch", "target", "sha256", "launcher_contract_version")
        }
        if claims.get("publication"):
            saved["publication"] = {k: claims["publication"][k] for k in ("agent_version", "revision", "generation")}
        atomic(ROOT / ".upgrade.json", dict(phase="preparing", claims=saved))
        return True


class RuntimeStatus:
    """只保存当前进程的非敏感运行状态。"""

    def __init__(self, adapter, epoch):
        self.enabled = os.environ.get("AIDEV_ADAPTER_SUPERVISED") == "1"
        self.data = {}
        if not self.enabled:
            return
        try:
            ticks = int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19])
        except (OSError, ValueError, IndexError):
            ticks = None
        self.data = dict(
            pid=os.getpid(),
            start_ticks=ticks,
            epoch=epoch,
            version=CURRENT_VERSION,
            framework=str(adapter.settings.engine),
            connection="connected",
            tasks=0,
            last_ack=time.time(),
            activity=time.time(),
        )
        self.update("registered")

    def update(self, stage, tasks=None):
        if not self.enabled:
            return
        now = time.time()
        self.data["updated_at"] = now
        if stage == "disconnected":
            self.data["connection"] = "disconnected"
        if stage == "heartbeat":
            self.data["last_ack"] = now
        if tasks is not None:
            self.data.update(tasks=tasks, activity=now)
        try:
            atomic(ROOT / "status.json", self.data)
        except OSError:
            record("snapshot", error="write_failed")
        record(stage, error="connection_lost" if stage == "disconnected" else None)
