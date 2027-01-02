"""仅根据本地原子回执恢复安装，预下载缓存不触发切换。"""

import json
import os
import re
import shutil

from diagnostics import event
from installer import atomic, ensure_environment, install, installed_version, probe, unique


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
    if (
        packet["sandbox"] != os.environ["SANDBOX_ID"]
        or type(packet["epoch"]) is not int
        or packet["epoch"] <= 0
        or not packet["operation"]
        or packet["phase"] not in ("preparing", "attempted")
        or not re.fullmatch(r"[0-9]+(?:[.][0-9]+){2}(?:(?:a|b|rc)[0-9]+)?", version)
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
    if run.exists() and installed_version(run) == version:
        ensure_environment(root)
    else:
        if data["phase"] == "attempted" or started >= 2:
            raise RuntimeError("trial stopped")
        data["started_installs"] = started + 1
        atomic(receipt, data)
        stage = root / "run.next"
        if stage.exists():
            shutil.rmtree(stage)
        event("install")
        install(root, archive, version)
        probe(root, version)
        if run.exists():
            shutil.rmtree(run)
        stage.rename(run)
    if data["phase"] == "preparing":
        atomic(receipt, dict(data, phase="attempted"))
    archive.unlink(missing_ok=True)
