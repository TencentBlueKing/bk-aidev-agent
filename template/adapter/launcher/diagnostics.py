"""独立守护解释器的本地诊断。只输出允许的字段。"""

import argparse
import fcntl
import http.client
import json
import os
import re
import shutil
import stat
import sys
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from installer import ensure_environment, installed_version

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


def event(stage, error=None):
    line = json.dumps(dict(at=int(time.time()), component="launcher", stage=stage, error=error))
    print(line, flush=True, file=sys.stderr if error else sys.stdout)
    try:
        write_line("launcher.log", line)
        if error:
            write_line("errors.jsonl", line)
    except OSError:
        print("Launcher logging unavailable", file=sys.stderr)


def start_ticks(pid):
    return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])


def read_state(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 8192:
        raise ValueError("unsafe state")
    return json.loads(path.read_bytes())


def status(root):
    now = time.time()
    result = {"connection": "unknown", "free_bytes": shutil.disk_usage(root).free}
    code = 2
    try:
        ensure_environment(root)
        result["installed"] = installed_version(root / "run")
    except (ValueError, KeyError, TypeError, OSError):
        result["installed"] = "invalid"
        code = 1
    if (root / ".upgrade.json").exists():
        receipt = read_state(root / ".upgrade.json")
        if receipt["phase"] not in ("preparing", "attempted") or not re.fullmatch(
            r"[0-9.]+(?:(?:a|b|rc)[0-9]+)?", receipt["claims"]["target"]
        ):
            raise ValueError("invalid receipt")
        result["phase"] = receipt["phase"]
        result["target"] = receipt["claims"]["target"]
    if (root / ".starts").exists():
        result["starts_300s"] = sum(0 <= time.monotonic() - t < 300 for t in read_state(root / ".starts"))
    try:
        snapshot = read_state(root / "status.json")
        pid = snapshot["pid"]
        if (
            type(pid) is int
            and pid > 1
            and 0 <= now - snapshot["updated_at"] < 90
            and start_ticks(pid) == snapshot["start_ticks"]
            and os.getpgid(pid) == int((root / ".runner-group").read_text())
        ):
            result.update(
                {
                    k: snapshot[k]
                    for k in (
                        "pid",
                        "epoch",
                        "framework",
                        "version",
                        "connection",
                        "last_ack",
                        "tasks",
                        "activity",
                        "updated_at",
                        "start_ticks",
                    )
                }
            )
            if code != 1:
                code = (
                    1
                    if result["connection"] != "connected"
                    else 0
                    if 0 <= now - result["last_ack"] < 90 and "phase" not in result
                    else 2
                )
    except (KeyError, OSError, ValueError, TypeError, IndexError):
        pass
    return result, code


def emit(value, as_json):
    print(
        json.dumps(value, ensure_ascii=False) if as_json else " ".join(f"{k}={v}" for k, v in value.items()), flush=True
    )


def log_rows(name, count, follow):
    check(LOGS, True)
    path = LOGS / name
    initial = True
    while True:
        check(path)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            if initial:
                stream.seek(max(0, os.fstat(stream.fileno()).st_size - LIMIT))
                if stream.tell():
                    stream.readline()
                yield from deque(stream, maxlen=count)
                initial = False
            if not follow:
                return
            while True:
                line = stream.readline(8192)
                if line:
                    yield line
                    continue
                time.sleep(0.2)
                try:
                    check(path)
                except FileNotFoundError:
                    continue
                if not os.path.samestat(os.fstat(stream.fileno()), path.stat()):
                    break


def events():
    for suffix in ("", ".1", ".2", ".3"):
        name = "errors.jsonl" + suffix
        if not os.path.lexists(LOGS / name):
            continue
        for row in reversed(list(log_rows(name, 1000, False))):
            try:
                data = json.loads(row)
                if type(data["at"]) is not int or data["component"] not in COMPONENTS:
                    raise ValueError
                for key in ("stage", "error"):
                    if data[key] is not None and not re.fullmatch("[a-zA-Z_]{1,64}", data[key]):
                        raise ValueError
                yield {k: data[k] for k in ("at", "component", "stage", "error")}
            except (ValueError, KeyError, TypeError):
                print("invalid event skipped", file=sys.stderr)


def safe_line(raw):
    line = raw[:2048].decode(errors="replace").strip()
    if re.search(
        r"(?i)bearer|token|ticket|secret|password|authorization|cookie|session|prompt|tool|[?]|arguments|messages", line
    ):
        return "[redacted]"
    return line


def online():
    url = urlsplit(os.environ["CHANNEL_ADAPTER_URL"])
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None or url.query or url.fragment:
        raise ValueError("invalid endpoint")
    conn = (http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection)(
        url.hostname, url.port, timeout=3
    )
    try:
        conn.request("HEAD", url.path)
        return conn.getresponse().status
    finally:
        conn.close()


def event_state(event, current):
    if event["component"] != "adapter" or event["stage"] != "disconnected":
        return "historical"
    if current.get("connection") == "connected" and current.get("last_ack", 0) > event["at"]:
        return "recovered"
    if current.get("connection") == "disconnected" and current.get("updated_at", 0) >= event["at"]:
        return "current"
    return "unknown"


def main(root, args):
    parser = argparse.ArgumentParser(prog="launcher")
    subs = parser.add_subparsers(dest="command", required=True)
    subs.add_parser("status")
    subs.add_parser("doctor").add_argument("--online", action="store_true")
    subs.add_parser("errors").add_argument("--limit", type=int, default=20)
    logs = subs.add_parser("logs")
    logs.add_argument("--component", choices=COMPONENTS, default="adapter")
    logs.add_argument("--tail", type=int, default=100)
    logs.add_argument("-f", action="store_true")
    as_json = "--json" in args
    opts = parser.parse_args([x for x in args if x != "--json"])
    try:
        if opts.command in ("status", "doctor"):
            value, code = status(root)
            last = next(events(), None)
            if last:
                value["recent_event"] = last
                value["event_state"] = event_state(last, value)
            if getattr(opts, "online", False):
                value["http_status"] = online()
                if value["http_status"] >= 500:
                    code = 1
            emit(value, as_json)
            return code
        count = opts.limit if opts.command == "errors" else opts.tail
        if not 1 <= count <= 1000:
            parser.error("invalid count")
        if opts.command == "errors":
            try:
                current, _ = status(root)
            except (KeyError, ValueError, OSError, TypeError):
                current = {}
            for index, data in enumerate(events()):
                if index >= count:
                    break
                data["state"] = event_state(data, current)
                emit(data, as_json)
        else:
            for line in log_rows(opts.component + ".log", count, opts.f):
                emit({"line": safe_line(line)}, as_json)
        return 0
    except (ValueError, OSError, TypeError, KeyError, http.client.HTTPException):
        emit({"state": "unknown"}, as_json)
        return 2
