"""Reject malformed identities, non-JSON values and invalid server budgets."""

import pytest
from pydantic import ValidationError

from aidev_agent.core.tools.ptc.protocol import PtcError, encode, validate_event
from aidev_agent.pydantic_models import AgentConfig, PtcSettings


@pytest.mark.parametrize("value", [float("nan"), {"x": object()}, "x" * 50])
def test_invalid_or_oversized_values(value):
    with pytest.raises(PtcError):
        encode(value, limit=10)


@pytest.mark.parametrize("changes", [{"execution_id": "other"}, {"seq": True}, {"runner_instance_id": "other"}])
def test_event_identity_and_sequence(changes):
    event = {
        "protocol_version": 1,
        "execution_id": "exec",
        "runner_instance_id": "runner",
        "type": "finished",
        "seq": 1,
    }
    with pytest.raises(PtcError):
        validate_event({**event, **changes}, "exec", "runner")


@pytest.mark.parametrize("settings", [{"http_timeout": 20}, {"runtime_name": ""}])
def test_invalid_settings(settings):
    with pytest.raises(ValidationError):
        PtcSettings(**settings)


@pytest.mark.parametrize("value", [None, "local"])
def test_runtime_name_defaults_to_environment_at_instance_creation(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("BKAI_TOOL_PTC_RUNTIME_NAME", raising=False)
    else:
        monkeypatch.setenv("BKAI_TOOL_PTC_RUNTIME_NAME", value)
    assert PtcSettings().runtime_name == (value or "paas_sandbox_file-kit")
    assert PtcSettings(runtime_name="explicit").runtime_name == "explicit"


@pytest.mark.parametrize(
    "value, expected", [(None, False), ("true", True), ("false", False), ("1", True), ("0", False)]
)
def test_enabled_defaults_to_environment_at_instance_creation(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("BKAI_TOOL_PTC_ENABLED", raising=False)
    else:
        monkeypatch.setenv("BKAI_TOOL_PTC_ENABLED", value)
    assert PtcSettings().enabled is expected
    config = AgentConfig(agent_code="test", agent_name="test", chat_model="test", non_thinking_llm="test")
    assert config.ptc_settings.enabled is expected


@pytest.mark.parametrize("value, explicit", [("true", False), ("false", True)])
def test_agent_setting_overrides_environment_default(monkeypatch, value, explicit):
    monkeypatch.setenv("BKAI_TOOL_PTC_ENABLED", value)
    config = AgentConfig(
        agent_code="test",
        agent_name="test",
        chat_model="test",
        non_thinking_llm="test",
        ptc_settings={"enabled": explicit},
    )
    assert config.ptc_settings.enabled is explicit
