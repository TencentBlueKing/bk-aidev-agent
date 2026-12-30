import shutil
import sqlite3
import subprocess
import sys
from contextlib import asynccontextmanager, closing
from pathlib import Path

import pytest
import yaml
from aidev_agent_adapter.protocols import models
from aidev_agent_adapter.runtimes.hermes import acp, install_home
from aidev_agent_adapter.runtimes.hermes.home import prepare_runtime_home
from aidev_agent_adapter.runtimes.hermes.install_home import prepare_downgrade
from aidev_agent_adapter.runtimes.hermes.model_proxy import model_proxy_port
from aidev_agent_adapter.services.config_sync import Snapshot


@pytest.fixture
def serving(tmp_path, settings, monkeypatch):
    volume = tmp_path / "volume"
    monkeypatch.setattr(models, "USER_VOLUME", volume)
    settings.mounted_storage = True
    settings.engine = "hermes"
    settings.config_source = "agent_info"
    settings.root.mkdir()
    snapshot = tmp_path / "snapshot"
    for name in ("plugins/aidev-observe", "skills/report"):
        (snapshot / name).mkdir(parents=True)
    (snapshot / "skills/report/data").write_text("managed")
    (snapshot / "plugins/aidev-observe/plugin.yaml").write_text("name: aidev-observe\n")
    (snapshot / "plugins/aidev-observe/__init__.py").write_text('PLUGIN_NAME = "aidev-observe"\n')
    (snapshot / "config.yaml").write_text(
        "providers: {bkaidev: {api: 'http://127.0.0.1:48371/v1'}}\nmcp_servers: {test: {headers: {old: value}}}"
    )
    (snapshot / "SOUL.md").write_text("first")

    def prepare():
        return prepare_runtime_home(
            settings.state_root, snapshot, {"test": "http://localhost/mcp"}, staging_root=settings.root
        )

    return snapshot, volume / "hermes-runtime", prepare


def test_restore_volume_and_proxy_after_local_loss(serving, settings):
    snapshot, home, prepare = serving
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("legacy")
    (home / ".aidev-managed-skills.json").write_text("[]")
    for name in ("skills/mine", "plugins/mine", "memories", "workspace"):
        (home / name).mkdir(parents=True)
        (home / name / "own").write_text("user")
    with closing(sqlite3.connect(home / "state.db")) as db:
        db.execute("CREATE TABLE history (message TEXT)")
        db.execute("INSERT INTO history VALUES ('turn')")
        db.commit()
    inode = (home / "state.db").stat().st_ino
    assert prepare() == home
    for name in ("config.yaml", "SOUL.md", "plugins/aidev-observe", "skills/report", "models_dev_cache.json"):
        assert (home / name).resolve(strict=True).is_relative_to(settings.root)
    assert yaml.safe_load((home / "config.yaml").read_text())["mcp_servers"]["test"] == {"url": "http://localhost/mcp"}
    assert "headers" in (snapshot / "config.yaml").read_text()
    shutil.rmtree(settings.root / "hermes-assets")
    assert model_proxy_port(settings) == 48371
    assert prepare() == home
    assert (home / "state.db").stat().st_ino == inode
    with closing(sqlite3.connect(home / "state.db")) as db:
        assert db.execute("SELECT message FROM history").fetchone() == ("turn",)
    for name in ("skills/mine", "plugins/mine", "memories", "workspace"):
        assert (home / name / "own").read_text() == "user"


def test_rollback_on_switch_failure_and_retry(serving, monkeypatch):
    snapshot, home, prepare = serving
    prepare()
    files = [home / ("state.db" + suffix) for suffix in ("", "-wal", "-shm", "-journal")]
    for file in files:
        file.write_bytes(b"keep")
    original = Path.replace

    def replace(path, target):
        if target.name == "current":
            raise OSError("interrupted")
        return original(path, target)

    (snapshot / "SOUL.md").write_text("second")
    (snapshot / "skills/report").rename(snapshot / "skills/other")
    with monkeypatch.context() as context:
        context.setattr(Path, "replace", replace)
        with pytest.raises(OSError, match="interrupted"):
            prepare()
    assert (home / "SOUL.md").read_text() == "first"
    assert (home / "skills/report/data").read_text() == "managed"
    assert not (home / "skills/other").is_symlink()
    prepare()
    assert (home / "SOUL.md").read_text() == "second"
    assert not (home / "skills/report").is_symlink()
    assert (home / "skills/other/data").read_text() == "managed"
    (snapshot / "SOUL.md").write_text("first")
    prepare()
    assert (home / "SOUL.md").read_text() == "first"
    assert all(file.read_bytes() == b"keep" for file in files)


@pytest.mark.parametrize(
    "name", ["skills", "plugins", "config.yaml", "models_dev_cache.json", ".aidev-managed-skills.json"]
)
def test_reject_foreign_links(serving, tmp_path, name):
    _, home, prepare = serving
    home.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (home / name).symlink_to(outside)
    with pytest.raises(ValueError):
        prepare()
    assert not list(outside.iterdir())


@pytest.mark.parametrize("name", ["skills/report", "plugins/aidev-observe"])
def test_preserve_custom_collision(serving, name):
    _, home, prepare = serving
    (home / name).mkdir(parents=True)
    (home / ".aidev-managed-skills.json").write_text("[]")
    own = home / name / "mine"
    own.write_text("keep")
    with pytest.raises(ValueError):
        prepare()
    assert own.read_text() == "keep"


def test_downgrade_preflight_then_legacy_install(serving, settings):
    snapshot, home, prepare = serving
    prepare()
    local = settings.root / "hermes-assets"
    (home / "plugins/user").mkdir()
    with pytest.raises(ValueError, match="user plugins"):
        prepare_downgrade(home, local)
    (home / "plugins/user").rmdir()
    prepare_downgrade(home, local)
    assert not (home / "config.yaml").is_symlink()
    assert model_proxy_port(settings) == 48371
    prepare_runtime_home(settings.state_root, snapshot)
    assert (home / "skills/report/data").read_text() == "managed"
    assert not (home / "models_dev_cache.json").is_symlink()


async def test_gateway_and_acp_share_volume_but_read_local_assets(serving, settings, monkeypatch):
    source, home, _ = serving
    settings.hermes_gateway_command = ["hermes", "gateway"]
    seen = []

    @asynccontextmanager
    async def gateway(command, **kwargs):
        assert kwargs["home"] == home
        seen.append(kwargs["environment"].copy())
        yield None

    @asynccontextmanager
    async def start(env):
        seen.append(env.copy())
        yield None, None

    monkeypatch.setattr(acp, "managed_gateway", gateway)
    async with acp.HermesACP().connect(settings, Snapshot(source, "rev", "hermes"), source, {}, start):
        assert len(seen) == 2
        for env in seen:
            assert Path(env["HERMES_HOME"]) == home
            assert (home / "config.yaml").resolve(strict=True).is_relative_to(settings.root)
            assert Path(env["TMPDIR"]) == settings.root / "hermes-tmp"
            assert Path(env["XDG_CACHE_HOME"]) == settings.root / "hermes-cache"


def test_legacy_seed_and_custom_cache(serving, settings):
    snapshot, home, prepare = serving
    prepare_runtime_home(settings.state_root, snapshot)
    cache = home / "models_dev_cache.json"
    seed = cache.read_bytes()
    prepare()
    assert cache.is_symlink() and cache.read_bytes() == seed
    cache.unlink()
    cache.write_bytes(b"user")
    prepare()
    assert not cache.is_symlink() and cache.read_bytes() == b"user"


def test_repair_interrupted_membership_change(serving, settings):
    _, home, prepare = serving
    prepare()
    # Simulate process death after unlinking the ledger and before switching current.
    (home / ".aidev-managed-skills.json").unlink()
    current = settings.root / "hermes-assets/current"
    lost = home / "skills/uncommitted"
    lost.symlink_to(current / "skills/uncommitted")
    user = home / "skills/user"
    user.symlink_to("missing-user-file")
    prepare()
    assert not lost.is_symlink()
    assert user.readlink() == Path("missing-user-file")
    assert (home / "skills/report/data").read_text() == "managed"
    assert (home / ".aidev-managed-skills.json").read_text() == '["report"]'


def test_pre_manifest_migration_is_reversible(serving, monkeypatch):
    _, home, prepare = serving
    skills = home / "skills"
    legacy = home / ".aidev-pre-manifest-skills"
    for name in ("report", "removed"):
        (skills / name).mkdir(parents=True)
        (skills / name / "data").write_text("original")
    legacy.mkdir()
    with pytest.raises(ValueError, match="ambiguous"):
        prepare()
    legacy.rmdir()
    original = Path.replace

    def interrupt(path, dest):
        if dest.name == "current":
            raise OSError("switch")
        return original(path, dest)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupt)
        with pytest.raises(OSError, match="switch"):
            prepare()
    assert not legacy.exists()
    assert (skills / "report/data").read_text() == "original"
    prepare()
    assert (skills / "report/data").read_text() == "managed"
    assert not (skills / "removed").exists()
    for name in ("report", "removed"):
        assert (legacy / name / "data").read_text() == "original"


def test_upgrade_both_plugins_and_switch_without_volume_writes(serving, settings):
    snapshot, home, prepare = serving
    runtime = snapshot / "plugins/aidev-runtime"
    runtime.mkdir()
    (runtime / "plugin.yaml").write_text("name: aidev-runtime")
    (runtime / "__init__.py").write_text('PLUGIN_NAME = "aidev-runtime"')
    prepare_runtime_home(settings.state_root, snapshot)
    local = settings.root / "hermes-assets"
    paths = ["plugins/aidev-runtime", "plugins/aidev-observe", "skills/report", "SOUL.md", "config.yaml"]
    for name in paths:
        path = home / name
        assert path.exists() and not path.is_symlink()
        if name.startswith("plugins/"):
            (path / "__pycache__").mkdir()
    prepare_downgrade(home, local)
    prepare()
    assert all((home / name).is_symlink() for name in paths)
    old = (local / "current").resolve(strict=True)
    before = {p: p.lstat().st_mtime_ns for p in (home, *home.rglob("*"))}
    (snapshot / "SOUL.md").write_text("next")
    prepare()
    assert not old.exists() and len(list(local.glob("generation-*"))) == 1
    assert (home / "SOUL.md").read_text() == "next"
    assert before == {p: p.lstat().st_mtime_ns for p in (home, *home.rglob("*"))}
    (snapshot / "SOUL.md").unlink()
    shutil.rmtree(runtime)
    config = snapshot / "config.yaml"
    config.write_text(config.read_text().replace("48371", "48372"))
    prepare()
    assert model_proxy_port(settings) == 48372
    assert not (home / "SOUL.md").is_symlink()
    assert not (home / "plugins/aidev-runtime").is_symlink()
    assert (home / "plugins/aidev-observe/plugin.yaml").is_file()


@pytest.mark.parametrize("missing", [True, False])
def test_relative_downgrade_cli_repairs_orphan_links(serving, settings, tmp_path, missing):
    snapshot, home, prepare = serving
    prepare()
    local = settings.root / "hermes-assets"
    if missing:
        (home / ".aidev-managed-skills.json").unlink()
    orphan = home / "skills/extra"
    orphan.symlink_to(local / "current/skills/extra")
    user = home / "skills/user"
    user.symlink_to("foreign")
    cache = home / "models_dev_cache.json"
    cache.unlink()
    cache.write_bytes(b"custom")
    for _ in range(2):
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                install_home.__file__,
                "--prepare-downgrade",
                home.relative_to(tmp_path),
                local.relative_to(tmp_path),
            ],
            cwd=tmp_path,
            check=True,
        )
    assert not orphan.is_symlink()
    assert user.readlink() == Path("foreign")
    assert cache.read_bytes() == b"custom"
    (snapshot / "skills/extra").mkdir()
    prepare_runtime_home(settings.state_root, snapshot)
    prepare_downgrade(home, local)
    assert (home / "skills/extra").is_dir() and user.is_symlink()


@pytest.mark.parametrize("name", ["plugins", "skills", "config.yaml", "models_dev_cache.json", "home"])
def test_bad_downgrade_input_preserves_volume(serving, settings, name):
    _, home, prepare = serving
    prepare()
    target = home / name
    if name == "home":
        target.symlink_to(home)
        home = target
    elif name in ("plugins", "skills"):
        target.rename(home / "saved")
        target.touch()
    else:
        target.unlink()
        target.symlink_to("foreign")
    with pytest.raises(ValueError):
        prepare_downgrade(home, settings.root / "hermes-assets")
    assert (home / "config.yaml").is_symlink()
    assert (home / "models_dev_cache.json").is_symlink()


@pytest.mark.parametrize("kind", ["file", "dir", "link"])
def test_bad_current_before_volume_mutation(serving, settings, kind):
    _, home, prepare = serving
    current = settings.root / "hermes-assets/current"
    current.parent.mkdir()
    if kind == "file":
        current.touch()
    elif kind == "dir":
        current.mkdir()
    else:
        current.symlink_to("../generation-x")
    with pytest.raises(ValueError, match="generation"):
        prepare()
    assert list(current.parent.iterdir()) == [current]
    assert not list(home.iterdir())


@pytest.mark.parametrize("port", [1023, 65536, -1, 1234.5])
def test_bad_port_rejected_before_publish_and_proxy(serving, settings, port):
    source, home, _ = serving
    local = settings.root / "hermes-assets"
    local.mkdir()
    with pytest.raises(ValueError, match="port"):
        install_home.publish_local(home, source, local, port)
    assert not home.exists() and not list(local.iterdir())
    home.mkdir(parents=True)
    (home / "config.yaml").symlink_to(local / f"current/config-{port}.yaml")
    with pytest.raises(ValueError, match="config"):
        model_proxy_port(settings)


@pytest.mark.parametrize("name", ["SOUL.md", "config.yaml", "models_dev_cache.json"])
def test_directory_in_file_slot(serving, settings, name):
    _, home, prepare = serving
    (home / name).mkdir(parents=True)
    with pytest.raises(ValueError):
        prepare()
    assert (home / name).is_dir()
    assert not list((settings.root / "hermes-assets").iterdir())


@pytest.mark.parametrize("name", ["plugin.yaml", "__init__.py"])
def test_bad_plugin_encoding_preserved(serving, settings, name):
    source, home, prepare = serving
    prepare_runtime_home(settings.state_root, source)
    bad = home / "plugins/aidev-observe" / name
    bad.write_bytes(bytes([255]))
    with pytest.raises(ValueError, match="plugin contents"):
        prepare()
    assert bad.read_bytes() == bytes([255])


def test_empty_cache_reseed(serving):
    _, home, prepare = serving
    home.mkdir(parents=True)
    cache = home / "models_dev_cache.json"
    cache.touch()
    prepare()
    assert cache.is_symlink() and cache.read_bytes()


def test_downgrade_missing_manifest_preserves_user_siblings(serving, settings, monkeypatch):
    _, home, prepare = serving
    prepare()
    ledger = home / ".aidev-managed-skills.json"
    ledger.unlink()
    sibling = home / "skills/custom"
    sibling.mkdir()
    monkeypatch.chdir(settings.root)
    prepare_downgrade(home, Path("hermes-assets/../hermes-assets"))
    assert ledger.read_text() == "[]"
    assert not (home / "skills/report").is_symlink()
    assert sibling.is_dir()


@pytest.mark.parametrize("name", ["models_dev_cache.json", "config.yaml"])
def test_downgrade_rejects_directories(serving, settings, name):
    _, home, _ = serving
    (home / name).mkdir(parents=True)
    with pytest.raises(ValueError, match="invalid Hermes resource"):
        prepare_downgrade(home, settings.root / "hermes-assets")
    assert (home / name).is_dir()
