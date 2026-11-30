from unittest.mock import AsyncMock

import pytest
from aidev_agent_adapter.protocols.models import ReloadConfiguration
from aidev_agent_adapter.runtimes.openclaw import runner
from pydantic import ValidationError


@pytest.mark.parametrize("revision", ["../outside", "", "a" * 63, "F" * 64])
def test_reload_validates_revision_before_stopping_gateway(revision):
    with pytest.raises(ValidationError):
        ReloadConfiguration(revision=revision, generation=2, mcp={}, access_token="test", proof="receipt")


async def test_failed_candidate_restarts_previous_revision_and_reports_rollback(settings, monkeypatch):
    first = "a" * 64
    second = "b" * 64
    settings.source_revision, settings.generation = first, 1
    settings.engine_env["AIDEV_MCP_OLD"] = "old-private-value"
    change = {
        "revision": second,
        "generation": 2,
        "mcp": {},
        "proof": "change-receipt",
        "access_token": "test-new-grant",
    }
    attempts = []

    async def run(profile, preview, binary, prompt, receipt):
        attempts.append((profile.source_revision, dict(receipt), dict(profile.engine_env)))
        if len(attempts) == 1:
            return change
        if len(attempts) == 2:
            raise RuntimeError("Gateway readiness failed")

    monkeypatch.setattr(runner, "run_generation", AsyncMock(side_effect=run))
    await runner.supervise(settings, {}, "openclaw", None)
    assert [revision for revision, _, _ in attempts] == [first, second, first]
    assert "AIDEV_MCP_OLD" not in attempts[1][2]
    assert attempts[2][1] == {"reload_proof": "change-receipt", "reload_failed": True}
    assert attempts[2][2]["AIDEV_MCP_OLD"] == "old-private-value"
