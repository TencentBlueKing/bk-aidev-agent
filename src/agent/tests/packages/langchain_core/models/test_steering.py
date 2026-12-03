from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableLambda

from aidev_agent.core.nodes.model import node as node_module
from aidev_agent.packages.langchain_core.models.llm_gateway import ChatModel
from aidev_agent.packages.langchain_core.models.steering import GatewayRunModelProvider


@pytest.fixture
def provider():
    model = ChatModel.model_construct(model_name="old", reasoning_effort="high", http_async_client=object())
    return GatewayRunModelProvider(model, support_vision=False)


@pytest.mark.parametrize("fallback", [False, True])
def test_switch_preserves_inflight_snapshot_and_clients(provider, fallback):
    original = provider.current_model()
    if fallback:
        provider._model = original.with_fallbacks([original.model_copy(update={"model_name": "backup"})])
    before = provider.current_model()
    result = provider.apply({"model": "new", "reasoning_effort": "low"})
    after = provider.current_model()
    selected = after.runnable if fallback else after
    assert result == {"model": "new", "reasoning_effort": "low"}
    assert original.model_name == "old" and original.reasoning_effort == "high"
    assert after is not before and selected.http_async_client is original.http_async_client
    if fallback:
        assert after.fallbacks[0].model_name == "backup"
        assert after.fallbacks[0].reasoning_effort == "low"


@pytest.mark.parametrize("configuration", [{"model": "deepseek-r1"}, {"support_vision": True}])
def test_incompatible_switch_is_atomic(provider, configuration):
    before = provider.current_model()
    with pytest.raises(ValueError, match="INCOMPATIBLE_MODEL"):
        provider.apply(configuration)
    assert provider.current_model() is before


def test_new_model_drops_previous_default_effort(provider):
    provider.apply({"model": "new"})
    assert provider.current_model().reasoning_effort is None
    provider.apply({"reasoning_effort": "minimal"})
    assert provider.current_model().model_name == "new"
    assert provider.current_model().reasoning_effort == "minimal"


def test_gateway_payload_uses_selected_model_and_effort(provider):
    provider.apply({"model": "new", "reasoning_effort": "low"})
    payload = provider.current_model()._get_request_payload([HumanMessage(content="hello")])
    assert payload["model"] == "new" and payload["reasoning_effort"] == "low"


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_model_node_reads_provider_once_per_call(monkeypatch, provider, asynchronous):
    snapshots = []

    def capture(ctx):
        snapshots.append(ctx.llm)
        ctx.response = AIMessage(content=ctx.llm.model_name)
        return ctx

    monkeypatch.setattr(node_module, "_build_model_chain", lambda **_: RunnableLambda(capture))
    snapshot = Mock(wraps=provider.current_model)
    monkeypatch.setattr(provider, "current_model", snapshot)
    node = node_module.build_model_node(llm=provider, tools=[])
    state = {"messages": [HumanMessage(content="hello")]}
    for configuration in ({}, {"model": "new"}):
        if configuration:
            provider.apply(configuration)
        if asynchronous:
            await node.ainvoke(state, {}, store=Mock())
        else:
            node.invoke(state, {}, store=Mock())
    assert [snapshot.model_name for snapshot in snapshots] == ["old", "new"]
    assert snapshot.call_count == 2
