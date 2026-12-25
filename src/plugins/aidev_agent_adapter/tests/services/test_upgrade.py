import asyncio
import json
import os
import subprocess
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
