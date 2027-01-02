import json
import subprocess
import sys

import pytest


@pytest.mark.parametrize("engine", ["hermes", "pi", "opencode", "openclaw", None, "invalid-json"])
def test_launcher_import_scope_in_fresh_process(engine):
    env = {"PYTHONDONTWRITEBYTECODE": "1"}
    if engine:
        env["CHANNEL_RUNNER_TICKET"] = "test"
        env["AIDEV_ADAPTER_CONFIG"] = "{" if engine == "invalid-json" else json.dumps({"engine": engine})
    code = """
import sys
from aidev_agent_adapter.runtimes import registry
print(",".join(sorted(name.split(".")[-2] for name in sys.modules
                       if name.startswith("aidev_agent_adapter.runtimes.") and name.endswith(".runner"))))
"""
    loaded = subprocess.check_output([sys.executable, "-c", code], env=env, text=True, timeout=20)
    expected = "hermes,openclaw,opencode,pi" if engine in (None, "invalid-json") else engine
    assert loaded.strip() == expected
