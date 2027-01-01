"""守护解释器入口，不依赖 Adapter 环境。"""

import json
import os
import re
import subprocess
import sys
import time

import diagnostics
from installer import ROOT, claim_group, install, probe, record_start
from recovery import handoff, recover, restore_credential


def main(args):
    os.umask(0o077)
    if args == ["--refresh-stdin"]:
        handoff(ROOT, os.environ["AIDEV_HANDOFF_ID"], json.loads(sys.stdin.buffer.read(32768)))
        return 0
    if args and args[0] != "--install-only":
        return diagnostics.main(ROOT, args)
    if args:
        if len(args) != 2 or not re.fullmatch("[0-9a-f]{64}", args[1]) or (ROOT / "run").exists():
            raise ValueError("invalid installation request")
        diagnostics.event("install")
        archive = ROOT / "install.zip"
        version = install(ROOT, archive, args[1])
        (ROOT / "run.next").rename(ROOT / "run")
        probe(ROOT, version)
        openclaw = ROOT.parent / "runtime/node_modules/openclaw"
        if openclaw.is_dir():
            subprocess.run(
                [
                    str(ROOT / ".venv/bin/python"),
                    "-I",
                    "-m",
                    "aidev_agent_adapter.runtimes.openclaw.trace_bridge",
                    str(openclaw),
                ],
                env={"PATH": os.defpath},
                check=True,
                timeout=30,
            )
        (ROOT / "bundle").mkdir(mode=0o700, exist_ok=True)
        archive.unlink()
        return 0
    claim_group(ROOT)
    restore_credential(ROOT)
    recover(ROOT)
    record_start(ROOT, time.monotonic())
    os.chdir(ROOT / "run")
    env = dict(os.environ, AIDEV_ADAPTER_SUPERVISED="1")
    for name in ("PYTHONPATH", "PYTHONHOME"):
        env.pop(name, None)
    cli = str(ROOT / ".venv/bin/aidev-agent-adapter")
    diagnostics.event("starting")
    os.execve(cli, [cli, "serve", "--runner"], env)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as exc:
        if len(sys.argv) == 1 or sys.argv[1] == "--install-only":
            diagnostics.event("startup_failed", type(exc).__name__)
        sys.exit(1)
