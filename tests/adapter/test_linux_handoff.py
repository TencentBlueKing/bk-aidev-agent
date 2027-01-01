"""在隔离容器中由真实 Supervisor 重启测试替身，所有身份均为虚构值。"""

import json
import os
import ssl
import subprocess
import sys
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

ROOT = Path("/app/adapter")


@unittest.skipUnless(sys.platform == "linux" and os.getenv("ADAPTER_ISOLATED_TEST") == "1", "requires isolated Linux")
class HandoffTest(unittest.TestCase):
    def test_supervisor_refresh(self):
        run = ROOT / "run"
        run.mkdir()
        env = ROOT / ".venv"
        site = env / "lib/python3.11/site-packages"
        (site / "aidev_agent_adapter").mkdir(parents=True)
        (site / "aidev_agent_adapter/cli.py").touch()
        meta = site / "aidev_agent_adapter-1.2.3.dist-info"
        meta.mkdir()
        (meta / "METADATA").touch()
        (env / "bin").mkdir()
        (env / "bin/python").symlink_to(sys.executable)
        for location in (run, env):
            (location / ".digest").write_text(json.dumps("a" * 64))
        (run / "manifest.json").write_text(
            json.dumps(dict(version="1.2.3", schema_version=1, launcher_contract_version=1, default_impl="python"))
        )
        claims = dict(
            sandbox="7", epoch=1, operation="one", launcher_contract_version=1, target="1.2.3", sha256="a" * 64
        )
        received = []

        class Gateway(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                auth = self.headers.get("X-Bkapi-Authorization")
                received.append(
                    (
                        self.path,
                        "credential_version" not in body,
                        auth is None and "X-Bk-Tenant-Id" not in self.headers,
                        self.headers["X-Runner-Ticket"] == "allocation-one",
                    )
                )
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(dict(claims, phase="attempted", action="keep")).encode())

        server = HTTPServer(("127.0.0.1", 0), Gateway)
        cert = ROOT / "test.pem"
        key = ROOT / "test.key"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-keyout",
                key,
                "-out",
                cert,
            ],
            check=True,
            capture_output=True,
        )
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        Thread(target=server.serve_forever, daemon=True).start()
        (ROOT / "candidate").write_text(json.dumps(dict(claims=claims, phase="attempted")))
        cli = env / "bin/aidev-agent-adapter"
        cli.write_text("""#!/usr/local/bin/python
import os,time
from pathlib import Path
from credentials import CredentialStore
store=CredentialStore()
assert "AIDEV_ACCESS_TOKEN" not in os.environ and not store.token
if store.version==1:
    assert store.update("fictional-2",version=2)
    assert not store.update("fictional-1",version=1)
    Path("/app/adapter/candidate").rename("/app/adapter/.upgrade.json")
    raise SystemExit(1)
assert store.version==2
assert not store.update("other", version=2)
assert store.update("fictional-2",version=2)
assert store.apply_reload_token("fictional-3",version=3)=="fictional-3"
Path("/app/adapter/ready").touch()
time.sleep(30)
""")
        cli.chmod(0o700)
        settings = dict(
            os.environ,
            SSL_CERT_FILE=str(cert),
            CHANNEL_RUNNER_URL=f"wss://127.0.0.1:{server.server_port}/runner",
            CHANNEL_ADAPTER_URL=f"https://127.0.0.1:{server.server_port}/prefix/authorize",
            SANDBOX_ID="7",
            CHANNEL_RUNNER_TICKET="allocation-one",
            AIDEV_ADAPTER_CONFIG=json.dumps(dict(tenant_id="t", agent_app_code="app")),
            AIDEV_ACCESS_TOKEN="fictional-1",
        )
        with subprocess.Popen(
            [sys.executable, "-m", "supervisor.supervisord", "-n", "-c", ROOT / "supervisord.conf"],
            env=settings,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        ) as supervisor:
            try:
                for _ in range(120):
                    if (ROOT / "ready").exists() or supervisor.poll() is not None:
                        break
                    time.sleep(0.1)
            finally:
                supervisor.terminate()
                output = supervisor.communicate(timeout=10)[0]
        self.assertNotIn(b"fictional-", output)
        self.assertTrue((ROOT / "ready").exists())
        self.assertEqual(received, [("/prefix/authorize", True, True, True)])
        identity, version = json.loads((ROOT / ".credential-version").read_text())
        self.assertEqual(version, 3)
        state = Path("/dev/shm") / ("aidev-" + identity) / "credential"
        self.assertNotIn(b"fictional-", state.read_bytes())
        before = (ROOT / ".credential-version").read_bytes(), state.read_bytes()
        for bad in ("x" * 8193, "bad\nvalue", ""):
            result = subprocess.run(
                [sys.executable, "-I", "-B", ROOT / "launcher", "--refresh-stdin"],
                env={"AIDEV_HANDOFF_ID": identity},
                input=json.dumps([4, bad]).encode(),
                capture_output=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(before, ((ROOT / ".credential-version").read_bytes(), state.read_bytes()))
        self.assertEqual(state.stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(subprocess.run(["cat", state], user=1000, capture_output=True).returncode, 0)
        for path in Path("/app/logs").glob("*"):
            self.assertNotIn(b"fictional-", path.read_bytes())
        check = [
            sys.executable,
            "-c",
            "from recovery import restore_credential;from installer import ROOT;import os;restore_credential(ROOT);assert 'AIDEV_ACCESS_TOKEN' not in os.environ and os.environ['AIDEV_CREDENTIAL_VERSION']=='3'",
        ]

        def restore(**kw):
            return subprocess.run(check, env=dict(settings, **kw), capture_output=True).returncode

        self.assertEqual(restore(), 0)
        self.assertNotEqual(restore(CHANNEL_RUNNER_TICKET="allocation-two"), 0)
        pending = ROOT / ".credential-pending"
        pending.touch()
        self.assertNotEqual(restore(), 0)
        pending.unlink()
        state.chmod(0o644)
        self.assertNotEqual(restore(), 0)
        state.chmod(0o600)
        state.write_text("{}")
        self.assertNotEqual(restore(), 0)
        state.rename(state.with_suffix(".old"))
        state.symlink_to(state.with_suffix(".old"))
        self.assertNotEqual(restore(), 0)
