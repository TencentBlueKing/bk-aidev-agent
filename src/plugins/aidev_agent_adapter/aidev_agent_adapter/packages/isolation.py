"""沙箱内 Adapter 与引擎子进程权限隔离工具（PR_SET_DUMPABLE=0、双 UID 降权执行与内存票据托管）。"""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import stat
import sys
import threading
from collections.abc import Collection, Sequence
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


def _make_ancestors_traversable(path: Path, boundary: Path | None) -> None:
    if boundary is None:
        return
    try:
        resolved_boundary = boundary.resolve()
        current = path.resolve().parent
        while current.is_relative_to(resolved_boundary):
            fd, st = _open_nofollow(current)
            try:
                if stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700:
                    os.fchmod(fd, 0o711)
            finally:
                os.close(fd)
            if current == resolved_boundary:
                break
            current = current.parent
    except OSError:
        pass


def _open_nofollow(target: Path, *, dir_fd: int | None = None, entry: str | None = None) -> tuple[int, os.stat_result]:
    """使用 O_NOFOLLOW 打开文件或目录并返回 (fd, fstat)，彻底消除 lstat -> chmod/chown 的符号链接 TOCTOU。"""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(entry, flags, dir_fd=dir_fd) if dir_fd is not None and entry is not None else os.open(target, flags)
    try:
        st = os.fstat(fd)
    except Exception:
        os.close(fd)
        raise
    return fd, st


def reclaim_adapter_directory(path: Path, *, exclude_names: Collection[str] = ()) -> None:
    """双 UID 升级迁移：当既有 Adapter 独占目录（如 /app/agent 或 journal）仍归引擎 UID 1000 时，安全收回为 root 独占。"""
    identity = engine_identity()
    if identity is None or not path.exists():
        return
    engine_uid = identity[0]
    adapter_uid, adapter_gid = os.geteuid(), os.getegid()
    excluded = frozenset(exclude_names)

    def _reclaim(target: Path, *, is_root: bool = False, parent_fd: int | None = None, name: str | None = None) -> None:
        st = os.lstat(name, dir_fd=parent_fd) if (parent_fd is not None and name is not None) else target.lstat()
        if stat.S_ISLNK(st.st_mode):
            raise ValueError("symlinked adapter state path is not allowed")
        if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
            return
        try:
            fd, fst = _open_nofollow(target, dir_fd=parent_fd, entry=name)
        except OSError as exc:
            raise ValueError("symlinked adapter state path is not allowed") from exc
        try:
            if fst.st_uid == engine_uid:
                os.fchown(fd, adapter_uid, adapter_gid)
            if stat.S_ISDIR(fst.st_mode):
                os.fchmod(fd, 0o700)
                for child_name in os.listdir(fd):
                    if is_root and child_name in excluded:
                        continue
                    _reclaim(target / child_name, parent_fd=fd, name=child_name)
            elif stat.S_ISREG(fst.st_mode):
                mode = 0o700 if (fst.st_mode & stat.S_IXUSR) else 0o600
                os.fchmod(fd, mode)
        finally:
            os.close(fd)

    _reclaim(path, is_root=True)


def grant_engine_access(path: Path, *, boundary: Path | None = None) -> None:
    """在双 UID 模式下将引擎可写工作目录归属权移交给引擎 UID，并保持 Adapter 私有父目录仅可穿越（0o711）。"""
    identity = engine_identity()
    if identity is None or not path.exists():
        return
    uid, gid = identity

    def _chown_tree(target: Path, *, parent_fd: int | None = None, name: str | None = None) -> None:
        st = os.lstat(name, dir_fd=parent_fd) if (parent_fd is not None and name is not None) else target.lstat()
        if stat.S_ISLNK(st.st_mode):
            return
        if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
            return
        try:
            fd, fst = _open_nofollow(target, dir_fd=parent_fd, entry=name)
        except OSError:
            return
        try:
            if fst.st_uid != uid or fst.st_gid != gid:
                os.fchown(fd, uid, gid)
            if stat.S_ISDIR(fst.st_mode):
                for child_name in os.listdir(fd):
                    _chown_tree(target / child_name, parent_fd=fd, name=child_name)
        finally:
            os.close(fd)

    _chown_tree(path)
    _make_ancestors_traversable(path, boundary)


_ADAPTER_PRIVATE_NAMES = frozenset({".sync.lock", "owner.json", ".journal.lock"})


def grant_engine_readonly_access(path: Path, *, boundary: Path | None = None) -> None:
    """在双 UID 模式下保留只读快照为 root 属主，仅开放目录 0o755 与文件 0o644/0o755，防止引擎篡改自身配置。"""
    identity = engine_identity()
    if identity is None or not path.exists():
        return
    adapter_uid, adapter_gid = os.geteuid(), os.getegid()

    def _chmod_readonly(target: Path, *, parent_fd: int | None = None, name: str | None = None) -> None:
        st = os.lstat(name, dir_fd=parent_fd) if (parent_fd is not None and name is not None) else target.lstat()
        if stat.S_ISLNK(st.st_mode):
            return
        if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
            return
        try:
            fd, fst = _open_nofollow(target, dir_fd=parent_fd, entry=name)
        except OSError:
            return
        try:
            if target.name in _ADAPTER_PRIVATE_NAMES:
                if fst.st_uid != adapter_uid:
                    os.fchown(fd, adapter_uid, adapter_gid)
                os.fchmod(fd, 0o600)
                return
            if fst.st_uid != adapter_uid:
                os.fchown(fd, adapter_uid, adapter_gid)
            if stat.S_ISDIR(fst.st_mode):
                if stat.S_IMODE(fst.st_mode) != 0o755:
                    os.fchmod(fd, 0o755)
                for child_name in os.listdir(fd):
                    _chmod_readonly(target / child_name, parent_fd=fd, name=child_name)
            elif stat.S_ISREG(fst.st_mode):
                mode = 0o755 if (fst.st_mode & stat.S_IXUSR) else 0o644
                if stat.S_IMODE(fst.st_mode) != mode:
                    os.fchmod(fd, mode)
        finally:
            os.close(fd)

    _chmod_readonly(path)
    _make_ancestors_traversable(path, boundary)
