"""有未决回执时才联系 Channel。没有得到授权时保留现场。"""

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import time
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import urlsplit

from diagnostics import event
from installer import atomic, ensure_environment, install, installed_version, probe, unique


def private_record(path):
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_size > 32768
    ):
        raise PermissionError("unsafe credential record")
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def handoff(root, identity, update=None):
    """只有非秘密的分配指纹和版本留在运行目录，令牌仅在独占 tmpfs 内。"""
    base = Path("/dev/shm")
    if os.geteuid() or base.resolve() != base or not re.fullmatch("[0-9a-f]{64}", identity):
        raise PermissionError("invalid credential context")
    mounts = [line.split() for line in Path("/proc/self/mountinfo").read_text().splitlines()]
    entries = [fields for fields in mounts if fields[4] == str(base)]
    if len(entries) != 1 or entries[0][entries[0].index("-") + 1] != "tmpfs":
        raise PermissionError("private memory required")
    directory = base / ("aidev-" + identity)
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid
        or stat.S_IMODE(info.st_mode) != 0o700
        or info.st_dev != base.stat().st_dev
    ):
        raise PermissionError("unsafe memory directory")
    state = directory / "credential"
    marker = root / ".credential-version"
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.lexists(marker):
            if update is not None or os.path.lexists(state):
                raise ValueError("missing credential marker")
            atomic(marker, [identity, 1])
        owner, version = private_record(marker)
        if owner != identity or type(version) is not int or version < 1:
            raise ValueError("credential binding mismatch")
        if version > 1:
            record = private_record(state)
            if (
                type(record["version"]) is not int
                or record["identity"] != identity
                or record["version"] != version
                or record["checksum"] != hashlib.sha256(record["token"].encode()).hexdigest()
            ):
                raise ValueError("credential mismatch")
            token = record["token"]
        else:
            if os.path.lexists(state):
                raise ValueError("unexpected credential")
            token = os.environ.get("AIDEV_ACCESS_TOKEN")
        if update is not None:
            newer, token = update
            if type(newer) is not int or newer <= version:
                raise ValueError("stale credential")
            version = newer
        if (
            not isinstance(token, str)
            or not token.strip()
            or len(token.encode()) > 8192
            or any(ch in token for ch in "\r\n\x00")
        ):
            raise ValueError("invalid credential")
        if update is not None:
            atomic(marker, [identity, version])
            atomic(
                state,
                dict(
                    identity=identity, version=version, token=token, checksum=hashlib.sha256(token.encode()).hexdigest()
                ),
            )
        return version, token
    finally:
        os.close(fd)


def restore_credential(root):
    if os.path.lexists(root / ".credential-pending"):
        raise ValueError("credential handoff interrupted")
    ticket = os.environ["CHANNEL_RUNNER_TICKET"]
    profile = json.loads(os.environ["AIDEV_ADAPTER_CONFIG"])
    scope = [ticket, os.environ["SANDBOX_ID"], profile["tenant_id"], profile["agent_app_code"]]
    if not all(scope):
        raise ValueError("missing allocation")
    identity = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
    version, token = handoff(root, identity)
    os.environ.update(AIDEV_ACCESS_TOKEN=token, AIDEV_HANDOFF_ID=identity, AIDEV_CREDENTIAL_VERSION=str(version))


def request_decision(packet):
    endpoint = urlsplit(os.environ["CHANNEL_ADAPTER_URL"])
    if (
        endpoint.scheme not in ("https", "http")
        or not endpoint.hostname
        or endpoint.username is not None
        or endpoint.query
        or endpoint.fragment
    ):
        raise ValueError("invalid authorization endpoint")
    profile = json.loads(os.environ["AIDEV_ADAPTER_CONFIG"])
    token = os.environ["AIDEV_ACCESS_TOKEN"]
    ticket = os.environ["CHANNEL_RUNNER_TICKET"]
    if not token.strip() or not ticket.strip():
        raise ValueError("missing identity")
    headers = {
        "Content-Type": "application/json",
        "Cache-Control": "no-store",
        "X-Runner-Ticket": ticket,
        "X-Bk-Tenant-Id": profile["tenant_id"],
        "X-Bkapi-Authorization": json.dumps({"bk_app_code": profile["agent_app_code"], "access_token": token}),
    }
    transport = HTTPSConnection if endpoint.scheme == "https" else HTTPConnection
    conn = transport(endpoint.hostname, endpoint.port, timeout=5)
    try:
        conn.request(
            "POST",
            endpoint.path,
            json.dumps(dict(packet, credential_version=int(os.environ["AIDEV_CREDENTIAL_VERSION"]))),
            headers,
        )
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError("authorization rejected")
            body = response.read(8193)
            if len(body) > 8192:
                raise ValueError("oversize decision")
            return json.loads(body, object_pairs_hook=unique)
    finally:
        conn.close()


def recover(root):
    receipt = root / ".upgrade.json"
    if receipt.is_symlink():
        raise ValueError("unsafe receipt")
    if not receipt.exists():
        ensure_environment(root)
        return
    if not receipt.is_file() or receipt.stat().st_size > 8192:
        raise ValueError("invalid receipt")
    data = json.loads(receipt.read_bytes(), object_pairs_hook=unique)
    claims = data["claims"]
    packet = {k: claims[k] for k in ("operation", "epoch", "sandbox")}
    packet["phase"] = data["phase"]
    version = claims["target"]
    digest = claims["sha256"]
    if (
        packet["sandbox"] != os.environ["SANDBOX_ID"]
        or type(packet["epoch"]) is not int
        or packet["epoch"] <= 0
        or not packet["operation"]
        or packet["phase"] not in ("preparing", "attempted")
        or not re.fullmatch(r"[0-9]+(?:[.][0-9]+){2}(?:(?:a|b|rc)[0-9]+)?", version)
        or not re.fullmatch("[0-9a-f]{64}", digest)
        or type(claims["launcher_contract_version"]) is not int
        or claims["launcher_contract_version"] != 1
    ):
        raise ValueError("invalid receipt")
    expected = dict(packet, target=version, sha256=digest, launcher_contract_version=1)
    started = data.get("started_installs", 0)
    if type(started) is not int or not 0 <= started <= 2:
        raise ValueError("invalid installation sequence")
    if packet["phase"] == "preparing":
        packet["started_installs"] = started
    for delay in (0, 1, 2):
        time.sleep(delay)
        try:
            result = request_decision(packet)
        except (OSError, HTTPException):
            continue
        if not isinstance(result, dict) or any(
            type(result.get(k)) is not type(v) or result[k] != v for k, v in expected.items()
        ):
            raise ValueError("decision mismatch")
        action = result["action"]
        if action not in ("wait", "stop", "keep", "install"):
            raise ValueError("invalid action")
        event(action)
        if action == "wait":
            continue
        if action == "keep" and data["phase"] == "attempted":
            ensure_environment(root)
            if installed_version(root / "run") != version or json.loads((root / "run/.digest").read_bytes()) != digest:
                raise ValueError("installation mismatch")
            return
        if action != "install" or data["phase"] != "preparing":
            raise RuntimeError("trial stopped")
        number = result.get("install_number")
        if type(number) is not int or number != started + 1 or number > 2:
            raise ValueError("unexpected installation sequence")
        data["started_installs"] = number
        atomic(receipt, data)
        archive = root / "bundle" / (version + ".zip")
        stage = root / "run.next"
        if stage.exists():
            shutil.rmtree(stage)
        install(root, archive, digest, version)
        probe(root, version)
        if (root / "run").exists():
            shutil.rmtree(root / "run")
        stage.rename(root / "run")
        atomic(receipt, dict(data, phase="attempted"))
        archive.unlink(missing_ok=True)
        return
    raise TimeoutError("coordination unavailable")
