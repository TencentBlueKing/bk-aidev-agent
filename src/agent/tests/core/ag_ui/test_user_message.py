import json

import pytest
from ag_ui.core.events import Event
from ag_ui.encoder import EventEncoder
from pydantic import TypeAdapter

from aidev_agent.core.ag_ui.agent import LangGraphAgent
from aidev_agent.core.ag_ui.types import CustomEventNames


@pytest.mark.parametrize("display", [False, True])
async def test_user_message_uses_standard_events_independent_of_model_display(display):
    agent = LangGraphAgent.__new__(LangGraphAgent)
    agent.front_end_display = display
    source = {
        "name": CustomEventNames.OnUserMessage.value,
        "data": {
            "message": {"id": "user1", "role": "user", "content": "direction"},
            "input_id": "input1",
            "run_id": "run1",
        },
    }
    events = [event async for event in agent._handle_on_custom_event(source)]
    wire = [json.loads(EventEncoder().encode(event)[6:]) for event in events]
    assert [event["type"] for event in wire] == [
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
    ]
    assert wire[0]["role"] == "user" and wire[1]["delta"] == "direction"
    assert all(event["messageId"] == "user1" for event in wire)
    for event in wire:
        TypeAdapter(Event).validate_python(event)
