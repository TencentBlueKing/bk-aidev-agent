"""本地设备的显式授权清单。平台只获得实例 ID、引擎和工作区 ID。"""

import asyncio
import hashlib
import json
import os
import re
import secrets
import stat
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from .runner import DirectConnection, origin, send_frame
from .supervisor import RuntimeSupervisor, check_executable
from ..runtimes.driver import LOCAL_PROVIDERS

_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,64}")


class LocalEnvironment:
    def __init__(self, profile):
        self.endpoint = profile["endpoint"].rstrip("/")
        target = urlsplit(self.endpoint)
        if target.scheme != "https" or target.query or target.fragment:
            raise ValueError("expected HTTPS gateway")
        self.socket = "wss://" + self.endpoint.removeprefix("https://") + "/device/ws/"
        origin(self.socket)
        self.instances = profile["instances"]
        self.interactive = profile.get("interactive_approval") is True
        self.executables = {}
        for engine, value in profile.get("executables", {}).items():
            if engine not in LOCAL_PROVIDERS:
                raise ValueError("unsupported local engine")
            executable = Path(value)
            check_executable(engine, executable)
            self.executables[engine] = executable
        self.workspaces = {}
        for name, value in profile["workspaces"].items():
            path = Path(value)
            if not _IDENTIFIER.fullmatch(name) or not path.is_dir() or path.resolve() != path or path == path.parent:
                raise ValueError("invalid local workspace")
            self.workspaces[name] = path
        if any(exe.is_relative_to(root) for exe in self.executables.values() for root in self.workspaces.values()):
            raise PermissionError("local engine must be outside project workspaces")
        if not 1 <= len(self.instances) <= 32:
            raise ValueError("invalid instance count")
        for name, spec in self.instances.items():
            if not _IDENTIFIER.fullmatch(name) or set(spec) != {"workspace_id", "engine"}:
                raise ValueError("invalid instance")
            if spec["engine"] not in LOCAL_PROVIDERS or spec["workspace_id"] not in self.workspaces:
                raise ValueError("unknown local binding")

    def resolve(self, instance_id, workspace_id):
        spec = self.instances[instance_id]
        if spec["workspace_id"] != workspace_id:
            raise PermissionError
        path = self.workspaces[workspace_id]
        if path.resolve(strict=True) != path or not path.is_dir():
            raise PermissionError
        return LOCAL_PROVIDERS[spec["engine"]].command, path

    def fingerprint(self):
        data = [self.endpoint, self.instances, self.interactive, {k: str(v) for k, v in self.workspaces.items()}]
        if self.executables:
            data.append({name: str(path) for name, path in self.executables.items()})
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


async def heartbeat(socket, registration, supervisor=None, on_registered=None):
    await send_frame(socket, "device.register", device_id=registration["device_id"], secret=registration["secret"])
    reply = json.loads(await asyncio.wait_for(socket.recv(), 10))
    epoch = reply["epoch"]
    if reply["type"] != "device.registered" or type(epoch) is not int or epoch < 1:
        raise PermissionError
    if on_registered:
        on_registered()
    while True:
        await asyncio.sleep(1)
        await send_frame(socket, "device.heartbeat", epoch=epoch)
        ack = json.loads(await asyncio.wait_for(socket.recv(), 10))
        if ack.get("type") != "device.ack" or type(ack.get("epoch")) is not int or ack["epoch"] != epoch:
            raise PermissionError
        if "packet" in ack:
            packet = ack["packet"]
            if packet["device_id"] != registration["device_id"] or packet["epoch"] != epoch or supervisor is None:
                raise PermissionError
            try:
                result = await supervisor.dispatch(packet)
            except (ValueError, TypeError, KeyError, RuntimeError, OSError):
                result = {"error": "request rejected"}
            await send_frame(socket, "device.result", epoch=epoch, request_id=ack["request_id"], result=result)


async def run_device(config: Path, action: str):
    environment = LocalEnvironment(json.loads(config.read_text()))
    headers = {"X-Bkapi-Authorization": os.environ["AIDEV_DEVICE_AUTHORIZATION"]}
    state = config.with_suffix(config.suffix + ".device")
    if any(state.resolve().is_relative_to(path) for path in environment.workspaces.values()):
        raise PermissionError
    if action == "enroll":
        secret = secrets.token_hex(32)
        payload = {
            "type": "device.enroll",
            "digest": hashlib.sha256(secret.encode()).hexdigest(),
            "instances": environment.instances,
        }
        if state.exists() or state.is_symlink():
            raise FileExistsError
    else:
        with os.fdopen(os.open(state, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise PermissionError
            registration = json.load(stream)
        if registration["fingerprint"] != environment.fingerprint():
            raise PermissionError
        if action == "start":
            if sys.platform != "linux" or not os.access("/usr/bin/bwrap", os.X_OK):
                raise RuntimeError("local device execution requires Linux bubblewrap")
            if not re.fullmatch("[0-9a-f]{32}", registration["device_id"]):
                raise PermissionError
            supervisor = RuntimeSupervisor(environment, config.parent / ".device-state", registration["device_id"])
            try:
                await serve_device(environment.socket, headers, registration, supervisor)
            finally:
                await supervisor.close()
            return
        payload = {"type": "device." + action, "device_id": registration["device_id"]}
    async with httpx.AsyncClient(trust_env=False) as client:
        response = await client.post(environment.endpoint + "/device/", headers=headers, json=payload)
        response.raise_for_status()
        result = response.json()
    if action == "enroll":
        with os.fdopen(os.open(state, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
            json.dump(dict(device_id=result["device_id"], secret=secret, fingerprint=environment.fingerprint()), stream)
    elif action == "discover":
        print(json.dumps({"instances": result["instances"], "epoch": result["epoch"]}))


async def serve_device(url, headers, registration, supervisor):
    delay = 1

    def reset():
        nonlocal delay
        delay = 1

    while True:
        try:
            async with DirectConnection(url, additional_headers=headers, proxy=None) as socket:
                await heartbeat(socket, registration, supervisor, reset)
        except ConnectionClosed as exc:
            if exc.rcvd and exc.rcvd.code == 1008:
                raise PermissionError from None
        except InvalidStatus as exc:
            if exc.response.status_code not in (408, 429) and not 500 <= exc.response.status_code < 600:
                raise
        except PermissionError:
            raise
        except (TimeoutError, OSError, InvalidHandshake):
            pass
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30)
