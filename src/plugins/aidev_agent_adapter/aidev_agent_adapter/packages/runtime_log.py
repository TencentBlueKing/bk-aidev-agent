"""仅记录白名单事件，绝不写入协议正文。"""

import fcntl
import json
import os
import stat
import sys
import time
from pathlib import Path

LOGS = Path("/app/logs")
LIMIT = 10 * 1024**2
COMPONENTS = ("supervisor", "adapter", "engine", "launcher")


def check(path, directory=False):
    info = path.lstat()
    if (
        path.resolve() != path
        or info.st_uid != 0
        or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)
        or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    ):
        raise PermissionError("unsafe log")


def write_line(name, line):
    check(LOGS, True)
    path = LOGS / name
    lock = LOGS / (name + ".lock")
    with os.fdopen(os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), "wb") as guard:
        check(lock)
        deadline = time.monotonic() + 0.1
        while True:
            try:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("log busy") from None
                time.sleep(0.01)
        raw = (line[:2048] + "\n").encode()
        if os.path.lexists(path):
            check(path)
            if path.stat().st_size + len(raw) > LIMIT:
                for n in (3, 2, 1):
                    src = path if n == 1 else LOGS / f"{name}.{n - 1}"
                    if os.path.lexists(src):
                        check(src)
                        src.replace(LOGS / f"{name}.{n}")
        with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), "ab"
        ) as out:
            check(path)
            out.write(raw)


_last_warning = 0.0
_last_engine = float("-inf")
_last_engine_error = float("-inf")


def record(stage, *, error=None, component="adapter"):
    global _last_warning, _last_engine, _last_engine_error
    if os.environ.get("AIDEV_ADAPTER_SUPERVISED") != "1":
        return
    now = time.monotonic()
    if component == "engine":
        if error and now - _last_engine_error >= 1:
            _last_engine_error = now
        elif now - _last_engine < 1:
            return
        _last_engine = now
    line = json.dumps(dict(at=int(time.time()), component=component, stage=stage, error=error))
    try:
        write_line(component + ".log", line)
        if error:
            write_line("errors.jsonl", line)
    except OSError:
        if now - _last_warning > 30:
            print("Adapter log unavailable", file=sys.stderr)
            _last_warning = now
