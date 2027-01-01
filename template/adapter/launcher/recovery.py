"""仅根据本地原子回执恢复安装，预下载缓存不触发切换。"""

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path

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
    """只有非秘密的分配指纹和版本留在运行目录，独占 tmpfs 只存业务凭据摘要。"""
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
        checksum = ""
        if version > 1:
            record = private_record(state)
            if (
                type(record["version"]) is not int
                or record["identity"] != identity
                or record["version"] != version
                or not re.fullmatch("[0-9a-f]{64}", record["checksum"])
            ):
                raise ValueError("credential mismatch")
            checksum = record["checksum"]
        elif os.path.lexists(state):
            raise ValueError("unexpected credential")
        if update is None:
            return version, checksum
        newer, checksum = update
        if type(newer) is not int or newer <= version:
            raise ValueError("stale credential")
        if not isinstance(checksum, str) or not re.fullmatch("[0-9a-f]{64}", checksum):
            raise ValueError("invalid credential checksum")
        atomic(marker, [identity, newer])
        atomic(state, dict(identity=identity, version=newer, checksum=checksum))
        return newer, checksum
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
    version, checksum = handoff(root, identity)
    os.environ.pop("AIDEV_ACCESS_TOKEN", None)
    os.environ.pop("AIDEV_APP_SECRET", None)
    os.environ.update(
        AIDEV_CREDENTIAL_CHECKSUM=checksum, AIDEV_HANDOFF_ID=identity, AIDEV_CREDENTIAL_VERSION=str(version)
    )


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
    started = data.get("started_installs", 0)
    if type(started) is not int or not 0 <= started <= 2:
        raise ValueError("invalid installation sequence")
    run = root / "run"
    archive = root / "bundle" / (version + ".zip")
    # 切换已完成但回执更新前断电时，检查实际安装，不能重复执行安装。
    if (run / ".digest").is_file() and json.loads((run / ".digest").read_bytes()) == digest:
        ensure_environment(root)
        if installed_version(run) != version:
            raise ValueError("installation mismatch")
    else:
        if data["phase"] == "attempted" or started >= 2:
            raise RuntimeError("trial stopped")
        data["started_installs"] = started + 1
        atomic(receipt, data)
        stage = root / "run.next"
        if stage.exists():
            shutil.rmtree(stage)
        event("install")
        install(root, archive, digest, version)
        probe(root, version)
        if run.exists():
            shutil.rmtree(run)
        stage.rename(run)
    if data["phase"] == "preparing":
        atomic(receipt, dict(data, phase="attempted"))
    archive.unlink(missing_ok=True)
