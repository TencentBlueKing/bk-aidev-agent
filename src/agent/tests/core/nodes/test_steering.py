import threading

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.memory import MemorySaver

from aidev_agent.core.graphs.react.graph import DefaultState, ReActAgentBuilder
from aidev_agent.core.nodes.steering import SteeringController, SteeringRun
from aidev_agent.services.messages_handler.control import ControlInputError
from aidev_agent.services.messages_handler.in_memory import InMemoryControlMixin


@pytest.fixture
def setup_run():
    channel = InMemoryControlMixin()
    channel._global_lock = threading.Lock()
    channel._control_inboxes = {}
    channel.open_control("session", "run")
    return channel, SteeringRun(channel, "session", "run", lambda: False, control_id="run")


def make_graph(model, runtime, *, tools=None, pv=None, interrupt_before=()):
    builder = ReActAgentBuilder()
    builder._steering_controller = SteeringController()
    builder._steering_controller.run = runtime
    graph, config = builder._build_graph(
        state_schema=DefaultState,
        callbacks=[],
        debug=False,
        checkpointer=MemorySaver(),
        store=None,
        interrupt_before=list(interrupt_before),
        interrupt_after=[],
        name="steering-test",
        cache=None,
        knowledge_node=None,
        model_node=RunnableLambda(model),
        tool_node=tools,
        pv_node=pv,
    )
    config["configurable"].update(thread_id="session")
    return graph, config


async def test_user_message_is_emitted_by_gate_without_entering_model(setup_run):
    channel, runtime = setup_run
    channel.publish_control("session", "run", "input", "direction")

    def forbidden(_):
        pytest.fail("The model must remain interrupted")

    graph, config = make_graph(forbidden, runtime, interrupt_before=["model"])
    events = [
        event
        async for event in graph.astream_events(
            {"messages": [HumanMessage(content="start")]}, config, version="v2", durability="exit"
        )
    ]
    assert not any(event.get("name") == "run_input_status" for event in events)
    user_messages = [event for event in events if event.get("name") == "on_user_message"]
    assert len(user_messages) == 1 and user_messages[0]["data"]["message"]["content"] == "direction"
    assert user_messages[0]["data"]["input_id"] == "input"
    assert (await graph.aget_state(config)).next == ("model",)


@pytest.mark.parametrize("rejected", [False, True])
def test_gate_applies_configuration_in_order_and_reports_separately(setup_run, rejected):
    from unittest.mock import Mock

    channel, runtime = setup_run
    provider = Mock()
    provider.apply.side_effect = ValueError("INCOMPATIBLE_MODEL") if rejected else [{"model": "new"}]
    controller = SteeringController(provider)
    controller.run = runtime
    channel.publish_current_control("session", "id", "direction", configuration={"model": "new"})
    update, events = controller.update({"messages": [HumanMessage(content="start")]})
    provider.apply.assert_called_once_with({"model": "new"})
    assert update["messages"][-1].content == "direction"
    model_status = next(value for name, value in events if name == "run_model_status")
    assert model_status["status"] == ("rejected" if rejected else "applied")
    assert any(name == "on_user_message" for name, _ in events)


@pytest.mark.parametrize("with_tools", [False, True])
async def test_steer_during_sampling_replans_before_tool_dispatch(setup_run, with_tools):
    channel, runtime = setup_run
    seen = []

    def model(state):
        seen.append(state["messages"])
        if len(seen) == 1:
            channel.publish_control("session", "run", "id", "new direction")
            calls = [{"id": "call", "name": "write", "args": {}}] if with_tools else []
            return {"messages": [AIMessage(content="old", tool_calls=calls)]}
        return {"messages": [AIMessage(content="new")]}

    def forbidden(_):
        pytest.fail("Superseded tools must not be dispatched")

    graph, config = make_graph(model, runtime, tools=RunnableLambda(forbidden) if with_tools else None, pv=forbidden)
    await graph.ainvoke({"messages": [HumanMessage(content="original")]}, config, durability="exit")
    assert len(seen) == 2 and seen[1][-1].content == "new direction"
    assert any(isinstance(m, ToolMessage) for m in seen[1]) == with_tools
    checkpoint = await graph.aget_state(config)
    assert any(m.content == "new direction" for m in checkpoint.values["messages"])
    with pytest.raises(ControlInputError):
        channel.publish_control("session", "run", "late", "late")


async def test_parallel_tools_complete_before_steering_is_applied(setup_run):
    import asyncio

    channel, runtime = setup_run
    seen = []
    completed = []

    def model(state):
        seen.append(state["messages"])
        calls = [{"id": n, "name": n, "args": {}} for n in ("one", "two")] if len(seen) == 1 else []
        return {"messages": [AIMessage(content="", tool_calls=calls)]}

    async def tool(value):
        call = value["tool_call"]
        if call["id"] == "one":
            channel.publish_control("session", "run", "id", "after batch")
        await asyncio.sleep(0.01 if call["id"] == "one" else 0.03)
        completed.append(call["id"])
        return {"messages": [ToolMessage(tool_call_id=call["id"], content=call["id"])]}

    graph, config = make_graph(model, runtime, tools=RunnableLambda(tool), pv=lambda _: {})
    await graph.ainvoke({"messages": [HumanMessage(content="start")]}, config, durability="exit")
    assert sorted(completed) == ["one", "two"] and len(seen) == 2
    assert seen[1][-1].content == "after batch"
    assert len([m for m in seen[1] if isinstance(m, ToolMessage)]) == 2
