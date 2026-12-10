"""沙箱内 Adapter 与引擎子进程权限隔离工具（PR_SET_DUMPABLE=0、双 UID 降权执行与内存票据托管）。"""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import stat
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

from pydantic import SecretStr

logger = logging.getLogger(__name__)

_PR_SET_DUMPABLE = 4
_TICKET_LOCK = threading.Lock()
_RUNNER_TICKET: SecretStr | None = None


def harden_process() -> bool:
    """在 Linux 上设置 PR_SET_DUMPABLE=0，阻断同 UID 非特权子进程读取 /proc/<pid>/environ 与 /proc/<pid>/mem。"""
    if not sys.platform.startswith("linux"):
        return False
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        result = libc.prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0)
        return result == 0
    except (OSError, AttributeError):
        logger.warning("Failed to set PR_SET_DUMPABLE=0 on Adapter process")
        return False


def store_runner_ticket(ticket: str | SecretStr) -> None:
    """将 CHANNEL_RUNNER_TICKET 仅保存在 Adapter 进程内存中，避免在 /tmp 持久落盘。"""
    global _RUNNER_TICKET
    value = ticket if isinstance(ticket, SecretStr) else SecretStr(ticket.strip())
    with _TICKET_LOCK:
        _RUNNER_TICKET = value


def load_runner_ticket() -> SecretStr | None:
    with _TICKET_LOCK:
        return _RUNNER_TICKET


def clear_runner_ticket() -> None:
    global _RUNNER_TICKET
    with _TICKET_LOCK:
        _RUNNER_TICKET = None


def engine_identity() -> tuple[int, int] | None:
    """当 Adapter 以特权引导运行且声明了 AIDEV_ENGINE_UID 时，返回引擎子进程降权目标 (uid, gid)。"""
    if not sys.platform.startswith("linux") or os.geteuid() != 0:
        return None
    raw_uid = (os.environ.get("AIDEV_ENGINE_UID") or "").strip()
    if not raw_uid:
        return None
    raw_gid = (os.environ.get("AIDEV_ENGINE_GID") or raw_uid).strip()
    try:
        uid = int(raw_uid)
        gid = int(raw_gid)
    except ValueError as exc:
        raise ValueError("AIDEV_ENGINE_UID/GID must be positive integers") from exc
    if uid <= 0 or gid <= 0:
        raise ValueError("AIDEV_ENGINE_UID/GID must be positive non-root IDs")
    return uid, gid


def wrap_engine_command(command: Sequence[str]) -> list[str]:
    """在双 UID 模式下通过 setpriv --no-new-privs 将不受信任引擎子进程降权至非特权 UID。"""
    argv = list(command)
    identity = engine_identity()
    if identity is None:
        return argv
    setpriv = shutil.which("setpriv")
    if not setpriv:
        raise RuntimeError("setpriv is required when AIDEV_ENGINE_UID is configured")
    uid, gid = identity
    return [
        setpriv,
        f"--reuid={uid}",
        f"--regid={gid}",
        "--clear-groups",
        "--no-new-privs",
        "--",
        *argv,
    ]


def grant_engine_access(path: Path, *, boundary: Path | None = None) -> None:
    """在双 UID 模式下将引擎工作目录/快照归属权移交给引擎 UID，并保持 Adapter 私有父目录仅可穿越（0o711）。"""
    identity = engine_identity()
    if identity is None or not path.exists():
        return
    uid, gid = identity

    def _chown_tree(target: Path) -> None:
        st = target.lstat()
        if stat.S_ISLNK(st.st_mode):
            return
        os.chown(target, uid, gid, follow_symlinks=False)
        if stat.S_ISDIR(st.st_mode):
            for child in target.iterdir():
                _chown_tree(child)

    _chown_tree(path)
    if boundary is not None:
        try:
            resolved_boundary = boundary.resolve()
            current = path.resolve().parent
            while current.is_relative_to(resolved_boundary):
                st = current.lstat()
                if not stat.S_ISLNK(st.st_mode) and st.st_uid == os.geteuid():
                    mode = stat.S_IMODE(st.st_mode)
                    if mode == 0o700:
                        os.chmod(current, 0o711)
                if current == resolved_boundary:
                    break
                current = current.parent
        except OSError:
            pass
