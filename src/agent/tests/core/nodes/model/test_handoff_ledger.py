# -*- coding: utf-8 -*-
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from aidev_agent.core.nodes.model.handoff_ledger import (
    StaleHandoffError,
    covered_end,
    format_message,
    with_message_refs,
)

LEDGER = [
    HumanMessage(content="查 pod", id="u0"),
    AIMessage(
        content="",
        id="a1",
        tool_calls=[
            {"id": "c1", "name": "ListPo", "args": {"namespace": "dev"}},
            {"id": "c2", "name": "ListPo", "args": {"namespace": "test"}},
        ],
    ),
    ToolMessage(content="test-pods", tool_call_id="c2", id="t2"),
    ToolMessage(content="orphan", tool_call_id="missing", id="t3"),
]


@pytest.mark.parametrize(
    "index, expected",
    [
        (2, '[#2|t2|tool|-] (返回自: ListPo({"namespace": "test"}))\ntest-pods'),
        (3, "[#3|t3|tool|-] orphan"),
    ],
)
def test_format_message(index, expected):
    assert format_message(LEDGER, index) == expected


@pytest.mark.parametrize("original_present", [True, False])
def test_duplicate_tool_call_id_never_guesses_boundary(original_present):
    stored = with_message_refs(LEDGER, {"searchable_until": "t2"})
    duplicate = LEDGER[2].model_copy(update={"id": "other"})
    messages = [duplicate, LEDGER[2] if original_present else LEDGER[2].model_copy(update={"id": "102"})]
    if original_present:
        assert covered_end(messages, stored) == 2
    else:
        with pytest.raises(StaleHandoffError):
            covered_end(messages, stored)


def test_duplicate_user_alias_is_ignored_but_direct_id_still_wins():
    stored = {"searchable_until": "u0"}
    messages = [
        HumanMessage(id=mid, content="提问", response_metadata={"platform_message_id": "u0"})
        for mid in ("101", "102")
    ]
    with pytest.raises(StaleHandoffError):
        covered_end(messages, stored)
    assert covered_end([*messages, LEDGER[0]], stored) == 3
