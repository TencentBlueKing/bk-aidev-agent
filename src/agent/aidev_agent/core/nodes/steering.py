"""One graph boundary and an explicitly injected, per-execution controller."""

import asyncio
import uuid

from langchain_core.callbacks.manager import adispatch_custom_event, dispatch_custom_event
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph._internal._runnable import RunnableCallable

from aidev_agent.core.ag_ui.types import CustomEventNames
from aidev_agent.packages.langchain_core.models.runtime import RunModelProvider


class SteeringRun:
    def __init__(self, handler, thread_id: str, run_id: str, cancel_checker, *, control_id: str):
        self.control_id = control_id
        self.handler, self.thread_id, self.run_id = handler, thread_id, run_id
        self.cancel_checker = cancel_checker

    def drain(self, *, close=False):
        if self.cancel_checker():
            return []
        return self.handler.drain_control(self.thread_id, self.control_id, close=close)


class SteeringController:
    """Bound to this graph at construction, activated only by its owning producer."""

    def __init__(self, model_provider: RunModelProvider | None = None):
        self.model_provider = model_provider
        self.run: SteeringRun | None = None
        self.attached = False

    def update(self, state):
        runtime = self.run
        if runtime is None:
            return {}, []
        last = state["messages"][-1]
        calls = last.tool_calls if isinstance(last, AIMessage) else []
        inputs = runtime.drain(close=isinstance(last, AIMessage) and not calls)
        results = (
            [
                ToolMessage(
                    id=f"steer-skip-{call['id']}",
                    tool_call_id=call["id"],
                    name=call["name"],
                    content="Not executed: new user input arrived before dispatch. Reassess whether this tool is needed.",
                    additional_kwargs={"steering_skipped": True},
                )
                for call in calls
            ]
            if inputs
            else []
        )
        messages = [
            HumanMessage(
                id=uuid.uuid5(uuid.NAMESPACE_URL, f"steer:{runtime.run_id}:{item['message_id']}").hex,
                content=item["content"],
                additional_kwargs={"steering_input": item["message_id"]},
            )
            for item in inputs
        ]
        events = [("on_tool_node_finish", result) for result in results]
        for item in inputs:
            if not item.get("configuration"):
                continue
            value = {"input_id": item["message_id"], "run_id": runtime.run_id}
            try:
                if self.model_provider is None:
                    raise ValueError("MODEL_SWITCH_UNSUPPORTED")
                value.update(self.model_provider.apply(item["configuration"]))
                value["status"] = "applied"
            except ValueError as exc:
                value.update(status="rejected", code=str(exc))
            events.append(("run_model_status", value))
        for message in messages:
            events.append(
                (
                    CustomEventNames.OnUserMessage.value,
                    {
                        "message": {"id": message.id, "role": "user", "content": message.content},
                        "run_id": runtime.run_id,
                        "input_id": message.additional_kwargs["steering_input"],
                    },
                )
            )
        return ({"messages": [*results, *messages]} if inputs else {}), events


def build_input_gate(controller: SteeringController):
    def gate(state, config: RunnableConfig):
        update, events = controller.update(state)
        for name, value in events:
            dispatch_custom_event(name, value, config=config)
        return update

    async def agate(state, config: RunnableConfig):
        update, events = await asyncio.to_thread(controller.update, state)
        for name, value in events:
            await adispatch_custom_event(name, value, config=config)
        return update

    return RunnableCallable(gate, agate)
