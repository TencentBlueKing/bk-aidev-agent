import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from aidev_agent_adapter.runtimes.openclaw import runner as openclaw_runner
from aidev_agent_adapter.runtimes.openclaw.runner import (
    DEFAULT_MAX_CONCURRENT_TURNS,
    GATEWAY_PORT,
    configure_gateway,
    recover_stale_gateway_lock,
    run_runner_with_gateway,
    wait_for_gateway,
)
from aidev_agent_adapter.telemetry import otel
from aidev_agent_adapter.telemetry.otel import configure_otel


async def test_register_only_after_gateway_is_ready(monkeypatch):
    responses = iter([503, 200])
    probes = []

    async def get(client, url):
        probes.append(url)
        return httpx.Response(next(responses))

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    await wait_for_gateway(SimpleNamespace(returncode=None))
    assert probes == ["http://127.0.0.1:18789/readyz"] * 2


async def test_gateway_exit_is_reported_before_registration():
    with pytest.raises(RuntimeError, match="status 7"):
        await wait_for_gateway(SimpleNamespace(returncode=7))


async def test_run_runner_with_gateway_aborts_when_gateway_exits():
    cancelled = False

    async def fake_runner():
        nonlocal cancelled
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled = True
            raise

    class _DyingGateway:
        async def wait(self):
            await asyncio.sleep(0.02)
            return 137

    with pytest.raises(RuntimeError, match="status 137"):
        await run_runner_with_gateway(_DyingGateway(), fake_runner())
    assert cancelled is True


def test_configure_otel_skips_missing_plugin_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(otel, "OTEL_PLUGIN_DIR", Path(tmp_path / "missing-plugin"))
    monkeypatch.setattr(otel.trace, "set_tracer_provider", lambda provider: None)
    monkeypatch.setattr(otel.metrics, "set_meter_provider", lambda provider: None)
    settings = SimpleNamespace(native_config={}, engine_env={})
    tracer_provider, meter_provider = configure_otel(settings, "http://127.0.0.1:4318")
    tracer_provider.shutdown()
    meter_provider.shutdown()
    assert "diagnostics" not in settings.native_config
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in settings.engine_env


def test_configure_gateway_disables_runtime_hot_reload_and_hardens_defaults():
    settings = SimpleNamespace(
        prompt_timeout=300,
        engine_env={"OPENCLAW_SKIP_CHANNELS": "0"},
        native_config={
            "gateway": {
                "mode": "remote",
                "bind": "0.0.0.0",
                "port": 9999,
                "reload": {"mode": "hybrid"},
                "controlUi": {"enabled": True},
            },
            "channels": {"discord": {"enabled": True}},
        },
    )
    configure_gateway(settings)
    assert settings.native_config["gateway"] == {
        "mode": "local",
        "bind": "loopback",
        "port": GATEWAY_PORT,
        "reload": {"mode": "off"},
        "controlUi": {"enabled": False},
    }
    assert "channels" not in settings.native_config
    assert settings.native_config["agents"]["defaults"] == {
        "skipBootstrap": True,
        "maxConcurrent": DEFAULT_MAX_CONCURRENT_TURNS,
        "timeoutSeconds": 300,
    }
    assert DEFAULT_MAX_CONCURRENT_TURNS == 10
    assert "logging" not in settings.native_config
    assert settings.native_config["models"]["catalogRefresh"] == {"enabled": False}
    assert settings.native_config["update"] == {"checkOnStart": False}
    assert "telemetry" not in settings.native_config
    assert settings.engine_env == {
        "OPENCLAW_SKIP_CHANNELS": "1",
        "OPENCLAW_SKIP_CRON": "1",
        "OPENCLAW_DISABLE_BONJOUR": "1",
        "OPENCLAW_NO_AUTO_UPDATE": "1",
        "OPENCLAW_SKIP_BROWSER_CONTROL_SERVER": "1",
        "DO_NOT_TRACK": "1",
        "CLAWHUB_DISABLE_TELEMETRY": "1",
    }


def test_configure_gateway_preserves_explicit_optional_overrides():
    settings = SimpleNamespace(
        prompt_timeout=450,
        engine_env={
            "OPENCLAW_SKIP_BROWSER_CONTROL_SERVER": "0",
            "DO_NOT_TRACK": "0",
            "CLAWHUB_DISABLE_TELEMETRY": "0",
        },
        native_config={
            "agents": {"defaults": {"maxConcurrent": 6, "timeoutSeconds": 600, "skipBootstrap": False}},
            "logging": {"redactSensitive": "all", "level": "info"},
            "models": {"catalogRefresh": {"enabled": True, "interval": 60}, "mode": "merge"},
            "update": {"checkOnStart": True, "channel": "stable"},
        },
    )
    configure_gateway(settings)
    assert settings.native_config["agents"]["defaults"] == {
        "skipBootstrap": True,
        "maxConcurrent": 6,
        "timeoutSeconds": 600,
    }
    assert settings.native_config["models"] == {"catalogRefresh": {"enabled": True, "interval": 60}, "mode": "merge"}
    assert settings.native_config["logging"] == {"level": "info"}
    assert settings.native_config["update"] == {"checkOnStart": True, "channel": "stable"}
    assert settings.engine_env["OPENCLAW_SKIP_BROWSER_CONTROL_SERVER"] == "0"
    assert settings.engine_env["DO_NOT_TRACK"] == "0"
    assert settings.engine_env["CLAWHUB_DISABLE_TELEMETRY"] == "0"
    assert settings.engine_env["OPENCLAW_SKIP_CHANNELS"] == "1"


@pytest.mark.parametrize(
    ("raw_update", "expected_update"),
    [
        ({"channel": "beta"}, {"channel": "beta", "checkOnStart": False}),
        ("invalid", "invalid"),
        (None, None),
    ],
)
def test_configure_gateway_handles_partial_and_malformed_update(raw_update, expected_update):
    settings = SimpleNamespace(
        prompt_timeout=300,
        engine_env={},
        native_config={"update": raw_update},
    )
    configure_gateway(settings)
    assert settings.native_config["update"] == expected_update


def _fake_subprocess_sequence(monkeypatch, responses: list[tuple[int, bytes]]):
    calls: list[tuple[str, ...]] = []
    iterator = iter(responses)

    class _FakeProc:
        def __init__(self, returncode: int, stdout: bytes):
            self.returncode = returncode
            self._stdout = stdout

        async def communicate(self):
            return self._stdout, b""

    async def fake_exec(*args, **kwargs):
        calls.append(args)
        code, payload = next(iterator)
        return _FakeProc(code, payload)

    monkeypatch.setattr(openclaw_runner.asyncio, "create_subprocess_exec", fake_exec)
    return calls


async def test_recover_stale_gateway_lock_clean_start(monkeypatch):
    calls = _fake_subprocess_sequence(monkeypatch, [(0, json.dumps({"present": False, "holders": []}).encode())])
    assert await recover_stale_gateway_lock("/usr/local/bin/openclaw", {"OPENCLAW_STATE_DIR": "/s"}) == "clean_start"
    assert calls == [("/usr/local/bin/openclaw", "gateway", "recover-lock", "--json")]


async def test_recover_stale_gateway_lock_confirms_present_lock(monkeypatch):
    fingerprint = "a" * 64
    calls = _fake_subprocess_sequence(
        monkeypatch,
        [
            (0, json.dumps({"present": True, "confirmation": fingerprint, "holders": ["old"]}).encode()),
            (0, json.dumps({"recovered": True}).encode()),
        ],
    )
    assert await recover_stale_gateway_lock("/usr/local/bin/openclaw", {"OPENCLAW_STATE_DIR": "/s"}) == "recovered"
    assert calls == [
        ("/usr/local/bin/openclaw", "gateway", "recover-lock", "--json"),
        ("/usr/local/bin/openclaw", "gateway", "recover-lock", "--json", "--confirm", fingerprint),
    ]


@pytest.mark.parametrize(
    "responses",
    [
        [(1, b"")],
        [(0, json.dumps({"present": True, "confirmation": "not-hex"}).encode())],
        [
            (0, json.dumps({"present": True, "confirmation": "b" * 64}).encode()),
            (0, json.dumps({"recovered": False}).encode()),
        ],
        [(0, json.dumps({"present": "unknown"}).encode())],
    ],
)
async def test_recover_stale_gateway_lock_rejects_invalid_or_failed_recovery(monkeypatch, responses):
    _fake_subprocess_sequence(monkeypatch, responses)
    with pytest.raises(RuntimeError):
        await recover_stale_gateway_lock("/usr/local/bin/openclaw", {"OPENCLAW_STATE_DIR": "/s"})


@pytest.mark.parametrize(
    ("models", "expected"),
    [
        (
            {"mode": "merge", "catalogRefresh": {"interval": 60}},
            {"mode": "merge", "catalogRefresh": {"interval": 60, "enabled": False}},
        ),
        ({"catalogRefresh": None}, {"catalogRefresh": None}),
        (["invalid"], ["invalid"]),
    ],
)
def test_catalog_refresh_partial_and_malformed(models, expected):
    settings = SimpleNamespace(prompt_timeout=300, engine_env={}, native_config={"models": models})
    configure_gateway(settings)
    assert settings.native_config["models"] == expected
