"""可选 Linux 原生测试。只使用独立 HOME、空项目、回环 Responses 和显式指定的 Codex。"""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from aidev_agent_adapter.services.device import LocalEnvironment, heartbeat, run_device
from aidev_agent_adapter.services.supervisor import RuntimeSupervisor, confined_command
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve


def test_executable_binding(tmp_path):
    binary = tmp_path / "codex"
    binary.touch(mode=0o700)
    args = confined_command(("codex", "app-server"), tmp_path, tmp_path, binary)
    assert args[-2:] == ["/opt/aidev/codex", "app-server"]
    assert args[args.index(str(binary)) - 1] == "--ro-bind"
    binary.chmod(0o777)
    with pytest.raises(PermissionError):
        confined_command(("codex", "app-server"), tmp_path, tmp_path, binary)
    with pytest.raises(PermissionError):
        confined_command(("agy", "acp"), tmp_path, tmp_path, binary)


def test_binary_must_be_outside_workspace(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    binary = project / "codex"
    binary.touch(mode=0o700)
    profile = dict(
        endpoint="https://gateway.example/runtime",
        executables={"codex": str(binary)},
        workspaces={"w": str(project)},
        instances={"i": {"engine": "codex", "workspace_id": "w"}},
    )
    with pytest.raises(PermissionError):
        LocalEnvironment(profile)
    link = tmp_path / "codex"
    link.symlink_to(binary)
    with pytest.raises(PermissionError):
        LocalEnvironment({**profile, "executables": {"codex": str(link)}})


async def test_unsupported_host_refuses_start(tmp_path, monkeypatch):
    config = tmp_path / "profile"
    workspace = tmp_path / "project"
    workspace.mkdir()
    profile = dict(
        endpoint="https://gateway.example/runtime",
        workspaces={"w": str(workspace)},
        instances={"i": {"engine": "codex", "workspace_id": "w"}},
    )
    config.write_text(json.dumps(profile))
    state = tmp_path / "profile.device"
    state.touch(mode=0o600)
    state.write_text(json.dumps(dict(fingerprint=LocalEnvironment(profile).fingerprint())))
    monkeypatch.setenv("AIDEV_DEVICE_AUTHORIZATION", "test-only")
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(RuntimeError, match="Linux bubblewrap"):
        await run_device(config, "start")


class Responses(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["content-length"]))
        if self.headers.get("content-encoding") == "zstd":
            raw = subprocess.check_output(["zstd", "-dc"], input=raw)
        self.server.history.append(b"first-marker" in raw)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(kind, **fields):
            data = json.dumps(dict(type=kind, **fields))
            self.wfile.write(f"event: {kind}\ndata: {data}\n\n".encode())
            self.wfile.flush()

        rid = f"resp_{len(self.server.history)}"
        emit("response.created", response={"id": rid})
        if b"please-hold" in raw and b"next-marker" not in raw:
            self.server.waiting.set()
            self.server.release.wait(25)
            return
        item = dict(id="msg_" + rid, type="message", role="assistant", content=[])
        emit("response.output_item.added", item=item)
        emit("response.output_text.delta", delta="local-ok", item_id=item["id"], output_index=0, content_index=0)
        item["content"] = [dict(type="output_text", text="local-ok")]
        emit("response.output_item.done", item=item)
        emit("response.completed", response=dict(id=rid, status="completed", output=[item]))


@pytest.fixture
def native(tmp_path):
    binary = os.environ.get("AIDEV_TEST_CODEX_BINARY")
    if not binary or not Path("/usr/bin/bwrap").exists():
        pytest.skip("requires Linux bwrap and AIDEV_TEST_CODEX_BINARY")
    workspace = tmp_path / "project"
    workspace.mkdir()
    env = LocalEnvironment(
        dict(
            endpoint="https://gateway.example/runtime",
            executables={"codex": binary},
            workspaces={"w": str(workspace)},
            instances={"i": {"engine": "codex", "workspace_id": "w"}},
        )
    )
    supervisor = RuntimeSupervisor(env, tmp_path / "state", "local")
    home = supervisor.root / "i" / hashlib.sha256(b"t").hexdigest() / ".codex"
    home.mkdir(parents=True)
    with ThreadingHTTPServer(("127.0.0.1", 0), Responses) as server:
        server.history = []
        server.waiting = threading.Event()
        server.release = threading.Event()
        (home / "config.toml").write_text(
            f'model_provider="fixture"\nmodel="gpt-5.4"\n[model_providers.fixture]\nname="fixture"\nbase_url="http://127.0.0.1:{server.server_port}/v1"\nwire_api="responses"\n'
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield supervisor, server
        finally:
            server.release.set()
            server.shutdown()


async def request(socket, packet):
    frame = json.loads(await socket.recv())
    assert frame == {"type": "device.heartbeat", "epoch": 1}
    await socket.send(json.dumps(dict(type="device.ack", epoch=1, packet=packet, request_id="request")))
    reply = json.loads(await socket.recv())
    assert reply["type"] == "device.result" and reply["request_id"] == "request"
    return reply["result"]


async def exercise(socket, server):
    assert json.loads(await socket.recv())["type"] == "device.register"
    await socket.send(json.dumps(dict(type="device.registered", epoch=1)))
    packet = dict(epoch=1, device_id="local", workspace_id="w", instance_id="i", thread_id="t")
    for run, text in enumerate(("first-marker", "please-hold", "next-marker")):
        frame = dict(packet, run_id=str(run))
        result = await request(socket, dict(frame, type="chat.start", text=text))
        assert result["events"][0]["event"]["type"] == "RUN_STARTED"
        if run == 1:
            assert await asyncio.to_thread(server.waiting.wait, 15)
            await request(socket, dict(frame, type="chat.stop"))
        while True:
            result = await request(socket, dict(frame, type="chat.resume", after=0))
            events = [row["event"] for row in result["events"]]
            if events[-1]["type"] in {"RUN_FINISHED", "RUN_ERROR"}:
                break
        if run == 1:
            assert events[-1].get("code") == "CANCELLED"
        else:
            assert events[-1]["type"] == "RUN_FINISHED", events[-1].get("code")
            assert any(e.get("delta") == "local-ok" for e in events)
    assert server.history == [True, True, True]


async def test_native_stop_resume(native):
    supervisor, server = native
    peer = asyncio.get_running_loop().create_future()

    async def accept(socket):
        peer.set_result(socket)
        await socket.wait_closed()

    try:
        async with asyncio.timeout(75), serve(accept, "127.0.0.1", 0) as gateway:
            port = gateway.sockets[0].getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}", proxy=None) as client:
                runner = asyncio.create_task(heartbeat(client, {"device_id": "local", "secret": "test"}, supervisor))
                try:
                    await exercise(await peer, server)
                finally:
                    runner.cancel()
                    await asyncio.gather(runner, return_exceptions=True)
    finally:
        await supervisor.close()


def test_linux_mount_policy(native, tmp_path):
    workspace = tmp_path / "project"
    home = tmp_path / "home"
    home.mkdir()
    probe = "import os; from pathlib import Path; assert not os.access('/workspace',os.W_OK); Path('/home/agent/check').touch(); assert not os.getenv('AIDEV_ACCESS_TOKEN')"
    args = confined_command(("/usr/bin/python3", "-c", probe), workspace, home)
    subprocess.run(args, env={"HOME": "/home/agent"}, check=True, timeout=10)
    assert (home / "check").exists()
