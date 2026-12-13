import httpx
import pytest
from aidev_agent_adapter.api.bk_aidev import PlatformClient
from aidev_agent_adapter.exceptions import PlatformError
from aidev_agent_adapter.protocols.models import ReloadConfiguration, published_revision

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
