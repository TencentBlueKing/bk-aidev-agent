"""安全文件、私有目录与文件锁公共工具。"""

import errno
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .isolation import _make_ancestors_traversable, engine_identity, grant_engine_access

PROJECT_WORKSPACE = Path("/app/workspace")
_SYMLINK_OPEN_ERRNOS = frozenset({errno.ELOOP, errno.ENOTDIR, getattr(errno, "EMLINK", -1)})


def _open_directory_nofollow(path: Path, *, symlink_error: str) -> tuple[int, os.stat_result]:
    """以 O_NOFOLLOW | O_DIRECTORY 打开目录并返回 (fd, fstat)，消除路径级 lstat -> chmod/chown TOCTOU。"""
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno in _SYMLINK_OPEN_ERRNOS:
            raise ValueError(symlink_error) from exc
        raise
    try:
        st = os.fstat(fd)
    except Exception:
        os.close(fd)
        raise
    if not stat.S_ISDIR(st.st_mode):
        os.close(fd)
        raise ValueError(symlink_error)
    return fd, st


@contextmanager
def directory_fd(path: Path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def private_directory(path: Path) -> Path:
    path = path.absolute()
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError("symlinked state path is not allowed")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, st = _open_directory_nofollow(path, symlink_error="symlinked state path is not allowed")
    try:
        if st.st_uid != os.getuid():
            raise ValueError("state directory must belong to the adapter user")
        if stat.S_IMODE(st.st_mode) != 0o700:
            os.fchmod(fd, 0o700)
    finally:
        os.close(fd)
    return path


def engine_writable_directory(path: Path, *, boundary: Path | None = None, recursive: bool = True) -> Path:
    """供引擎子进程（双 UID 模式下为 AIDEV_ENGINE_UID）读写的私有目录，不与 Adapter 独占目录混用。"""
    path = path.absolute()
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError("symlinked engine directory is not allowed")
    try:
        path.lstat()
        existed = True
    except FileNotFoundError:
        existed = False
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    identity = engine_identity()
    fd, st = _open_directory_nofollow(path, symlink_error="symlinked engine directory is not allowed")
    try:
        if identity is None:
            if st.st_uid != os.getuid():
                raise ValueError("engine directory must belong to the adapter user")
            if stat.S_IMODE(st.st_mode) != 0o700:
                os.fchmod(fd, 0o700)
            return path
        uid, gid = identity
        owner = st.st_uid
        if owner not in (os.getuid(), uid):
            raise ValueError("engine directory must belong to the adapter or engine user")
        if owner != uid or st.st_gid != gid:
            os.fchown(fd, uid, gid)
        if stat.S_IMODE(st.st_mode) != 0o700:
            os.fchmod(fd, 0o700)
    finally:
        os.close(fd)
    if recursive and (not existed or owner != uid):
        grant_engine_access(path, boundary=boundary)
    elif boundary is not None:
        _make_ancestors_traversable(path, boundary)
    return path


def resolve_writable_directory(preferred: Path, fallback: Path, *, boundary: Path | None = None) -> Path:
    """优先使用镜像内可写本地目录（如 /app/.storage/user），不可写时回退到 fallback。"""
    target = preferred.absolute()
    identity = engine_identity()
    allowed_uids = {os.getuid()} if identity is None else {os.getuid(), identity[0]}
    if not any(part.is_symlink() for part in (target, *target.parents)):
        try:
            fd, st = _open_directory_nofollow(target, symlink_error="symlinked engine directory is not allowed")
        except (OSError, ValueError):
            fd = None
        if fd is not None:
            try:
                usable = st.st_uid in allowed_uids and os.access(target, os.W_OK)
            finally:
                os.close(fd)
            if usable:
                try:
                    return engine_writable_directory(target)
                except OSError:
                    pass
    return engine_writable_directory(fallback, boundary=boundary)


def write_private(path: Path, data: str | bytes) -> None:
    """以原子 0o600 权限及 O_NOFOLLOW 创建私有文件，避免先建再 chmod 的权限窗口。"""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data.encode("utf-8") if isinstance(data, str) else data)
        stream.flush()
        os.fsync(stream.fileno())


def atomic_write_private(path: Path, data: str | bytes) -> None:
    """以 0o600 私有临时文件原子写入或覆盖目标文件，避免 O_EXCL 覆盖报错。"""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, filename = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    stage = Path(filename)
    try:
        os.chmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data.encode("utf-8") if isinstance(data, str) else data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stage, path)
    finally:
        stage.unlink(missing_ok=True)


def open_lock_file(path: Path):
    """以 O_NOFOLLOW + 0o600 打开或创建排他锁文件。"""
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    return os.fdopen(fd, "a", encoding="utf-8")


@contextmanager
def open_private_log(path: Path):
    """以 O_NOFOLLOW + 0o600 打开进程私有日志文件。"""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "wb") as stream:
        yield stream
