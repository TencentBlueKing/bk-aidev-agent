import asyncio
import json
import os
import subprocess
import sys
from unittest.mock import AsyncMock, Mock

import pytest
from aidev_agent_adapter.runtimes import registry
from aidev_agent_adapter.services import runner, upgrade


@pytest.mark.parametrize("target", ["latest", "0.2.49;echo", "0.2.49 --extra-index-url", "../adapter", None])
def test_reject_untrusted_target_before_pip(monkeypatch, target):
    install = Mock()
    monkeypatch.setattr(subprocess, "run", install)
    with pytest.raises(ValueError):
        upgrade._install(target)
    install.assert_not_called()


def test_refuse_multiple_indexes(monkeypatch):
    monkeypatch.setenv("AIDEV_ADAPTER_INDEX_URL", "https://one.example/ https://two.example/")
    with pytest.raises(ValueError, match="single"):
        upgrade._install("0.2.999")


@pytest.mark.parametrize("explicit", [False, True])
def test_stage_isolated_wheel_and_remove_failed_probe(monkeypatch, tmp_path, explicit):
    monkeypatch.setenv("PIP_EXTRA_INDEX_URL", "https://image.example/simple/")
    monkeypatch.delenv("AIDEV_ADAPTER_INDEX_URL", raising=False)
    if explicit:
        monkeypatch.setenv("AIDEV_ADAPTER_INDEX_URL", "https://packages.example/simple/")
    monkeypatch.setenv("CHANNEL_RUNNER_TICKET", "private-ticket")
    directory = tmp_path / "wheel"
    directory.mkdir()
    monkeypatch.setattr(upgrade.tempfile, "mkdtemp", lambda **kwargs: str(directory))
    run = Mock(side_effect=[None, subprocess.CalledProcessError(1, "probe")])
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        upgrade._install("0.2.49")
    install, probe = run.call_args_list
    args = install.args[0]
    expected = "https://packages.example/simple/" if explicit else "https://image.example/simple/"
    assert args[args.index("--index-url") + 1] == expected
    assert install.args[0][-1] == "aidev-agent-adapter==0.2.49"
    assert {"--only-binary=:all:", "--no-deps"} <= set(install.args[0])
    assert install.kwargs["env"]["PIP_CONFIG_FILE"] == os.devnull
    for call in (install, probe):
        assert "CHANNEL_RUNNER_TICKET" not in call.kwargs["env"]
        assert "PIP_EXTRA_INDEX_URL" not in call.kwargs["env"]
    assert not directory.exists()


@pytest.mark.parametrize(
    ("current", "target", "expected"),
    [
        ("0.2.90", "", False),
        ("0.2.90", None, False),
        ("0.2.90", "0.2.90", False),
        ("0.2.90", "0.2.89", False),
        ("0.2.10", "0.2.9", False),
        ("1.0.0", "0.9.99", False),
        ("1.0.1rc1", "1.0.0", False),
        ("1.0.1a1", "1.0.0", False),
        ("1.0.1b1", "1.0.1a9", False),
        ("1.0.1rc1", "1.0.1b9", False),
        ("1.0.1rc1", "1.0.1rc1", False),
        ("1.0.1", "1.0.1rc1", False),
        ("1.0.1a1", "1.0.1b1", True),
        ("1.0.1b1", "1.0.1rc1", True),
        ("1.0.1rc1", "1.0.1rc2", True),
        ("1.0.1rc2", "1.0.1rc10", True),
        ("1.0.1rc1", "1.0.1", True),
        ("0.2.9", "0.2.10", True),
        ("0.2.90", "0.2.91", True),
        ("0.2.90", "0.3.0", True),
        ("0.2.90", "latest", True),
        ("0.2.90", "1.0.1rc01", True),
    ],
)
def test_should_upgrade_only_when_target_is_strictly_higher(current, target, expected):
    assert upgrade.should_upgrade(target, current=current) is expected


async def test_control_frame_requires_matching_epoch(adapter, tmp_path, monkeypatch):
    socket = AsyncMock()
    socket.recv.side_effect = [
        json.dumps({"type": "adapter.upgrade", "epoch": epoch, "version": "9.9.9"}) for epoch in [1, 2]
    ]
    prepare = AsyncMock(return_value=tmp_path)
    monkeypatch.setattr(upgrade, "prepare_upgrade", prepare)
    with pytest.raises(upgrade.RestartAdapter) as restart:
        await runner._serve_multiplexed_runner(adapter, socket, 2, relay=False)
    prepare.assert_awaited_once_with("9.9.9")
    assert restart.value.directory == tmp_path
    assert restart.value.settings is adapter.settings


@pytest.mark.parametrize("target", ["0.2.49", upgrade.CURRENT_VERSION])
async def test_control_frame_skips_downgrade_or_same_version(adapter, target, monkeypatch):
    socket = AsyncMock()
    incoming = asyncio.Queue()
    socket.recv.side_effect = incoming.get
    await incoming.put(json.dumps({"type": "adapter.upgrade", "epoch": 2, "version": target}))
    prepare = AsyncMock()
    monkeypatch.setattr(upgrade, "prepare_upgrade", prepare)
    task = asyncio.create_task(runner._serve_multiplexed_runner(adapter, socket, 2, relay=False))
    try:
        await asyncio.sleep(0.05)
        assert not task.done()
        prepare.assert_not_awaited()
        socket.send.assert_not_called()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_failed_install_leaves_current_runner_connected(adapter, monkeypatch):
    socket = AsyncMock()
    incoming = asyncio.Queue()
    socket.recv.side_effect = incoming.get
    await incoming.put(json.dumps({"type": "adapter.upgrade", "epoch": 2, "version": "9.9.9"}))
    monkeypatch.setattr(upgrade, "prepare_upgrade", AsyncMock(side_effect=RuntimeError("private")))
    sent = asyncio.Event()
    socket.send.side_effect = lambda _: sent.set()
    task = asyncio.create_task(runner._serve_multiplexed_runner(adapter, socket, 2, relay=False))
    try:
        await asyncio.wait_for(sent.wait(), 1)
        assert json.loads(socket.send.call_args.args[0]) == {"type": "adapter.upgrade_failed", "epoch": 2}
        assert not task.done()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_warm_restart_preserves_profile_and_latest_credentials(monkeypatch, tmp_path, settings):
    profile = {"engine": "pi", "generation": 1, "source_revision": "a" * 64}
    monkeypatch.setenv("AIDEV_ADAPTER_CONFIG", json.dumps(profile))
    monkeypatch.setenv("CHANNEL_RUNNER_TICKET", "ticket")
    monkeypatch.setenv("AIDEV_ACCESS_TOKEN", "old")
    settings.source_revision = "b" * 64
    settings.generation = 2
    restart = Mock()
    monkeypatch.setattr(upgrade, "restart", restart)
    monkeypatch.setattr(registry, "_launch_from_env", AsyncMock(side_effect=upgrade.RestartAdapter(tmp_path, settings)))
    await registry.run_from_env()
    directory, env = restart.call_args.args
    assert directory == tmp_path
    assert env["CHANNEL_RUNNER_TICKET"] == "ticket"
    assert env["AIDEV_ACCESS_TOKEN"] == settings.access_token.get_secret_value()
    assert json.loads(env["AIDEV_ADAPTER_CONFIG"]) == dict(
        profile, version=settings.version, generation=2, source_revision="b" * 64
    )


@pytest.mark.parametrize("target", ["", "0.2.49", upgrade.CURRENT_VERSION, "0.2.999"])
async def test_bootstrap_upgrades_only_when_target_is_higher(target, monkeypatch, tmp_path):
    monkeypatch.setenv("AIDEV_TARGET_ADAPTER_VERSION", target)
    prepare = AsyncMock(return_value=tmp_path)
    launch = AsyncMock()
    restart = Mock()
    monkeypatch.setattr(upgrade, "prepare_upgrade", prepare)
    monkeypatch.setattr(registry, "_launch_from_env", launch)
    monkeypatch.setattr(upgrade, "restart", restart)
    await registry.run_from_env()
    if target == "0.2.999":
        prepare.assert_awaited_once_with(target)
        restart.assert_called_once()
        launch.assert_not_awaited()
    else:
        launch.assert_awaited_once()
        prepare.assert_not_awaited()


@pytest.mark.parametrize("engine", ["hermes", "opencode", "openclaw", "pi"])
async def test_joint_upgrade_restarts_directly_into_requested_generation(engine, settings, tmp_path, monkeypatch):
    settings.engine = engine
    settings.version = "draft"
    settings.source_revision = "a" * 64
    settings.generation = 1
    launcher = registry.get_runtime_launcher(engine)
    change = {"revision": "b" * 64, "generation": 2, "access_token": "fresh", "proof": "grant", "mcp": {}}
    prepare = AsyncMock(side_effect=upgrade.RestartAdapter(tmp_path, settings, change))
    with pytest.raises(upgrade.RestartAdapter) as caught:
        await launcher.supervise_with_checkpoints(settings, None, "binary", None, generation_fn=prepare)
    prepare.assert_awaited_once()
    monkeypatch.setenv("AIDEV_ADAPTER_CONFIG", json.dumps({"engine": engine}))
    monkeypatch.setattr(registry, "_launch_from_env", AsyncMock(side_effect=caught.value))
    restart = Mock()
    monkeypatch.setattr(upgrade, "restart", restart)
    await registry._run_from_env()
    env = restart.call_args.args[1]
    assert json.loads(env["AIDEV_ADAPTER_CONFIG"])["generation"] == 2
    assert env["AIDEV_ACCESS_TOKEN"] == "fresh"
    monkeypatch.setenv("AIDEV_RELOAD_PROOF", env["AIDEV_RELOAD_PROOF"])
    generation = AsyncMock(return_value=(None, None))
    await launcher.supervise_with_checkpoints(caught.value.settings, None, "binary", None, generation_fn=generation)
    generation.assert_awaited_once()
    assert generation.call_args.args[4] == {"reload_proof": "grant"}
    assert "AIDEV_RELOAD_PROOF" not in os.environ


async def test_joint_command_validates_before_install_and_preserves_trace(adapter, monkeypatch, tmp_path):
    adapter.settings.source_revision = "a" * 64
    adapter.settings.generation = 1
    adapter.settings.version = "draft"
    parent = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
    change = {"revision": "b" * 64, "generation": 2, "access_token": "fresh", "proof": "grant", "traceparent": parent}
    frame = {"type": "adapter.upgrade", "epoch": 2, "version": "9.9.9", "reload": change}
    socket = AsyncMock()
    socket.recv.side_effect = [json.dumps({**frame, "reload": {**change, "generation": 1}}), json.dumps(frame)]
    prepare = AsyncMock(return_value=tmp_path)
    monkeypatch.setattr(upgrade, "prepare_upgrade", prepare)
    with pytest.raises(upgrade.RestartAdapter) as caught:
        await runner._serve_multiplexed_runner(adapter, socket, 2, relay=False)
    prepare.assert_awaited_once_with("9.9.9")
    assert caught.value.carrier == {"traceparent": parent}
    assert caught.value.reload["proof"] == "grant"
    assert "fresh" not in str(caught.value)


@pytest.mark.parametrize(
    "entry,requirement,success",
    [("main", "pydantic>=2", True), ("other", "pydantic>=2", False), ("main", "pydantic>=9000", False)],
)
def test_probe_checks_entry_and_dependency_without_executing_cli(tmp_path, entry, requirement, success):
    package = tmp_path / "aidev_agent_adapter"
    for name in ("__init__.py", "services/upgrade.py", "runtimes/registry.py", "services/runner.py"):
        source = package / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("")
    (package / "cli.py").write_text("raise RuntimeError()\ndef main(): pass")
    metadata = tmp_path / "aidev_agent_adapter-1.0.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(f"Name: aidev-agent-adapter\nVersion: 1.0.0\nRequires-Dist: {requirement}\n")
    (metadata / "entry_points.txt").write_text(
        f"[console_scripts]\naidev-agent-adapter=aidev_agent_adapter.cli:{entry}\n"
    )
    result = subprocess.run(
        [sys.executable, "-P", "-s", "-c", upgrade._PROBE, "1.0.0", str(tmp_path)],
        env={"PYTHONPATH": str(tmp_path)},
        capture_output=True,
        timeout=10,
    )
    assert (result.returncode == 0) is success


async def test_joint_install_failure_reports_generation_without_private_config(adapter, monkeypatch):
    adapter.settings.version = "draft"
    adapter.settings.source_revision = "a" * 64
    adapter.settings.generation = 1
    change = {"revision": "b" * 64, "generation": 2, "access_token": "private", "proof": "grant"}
    frame = {"type": "adapter.upgrade", "epoch": 3, "version": "9.9.9", "reload": change}
    incoming = asyncio.Queue()
    incoming.put_nowait(json.dumps(frame))
    outgoing = asyncio.Queue()
    socket = AsyncMock()
    socket.recv.side_effect = incoming.get
    socket.send.side_effect = outgoing.put
    monkeypatch.setattr(upgrade, "prepare_upgrade", AsyncMock(side_effect=RuntimeError("private")))
    task = asyncio.create_task(runner._serve_multiplexed_runner(adapter, socket, 3, relay=False))
    try:
        packet = json.loads(await asyncio.wait_for(outgoing.get(), 2))
        assert packet == {"type": "adapter.upgrade_failed", "epoch": 3, "generation": 2}
        assert not task.done() and adapter.settings.generation == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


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


@pytest.mark.parametrize("fail", [None, "install", "verify"])
def test_install_stage_durations_and_failures(tmp_path, monkeypatch, fail):
    monkeypatch.setenv("AIDEV_ADAPTER_INDEX_URL", "https://example.com/simple")
    monkeypatch.setattr(upgrade.tempfile, "mkdtemp", lambda **kw: str(tmp_path / "wheel"))
    error = subprocess.CalledProcessError(1, "private")
    monkeypatch.setattr(
        subprocess, "run", Mock(side_effect=[error if fail == "install" else None, error if fail == "verify" else None])
    )
    timings = {}
    token = upgrade.TIMINGS.set(timings)
    try:
        if fail:
            with pytest.raises(subprocess.CalledProcessError):
                upgrade._install("9.9.9")
        else:
            upgrade._install("9.9.9")
    finally:
        upgrade.TIMINGS.reset(token)
    assert timings.get("failed_stage") == fail
    assert timings["install_ms"] >= 0
    if fail != "install":
        assert timings["verify_ms"] >= 0
    assert "private" not in str(timings)


@pytest.mark.parametrize("disconnect", [True, False])
async def test_prepared_uses_writer_and_restart_survives_disconnect(adapter, tmp_path, monkeypatch, disconnect):
    socket = AsyncMock()
    parent = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
    socket.recv.return_value = json.dumps(
        {"type": "adapter.upgrade", "epoch": 1, "version": "9.9.9", "report_upgrade": True, "traceparent": parent}
    )
    monkeypatch.setattr(upgrade, "prepare_upgrade", AsyncMock(return_value=tmp_path))
    tasks = []

    async def send(raw):
        tasks.append(asyncio.current_task())
        assert json.loads(raw) == {"type": "adapter.prepared", "epoch": 1}
        if disconnect:
            raise OSError("disconnected")

    socket.send.side_effect = send
    with pytest.raises(upgrade.RestartAdapter) as result:
        await runner._serve_multiplexed_runner(adapter, socket, 1, relay=False)
    assert len(tasks) == 1 and tasks[0] is not asyncio.current_task()
    assert result.value.directory == tmp_path and result.value.carrier == {"traceparent": parent}
    assert json.loads(socket.send.call_args.args[0]) == {"type": "adapter.prepared", "epoch": 1}


def test_exec_timing_is_consumed_once_outside_reload_receipt(tmp_path, monkeypatch):
    execute = Mock()
    monkeypatch.setattr(upgrade.os, "execve", execute)
    monkeypatch.setattr(upgrade.time, "monotonic_ns", Mock(side_effect=[5000000, 11000000]))
    upgrade.restart(tmp_path, {"AIDEV_UPGRADE_PREPARED_NS": "1000000"})
    env = execute.call_args.args[2]
    assert env["AIDEV_UPGRADE_EXEC_NS"] == "5000000"
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert runner._restart_timings() == {"exit_ms": 4, "restart_ms": 6}
    assert runner._restart_timings() == {}


async def test_upgrade_only_startup_has_no_config_grant(settings, monkeypatch):
    monkeypatch.setenv("AIDEV_UPGRADE_PREPARED_NS", "1000000")
    monkeypatch.setenv("AIDEV_UPGRADE_EXEC_NS", "2000000")
    monkeypatch.delenv("AIDEV_RELOAD_PROOF", raising=False)
    generation = AsyncMock(return_value=(None, None))
    launcher = registry.get_runtime_launcher(settings.engine)
    await launcher.supervise_with_checkpoints(settings, None, "binary", None, generation_fn=generation)
    assert generation.call_args.args[4] == {}


async def test_upgrade_only_carries_dispatch_trace_across_exec(settings, tmp_path, monkeypatch):
    parent = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
    change = upgrade.RestartAdapter(tmp_path, settings, carrier={"traceparent": parent})
    monkeypatch.setenv("AIDEV_ADAPTER_CONFIG", json.dumps({"engine": settings.engine}))
    monkeypatch.setenv("AIDEV_STARTUP_TRACEPARENT", "obsolete")
    monkeypatch.setenv("AIDEV_STARTUP_TRACESTATE", "obsolete=1")
    monkeypatch.setattr(registry, "_launch_from_env", AsyncMock(side_effect=change))
    execute = Mock()
    monkeypatch.setattr(upgrade.os, "execve", execute)
    await registry._run_from_env()
    env = execute.call_args.args[2]
    assert env["AIDEV_STARTUP_TRACEPARENT"] == parent
    assert "AIDEV_STARTUP_TRACESTATE" not in env and "AIDEV_RELOAD_PROOF" not in env
    monkeypatch.setenv("AIDEV_STARTUP_TRACEPARENT", env["AIDEV_STARTUP_TRACEPARENT"])
    monkeypatch.delenv("AIDEV_STARTUP_TRACESTATE")
    generation = AsyncMock(return_value=(None, None))
    launcher = registry.get_runtime_launcher(settings.engine)
    await launcher.supervise_with_checkpoints(settings, None, "binary", None, generation_fn=generation)
    assert generation.call_args.args[4:6] == ({}, {"traceparent": parent})


def test_supervised_runner_never_uses_legacy_pip_upgrade(monkeypatch):
    monkeypatch.setenv("AIDEV_ADAPTER_SUPERVISED", "1")
    assert not upgrade.should_upgrade("0.2.93rc95", current="0.2.93rc94")
    monkeypatch.delenv("AIDEV_ADAPTER_SUPERVISED")
    assert upgrade.should_upgrade("0.2.93rc95", current="0.2.93rc94")
