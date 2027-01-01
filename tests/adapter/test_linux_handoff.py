"""在隔离容器中由真实 Supervisor 重启测试替身，所有身份均为虚构值。"""

import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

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
        self.assertTrue((ROOT / ".upgrade.json").exists())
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
