from unittest.mock import AsyncMock

import httpx
import pytest
from aidev_agent_adapter.api.bk_aidev import PlatformClient
from aidev_agent_adapter.exceptions import PlatformAPIError, PlatformError
from aidev_agent_adapter.protocols.models import ReloadConfiguration, published_revision
from aidev_agent_adapter.services import platform as platform_service

from tests.services.test_agent_info_config import _agent_info, _build_settings, _fetch_bundle


@pytest.mark.parametrize("observed", [None, 101, 99, "100", True])
async def test_runner_rejects_unconfirmed_draft_generation(tmp_path, observed):
    data = _agent_info(config_generation=observed)
    if observed is None:
        del data["config_generation"]
    with pytest.raises(PlatformError, match="draft generation does not match"):
        await _fetch_bundle(tmp_path, data)


@pytest.mark.parametrize(("track", "expected"), [("1.0.0", 100), ("draft", 0)])
async def test_non_managed_draft_or_published_agent_info_can_omit_generation(tmp_path, track, expected):
    data = _agent_info()
    del data["config_generation"]
    settings = _build_settings(tmp_path, version=track).model_copy(update={"generation": expected})

    def handler(request):
        assert request.url.params["version"] == track
        return httpx.Response(200, json={"result": True, "data": data})

    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        assert (await client.fetch()).prompt == "P"
    finally:
        await client.close()


async def test_agent_info_keeps_later_instructions_after_blank_inline_first_message(tmp_path):
    prompt = {
        **_agent_info()["prompt"],
        "content": "",
        "collection_content": [{"role": "system", "content": " "}, {"role": "developer", "content": "RULES"}],
    }
    assert (await _fetch_bundle(tmp_path, _agent_info(prompt=prompt))).prompt.strip() == "RULES"


@pytest.mark.parametrize("observed", [43, 42, None, "43"])
async def test_published_reload_uses_exact_snapshot(tmp_path, observed):
    revision = published_revision("1.0.2", 43)
    change = ReloadConfiguration(
        revision=revision, generation=43, proof="test", agent_version="1.0.2", access_token="next"
    )
    with pytest.raises(ValueError):
        change.for_runner("draft")
    for invalid in (None, "draft", "1.0.1"):
        with pytest.raises(ValueError):
            change.model_copy(update={"agent_version": invalid}).for_runner("1.0.1")
    version = change.for_runner("1.0.1")["agent_version"]
    settings = _build_settings(tmp_path, version=version).model_copy(
        update={"generation": 43, "source_revision": revision}
    )

    def handler(request):
        assert request.url.params["version"] == "1.0.2"
        return httpx.Response(200, json={"result": True, "data": _agent_info(config_generation=observed)})

    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        if observed == 43:
            assert (await client.fetch()).version == "1.0.2"
        else:
            with pytest.raises(PlatformError, match="published version"):
                await client.fetch()
    finally:
        await client.close()


async def test_draft_agent_info_retries_409_with_1_2_4_backoff_and_succeeds(tmp_path, monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(platform_service.asyncio, "sleep", AsyncMock(side_effect=sleeps.append))
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls <= 3:
            return httpx.Response(409, json={"result": False, "code": "ABORTED", "message": "智能体草稿已更新，请重试"})
        return httpx.Response(200, json={"result": True, "data": _agent_info(config_generation=100, runtime_mcp=True)})

    settings = _build_settings(tmp_path, version="draft").model_copy(update={"generation": 100})
    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        bundle = await client.fetch()
    finally:
        await client.close()
    assert bundle.runtime_generation == 100
    assert calls == 4
    assert sleeps == [1.0, 2.0, 4.0]


async def test_draft_agent_info_exhausts_409_retries_and_raises(tmp_path, monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(platform_service.asyncio, "sleep", AsyncMock(side_effect=sleeps.append))
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(409, json={"result": False, "code": "ABORTED", "message": "智能体草稿已更新，请重试"})

    settings = _build_settings(tmp_path, version="draft").model_copy(update={"generation": 100})
    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(PlatformAPIError) as exc_info:
            await client.fetch()
    finally:
        await client.close()
    assert exc_info.value.status_code == 409
    assert calls == 4
    assert sleeps == [1.0, 2.0, 4.0]


async def test_draft_agent_info_409_then_advanced_generation_rejects_without_bypass(tmp_path, monkeypatch, caplog):
    sleeps: list[float] = []
    monkeypatch.setattr(platform_service.asyncio, "sleep", AsyncMock(side_effect=sleeps.append))
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(409, json={"result": False, "code": "ABORTED"})
        return httpx.Response(200, json={"result": True, "data": _agent_info(config_generation=101)})

    settings = _build_settings(tmp_path, version="draft").model_copy(update={"generation": 100})
    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        with caplog.at_level("WARNING"), pytest.raises(PlatformError, match="draft generation does not match"):
            await client.fetch()
    finally:
        await client.close()
    assert calls == 2
    assert sleeps == [1.0]
    assert "requested_generation=100 current_generation=101" in caplog.text


@pytest.mark.parametrize(
    ("version", "status_code", "api_code", "use_fallback"),
    [
        ("draft", 403, "ABORTED", False),
        ("draft", 500, "ABORTED", False),
        ("draft", 409, "FAILED_PRECONDITION", False),
        ("1.0.2", 409, "ABORTED", False),
        ("draft", 409, "ABORTED", True),
    ],
)
async def test_non_409_or_published_or_draft_fallback_does_not_retry(
    tmp_path, monkeypatch, version, status_code, api_code, use_fallback
):
    sleeps: list[float] = []
    monkeypatch.setattr(platform_service.asyncio, "sleep", AsyncMock(side_effect=sleeps.append))
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(status_code, json={"result": False, "code": api_code})

    settings = _build_settings(tmp_path, version=version).model_copy(update={"generation": 100})
    client = PlatformClient(settings, transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(PlatformAPIError) as exc_info:
            if use_fallback:
                await client.draft_fallback("model-a")
            else:
                await client.fetch()
    finally:
        await client.close()
    assert exc_info.value.status_code == status_code
    assert calls == 1
    assert sleeps == []
