# -*- coding: utf-8 -*-
from types import SimpleNamespace

import pytest

from aidev_agent.packages.resource_manager import DISABLED_OBSERVABILITY_PAYLOAD
from aidev_agent.packages.resource_manager.agent import AgentResourceManager


class _FakeObservabilityApi:
    def __init__(self, response=None, error: Exception | None = None):
        self.response = response
        self.error = error
        self.calls: list[dict] = []

    def get_agent_observability(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


class _StubResourceManager(AgentResourceManager):
    def __init__(self, api: _FakeObservabilityApi, **kwargs):
        super().__init__(**kwargs)
        self._fake_api = api
        self.get_client_calls = 0

    def get_client(self, **kwargs):
        self.get_client_calls += 1
        return SimpleNamespace(api=self._fake_api)


def test_get_agent_observability_normalizes_valid_payload():
    api = _FakeObservabilityApi(
        response={
            "data": {
                "enabled": True,
                "bkmonitor_url": "https://bkmonitor.example.com///",
                "space_uid": " bksaas__demo ",
                "app_name": " bkapp_demo_prod ",
                "trace_url_template": (
                    " https://bkmonitor.example.com/?space_uid=bksaas__demo"
                    "#/trace/home?app_name=bkapp_demo_prod&search_type=accurate&sceneMode=trace&trace_id={trace_id} "
                ),
            }
        }
    )
    rm = _StubResourceManager(api)

    normalized = rm.get_agent_observability(username="alice", environment="prod")

    assert normalized == {
        "enabled": True,
        "bkmonitor_url": "https://bkmonitor.example.com",
        "space_uid": "bksaas__demo",
        "app_name": "bkapp_demo_prod",
        "trace_url_template": (
            "https://bkmonitor.example.com/?space_uid=bksaas__demo"
            "#/trace/home?app_name=bkapp_demo_prod&search_type=accurate&sceneMode=trace&trace_id={trace_id}"
        ),
    }


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "bad",
        {"enabled": False},
        {"enabled": True, "trace_url_template": ""},
        {"enabled": True, "trace_url_template": "javascript:alert(1)?trace_id={trace_id}"},
        {"enabled": True, "trace_url_template": "https://bkmonitor.example.com/#/trace/home"},
    ],
)
def test_get_agent_observability_fails_closed_on_invalid_payload(raw):
    api = _FakeObservabilityApi(response={"data": raw})
    rm = _StubResourceManager(api)

    assert rm.get_agent_observability(username="alice", environment="prod") == DISABLED_OBSERVABILITY_PAYLOAD


def test_get_agent_observability_short_circuits_on_empty_username():
    api = _FakeObservabilityApi()
    rm = _StubResourceManager(api)

    assert rm.get_agent_observability(username="   ") == DISABLED_OBSERVABILITY_PAYLOAD
    assert rm.get_client_calls == 0
    assert api.calls == []


@pytest.mark.parametrize("raw_env", ["stag", "dev", "prod", ""])
def test_get_agent_observability_forwards_raw_bkpaas_environment_and_user(monkeypatch, raw_env):
    monkeypatch.setattr("aidev_agent.packages.resource_manager.base.settings.BKPAAS_ENVIRONMENT", raw_env)
    api = _FakeObservabilityApi(
        response={
            "data": {
                "enabled": True,
                "bkmonitor_url": "https://bkmonitor.example.com",
                "space_uid": "bksaas__demo",
                "app_name": "bkapp_demo",
                "trace_url_template": (
                    "https://bkmonitor.example.com/?space_uid=bksaas__demo"
                    "#/trace/home?app_name=bkapp_demo&search_type=accurate&sceneMode=trace&trace_id={trace_id}"
                ),
            }
        }
    )
    rm = _StubResourceManager(api)

    result = rm.get_agent_observability(username="alice")

    assert result["enabled"] is True
    assert len(api.calls) == 1
    assert api.calls[0]["params"] == {"environment": raw_env}
    assert api.calls[0]["headers"] == {"X-BKAIDEV-USER": "alice"}
    assert api.calls[0]["timeout"] == 3


def test_get_agent_observability_fails_closed_on_api_error():
    api = _FakeObservabilityApi(error=RuntimeError("timeout"))
    rm = _StubResourceManager(api)

    assert rm.get_agent_observability(username="alice", environment="prod") == DISABLED_OBSERVABILITY_PAYLOAD
