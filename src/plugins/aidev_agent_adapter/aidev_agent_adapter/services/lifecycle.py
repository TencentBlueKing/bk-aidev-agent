"""守护模式仅缓存 Channel 指定的 ZIP，收到本次申请的许可后才退出。"""

import asyncio
import hashlib
import json
import logging
import os
import random
import shutil
import subprocess
import tempfile
import time
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from .upgrade import CURRENT_VERSION, parse_version
from ..packages.isolation import engine_identity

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
    receipt = ROOT / "bundle/.upgrade.json"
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
    if (
        os.environ.get("AIDEV_ADAPTER_SUPERVISED") != "1"
        or not engine_identity()
        or not (ROOT / "channel.pub").is_file()
    ):
        return {}
    result = {"lifecycle": 1}
    receipt = ROOT / "bundle/.upgrade.json"
    if receipt.exists():
        data = json.loads(receipt.read_bytes())
        result.update(operation=data["claims"]["operation"], restored=data["phase"] == "restored")
    elif (ROOT / ".epoch").is_file():
        result["no_permit_epoch"] = json.loads((ROOT / ".epoch").read_bytes())
    return result


def rollback(message):
    current = registration()
    if not current.get("operation") or message.get("operation") != current["operation"] or current.get("restored"):
        raise ValueError("unexpected rollback")
    receipt = ROOT / "bundle/.upgrade.json"
    data = json.loads(receipt.read_bytes())
    atomic(receipt, dict(data, phase="rollback"))
    raise SystemExit(0)


def confirm(ready, selected):
    receipt = ROOT / "bundle/.upgrade.json"
    if not registration():
        return
    if receipt.exists() and ready.get("confirmed") != registration()["operation"]:
        raise ValueError("unconfirmed registration")
    if selected.source_revision:
        atomic(
            ROOT / ".revision",
            dict(version=selected.version, source_revision=selected.source_revision, generation=selected.generation),
        )
    if receipt.exists():
        data = json.loads(receipt.read_bytes())
        if data["phase"] == "attempted":
            atomic(ROOT / ".last-success", data["claims"]["source"])
        else:
            (ROOT / "bundle" / (data["claims"]["target"] + ".zip")).unlink(missing_ok=True)
        receipt.unlink()
        if (ROOT / "run.previous").exists():
            shutil.rmtree(ROOT / "run.previous")
    atomic(ROOT / ".epoch", ready["epoch"])


def check_zip(path, digest, version):
    if path.is_symlink() or path.stat().st_size > 256 * 1024**2:
        raise ValueError("invalid archive")
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise ValueError("invalid digest")
        with ZipFile(f) as z:
            if (
                len(set(z.namelist())) != len(z.namelist())
                or z.getinfo("manifest.json").file_size > 4096
                or sum(i.file_size for i in z.infolist()) > 256 * 1024**2
                or "launcher.sh" not in z.namelist()
                or json.loads(z.read("manifest.json"))["version"] != version
            ):
                raise ValueError("invalid bundle")


def download(offer):
    version = offer["version"]
    if not parse_version(version) or parse_version(version) <= parse_version(CURRENT_VERSION):
        raise ValueError("not an upgrade")
    url = urlsplit(offer["url"])
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or url.username is not None
        or url.fragment
        or not url.path.startswith("/generic/temporary/")
    ):
        raise ValueError("invalid URL")
    path = ROOT / "bundle" / (version + ".zip")
    if path.exists() or path.is_symlink():
        try:
            check_zip(path, offer["sha256"], version)
            return
        except (ValueError, BadZipFile, KeyError, TypeError):
            path.unlink()
    previous = ROOT / ".last-success"
    keep = {CURRENT_VERSION, json.loads(previous.read_bytes()) if previous.exists() else None}
    for other in path.parent.glob("*.zip"):
        if parse_version(other.stem) and other.stem not in keep:
            other.unlink()
    part = path.with_suffix(".part")
    try:
        transport = HTTPSConnection if url.scheme == "https" else HTTPConnection
        connection = transport(url.hostname, url.port, timeout=30)
        try:
            connection.request("GET", url.path + ("?" + url.query if url.query else ""))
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
        verify = subprocess.run(
            [str(ROOT / ".venv/bin/python"), "-I", str(ROOT / "start.py"), "--verify"],
            input=json.dumps(permit).encode(),
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        if verify.returncode:
            return False
        atomic(ROOT / "bundle/.upgrade.json", permit)
        return True
