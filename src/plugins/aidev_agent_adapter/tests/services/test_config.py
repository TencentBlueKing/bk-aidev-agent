import io
import json
import zipfile

import httpx
import pytest
import yaml
from aidev_agent_adapter.api.bk_aidev import PlatformClient
from aidev_agent_adapter.exceptions import PlatformError
from aidev_agent_adapter.protocols.models import Settings
from aidev_agent_adapter.services.config_sync import (
    MAX_SKILL_UNPACK_BYTES,
    ConfigSynchronizer,
    render_mcp,
    unpack_skill,
)
from pydantic import ValidationError


@pytest.mark.parametrize("engine", ["openclaw", "hermes"])
async def test_platform_to_native_profile(settings, platform, engine):
    settings.engine = engine
    sync = ConfigSynchronizer(settings, platform)
    snapshot = await sync.sync()
    prompt_dir = snapshot.workspace if engine == "openclaw" else snapshot.path
    assert (prompt_dir / "SOUL.md").read_text() == "Be helpful"
    assert (prompt_dir / "skills/sample/SKILL.md").is_file()
    config = (
        json.loads((snapshot.path / "openclaw.json").read_text())
        if engine == "openclaw"
        else yaml.safe_load((snapshot.path / "config.yaml").read_text())
    )
    servers = config["mcp"]["servers"] if engine == "openclaw" else config["mcp_servers"]
    if engine == "openclaw":
        assert config["agents"]["defaults"]["skipBootstrap"] is True
        assert not (snapshot.path / "plugins/aidev-observe").exists()
    else:
        assert config["plugins"]["enabled"] == ["aidev-observe"]
        plugin = snapshot.path / "plugins/aidev-observe"
        assert (plugin / "__init__.py").is_file()
        assert yaml.safe_load((plugin / "plugin.yaml").read_text())["provides_hooks"] == [
            "pre_api_request",
            "post_api_request",
            "api_request_error",
        ]
    assert servers["docs"]["toolFilter" if engine == "openclaw" else "tools"]["include"] == ["search"]
    assert (settings.root / "current").resolve() == snapshot.path
    assert (await sync.sync()).revision == snapshot.revision
    await platform.close()


@pytest.mark.parametrize("change", ["skill_code", "permission", "identity", "prompt", "binding"])
async def test_failed_update_preserves_previous(settings, platform, api_data, change):
    sync = ConfigSynchronizer(settings, platform)
    previous = await sync.sync()
    if change == "skill_code":
        api_data["agent"]["skills"][0]["skill_code"] = "missing"
    elif change == "permission":
        api_data["agent"]["allowed_access"] = False
    elif change == "identity":
        api_data["agent"]["app_code"] = "other"
    elif change == "prompt":
        api_data["agent"]["prompt"] = {"messages": [{"role": "user", "content": "hi"}]}
    else:
        settings.skill_ids = [999]
    with pytest.raises(PlatformError):
        await sync.sync()
    assert (settings.root / "current").resolve() == previous.path
    await platform.close()


@pytest.mark.parametrize("filename", ["../escape", "/escape", "pkg/../../escape", "pkg\\escape", "C:/escape"])
def test_archive_rejects_traversal(tmp_path, filename):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as package:
        package.writestr("SKILL.md", "test")
        package.writestr(filename, "bad")
    with pytest.raises(ValueError):
        unpack_skill(output.getvalue(), tmp_path / "skill", 10000)
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("engine", ["openclaw", "hermes"])
def test_tool_filter_empty_disables_and_glob_rejected(engine):
    server = {"url": "https://mcp.example", "selected_tools": []}
    assert render_mcp({"test": server}, engine)["test"]["enabled"] is False
    server["selected_tools"] = ["read_*"]
    with pytest.raises(ValueError):
        render_mcp({"test": server}, engine)


@pytest.mark.parametrize("status", [302, 401, 500])
async def test_download_http_failure_no_auth(settings, api_data, status):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(status, headers={"Location": "https://evil.example"})

    client = PlatformClient(settings, httpx.MockTransport(handler))
    with pytest.raises(PlatformError):
        await client.download(api_data["skill"])
    assert len(requests) == 1
    assert "X-Bkapi-Authorization" not in requests[0].headers
    await client.close()


async def test_mcp_token_only_to_allowlisted_destination(settings):
    client = PlatformClient(settings)
    server = {"url": "https://foreign.example/mcp", "credential_type": "blueapps"}
    with pytest.raises(PlatformError):
        client.prepare_mcp(server)
    settings.mcp_auth_origins = ["https://foreign.example"]
    headers = client.prepare_mcp(server)["headers"]
    assert json.loads(headers["X-Bkapi-Authorization"]) == {"access_token": "test-only-token"}
    assert headers["X-Bk-Tenant-Id"] == "tenant"
    assert "bk_app_secret" not in str(headers)
    await client.close()


async def test_removed_resources_do_not_survive_new_snapshot(settings, platform, api_data):
    sync = ConfigSynchronizer(settings, platform)
    old = await sync.sync()
    api_data["agent"]["skills"] = []
    api_data["agent"]["mcps"] = []
    new = await sync.sync()
    assert new.revision != old.revision
    assert not (new.workspace / "skills/sample").exists()
    assert json.loads((new.path / "openclaw.json").read_text())["mcp"]["servers"] == {}
    assert (old.workspace / "skills/sample").exists()  # active generation remains stable
    await platform.close()


async def test_modified_snapshot_not_reused(settings, platform):
    sync = ConfigSynchronizer(settings, platform)
    snapshot = await sync.sync()
    (snapshot.workspace / "SOUL.md").write_text("modified")
    with pytest.raises(ValueError, match="modified"):
        await sync.sync()
    await platform.close()


async def test_configuration_root_cannot_be_rebound(settings, platform):
    sync = ConfigSynchronizer(settings, platform)
    await sync.sync()
    changed = settings.model_copy(update={"agent_code": "another-agent"})
    with pytest.raises(ValueError, match="identity mismatch"):
        await ConfigSynchronizer(changed, platform).sync()
    await platform.close()


@pytest.mark.parametrize("issue", ["symlink", "duplicate", "size", "missing-root"])
def test_archive_rejects_unsafe_content(tmp_path, issue):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as package:
        if issue != "missing-root":
            package.writestr("SKILL.md", "skill")
        if issue == "symlink":
            entry = zipfile.ZipInfo("escape")
            entry.external_attr = 0o120777 << 16
            package.writestr(entry, "../outside")
        elif issue == "duplicate":
            package.writestr("skill.MD", "duplicate")
        else:
            package.writestr("file.txt", "content")
    with pytest.raises(ValueError):
        unpack_skill(output.getvalue(), tmp_path / "skill", 1 if issue == "size" else 10000)


def test_unpack_skill_default_limit_400mib_blocks_zip_bomb(tmp_path):
    assert MAX_SKILL_UNPACK_BYTES == 400 * 1024 * 1024
    output = io.BytesIO()
    chunk = b"\x00" * (41 * 1024 * 1024)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as package:
        package.writestr("SKILL.md", "# Skill")
        for index in range(10):
            package.writestr(f"blob_{index}.bin", chunk)
    with pytest.raises(ValueError, match="extraction limits"):
        unpack_skill(output.getvalue(), tmp_path / "skill")


@pytest.mark.parametrize(
    ("raw_value", "expected", "should_fail"),
    [
        ("OMIT", None, False),
        (None, None, False),
        (32 * 1024 * 1024, 32 * 1024 * 1024, False),
        (0, None, True),
        (-1, None, True),
    ],
)
def test_settings_max_download_bytes_compatibility(settings, raw_value, expected, should_fail):
    data = settings.model_dump()
    data["access_token"] = "test-only-token"
    if raw_value == "OMIT":
        data.pop("max_download_bytes", None)
    else:
        data["max_download_bytes"] = raw_value
    if should_fail:
        with pytest.raises(ValidationError):
            Settings.model_validate(data)
    else:
        assert Settings.model_validate(data).max_download_bytes == expected


@pytest.mark.parametrize(
    "server",
    [
        {"url": "ftp://insecure.example"},
        {"url": "https://user:password@host.example"},
        {"command": "sh", "args": ["-c", "untrusted"]},
    ],
)
def test_unsupported_mcp_rejected(server):
    with pytest.raises((ValueError, PlatformError)):
        render_mcp({"server": server}, "openclaw")


def test_http_remote_mcp_allowed_without_credentials():
    rendered = render_mcp(
        {
            "remote_mcp_1": {
                "url": "http://stag-dot-tool-proxy.example/mcp/sse/",
                "transport": "sse",
                "credential_type": "null",
            }
        },
        "openclaw",
    )
    assert rendered["remote_mcp_1"]["url"] == "http://stag-dot-tool-proxy.example/mcp/sse/"
    assert rendered["remote_mcp_1"]["transport"] == "sse"


async def test_openclaw_uses_platform_model(settings, platform, api_data):
    settings.openclaw_model_provider = "bkaidev"
    settings.native_config = {"models": {"providers": {"bkaidev": {"baseUrl": "https://model.example/v1"}}}}
    sync = ConfigSynchronizer(settings, platform)
    try:
        revisions = []
        for model, vision in [("model-A", False), ("model-A", True), ("model-B", False)]:
            api_data["agent"]["model"]["support_upload"] = {"vision": vision}
            api_data["agent"]["model"]["llm_code"] = model
            snapshot = await sync.sync()
            revisions.append(snapshot.revision)
            config = json.loads((snapshot.path / "openclaw.json").read_text())
            assert config["agents"]["defaults"]["model"] == "bkaidev/" + model
            assert config["models"]["providers"]["bkaidev"]["headers"]["X-Model-Name"] == model
            assert config["models"]["providers"]["bkaidev"]["models"] == [
                {"id": model, "name": model, "input": ["text", "image"] if vision else ["text"]}
            ]
        assert len(set(revisions)) == 3
        del api_data["agent"]["model"]["llm_code"]
        with pytest.raises(PlatformError):
            await sync.sync()
        assert (settings.root / "current").resolve() == snapshot.path
    finally:
        await platform.close()
