"""守护解释器入口，不依赖 Adapter 环境。"""

import os
import sys
import time

import diagnostics
from installer import ROOT, claim_group, install, probe, record_start
from recovery import recover


def main(args):
    os.umask(0o077)
    if args and args[0] != "--install-only":
        return diagnostics.main(ROOT, args)
    if args:
        if len(args) != 2 or (ROOT / "run").exists():
            raise ValueError("invalid installation request")
        diagnostics.event("install")
        archive = ROOT / "install.zip"
        version = install(ROOT, archive, args[1])
        (ROOT / "run.next").rename(ROOT / "run")
        probe(ROOT, version)
        (ROOT / "bundle").mkdir(mode=0o700, exist_ok=True)
        archive.unlink()
        return 0
    claim_group(ROOT)
    os.environ.pop("AIDEV_ACCESS_TOKEN", None)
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
