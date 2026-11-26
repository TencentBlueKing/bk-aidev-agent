"""Real subprocess bridge fixtures; production never falls back to local exec."""

import asyncio
import base64
import contextlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
from importlib.resources import files
from pathlib import Path

import pytest

from aidev_agent.core.tools.ptc.protocol import PtcError, encode
from aidev_agent.core.tools.ptc.session import PtcSessionManager
from aidev_agent.pydantic_models import PtcSettings


class LocalBridge:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="ptct-", dir="/tmp"))
        self.script = str(files("aidev_agent.core.tools.ptc.sandbox_assets").joinpath("runner.py"))
        self.requests = []
        self.events = []
        self.drop_operation = None
        self.dropped = False

    def run(self, request):
        self.requests.append(request.copy())
        root = self.root / request["execution_id"]
        data = encode(request)
        if len(data) > 48 * 1024:
            payload_file = self.root / f"payload-{uuid.uuid4().hex}.json"
            payload_file.write_bytes(data)
            command = [sys.executable, self.script, "exchange-file", str(root), str(payload_file)]
        else:
            payload = base64.b64encode(data).decode("ascii")
            command = [sys.executable, self.script, "exchange", str(root), payload]
        result = subprocess.run(
            command,
            capture_output=True,
            timeout=10,
            check=True,
        )
        event = json.loads(result.stdout)
        self.events.append(event)
        if request["op"] == self.drop_operation and not self.dropped:
            self.dropped = True
            raise PtcError("TRANSPORT_UNCERTAIN", "Injected lost HTTP response")
        return event

    async def exchange(self, request, timeout=None):
        return await asyncio.to_thread(self.run, request)

    def bind_runtime_state(self, state):
        self.runtime_state = state

    def close(self):
        identities = {event.get("execution_id"): event for event in self.events if "supervisor_pid" in event}
        for execution_id, event in identities.items():
            with contextlib.suppress(Exception):
                self.run({"protocol_version": 1, "execution_id": execution_id, "op": "cancel"})
            with contextlib.suppress(ProcessLookupError):
                os.kill(event["supervisor_pid"], signal.SIGTERM)
        shutil.rmtree(self.root, ignore_errors=True)


@pytest.fixture
def bridge():
    value = LocalBridge()
    try:
        yield value
    finally:
        value.close()


@pytest.fixture
def session_factory(bridge):
    def create(settings):
        manager = PtcSessionManager(None, settings)
        manager.exchange = bridge.exchange
        return manager

    return create


@pytest.fixture
def ptc_settings():
    return PtcSettings(enabled=True, wait_seconds=1)


@pytest.fixture
def request_factory():
    execution_id = uuid.uuid4().hex

    def make(operation="start", code="result = 1", **fields):
        request = {"protocol_version": 1, "execution_id": execution_id, "op": operation, "wait_seconds": 1}
        if operation == "start":
            request.update(
                code=code, inputs={}, limits={"execution_seconds": 10, "max_tool_calls": 10, "max_log_bytes": 4096}
            )
        return {**request, **fields}

    return make


@pytest.fixture
def local_file_kit(tmp_path):
    """Mock PaaS HTTP with real processes/files in a shared sandbox filesystem."""
    from unittest.mock import MagicMock

    from aidev_agent.core.tools.ptc.sandbox_assets.runner import socket_path_for
    from aidev_agent.core.tools.runtime_tools.paas_backend import ExecResult, PaasSandboxBackend

    backend = PaasSandboxBackend(
        client=MagicMock(),
        snapshot="file-kit",
        snapshot_entrypoint=[],
        env_vars={},
        sandbox_id="shared-file-kit",
    )
    uploads, roots = set(), set()

    def upload(sandbox_id, path, content):
        assert sandbox_id == "shared-file-kit"
        destination = Path(path) if Path(path).is_absolute() else tmp_path / path
        destination.write_bytes(content)
        uploads.add(destination)

    def execute(sandbox_id, command, **kwargs):
        assert sandbox_id == "shared-file-kit"
        if isinstance(command, str):
            command = ["bash", "-c", command]
        if command[0] == "python3":
            command = [sys.executable, *command[1:]]
        if command[:2] == ["bash", "-c"]:
            parts = shlex.split(command[2])
            for operation in ("exchange", "exchange-file"):
                if operation in parts:
                    root = Path(parts[parts.index(operation) + 1])
                    roots.add(root if root.is_absolute() else tmp_path / root)
        environment = {**os.environ, "STORAGE_PATH": str(tmp_path), "ACCESS_TOKEN": "file-kit-token"}
        result = subprocess.run(command, capture_output=True, timeout=10, env=environment, cwd=tmp_path)
        return ExecResult(result.stdout.decode(), result.stderr.decode(), result.returncode)

    backend.upload_file = MagicMock(side_effect=upload)
    backend.exec_command = MagicMock(side_effect=execute)
    backend.close = MagicMock()
    try:
        yield backend, tmp_path, roots
    finally:
        script = str(files("aidev_agent.core.tools.ptc.sandbox_assets").joinpath("runner.py"))
        for root in roots:
            request = {"protocol_version": 1, "execution_id": root.name[4:], "op": "shutdown"}
            if socket_path_for(root).exists():
                with contextlib.suppress(Exception):
                    payload = base64.b64encode(encode(request)).decode()
                    subprocess.run(
                        [sys.executable, script, "exchange", str(root), payload], capture_output=True, timeout=5
                    )
            shutil.rmtree(root, ignore_errors=True)
        for path in uploads:
            path.unlink(missing_ok=True)
            Path(str(path) + ".closed").unlink(missing_ok=True)


def read_bridge_request(command, cwd):
    if isinstance(command, str):
        command = shlex.split(command)
    elif command[:2] == ["bash", "-c"]:
        command = shlex.split(command[2])
    if "exchange" in command:
        index = command.index("exchange")
        return json.loads(base64.b64decode(command[index + 2]))
    if "exchange-file" in command:
        index = command.index("exchange-file")
        return json.loads((cwd / command[index + 2]).read_text())
    return {}


@pytest.fixture
def request_from_command():
    return lambda command: read_bridge_request(command, Path.cwd())


@pytest.fixture
def timeout_after_execute(local_file_kit):
    """Run a real bridge, then discard its response as a simulated HTTP timeout."""
    backend, storage, _ = local_file_kit

    def inject(operation, timeout_type):
        execute = backend.exec_command.side_effect
        requests = []

        def discard_response(sandbox_id, command, **kwargs):
            request = read_bridge_request(command, storage)
            response = execute(sandbox_id, command, **kwargs)
            if request.get("op") == operation:
                requests.append(request.copy())
                if len(requests) == 1:
                    raise timeout_type("Injected HTTP timeout after successful delivery")
            return response

        backend.exec_command.side_effect = discard_response
        return backend, requests

    return inject


@pytest.fixture
def fresh_file_kit(local_file_kit):
    backend, storage, _ = local_file_kit
    backend._sandbox_id = None
    backend._app_code = "app"
    backend.client.create_sandbox.request.return_value.json.return_value = {"uuid": "shared-file-kit"}
    backend.client.create_agent_sandbox_volume.request.return_value.json.return_value = {"uuid": "session-volume"}
    return backend, storage
