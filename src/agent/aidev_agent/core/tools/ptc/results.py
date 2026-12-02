"""Convert ToolNode results into the bounded JSON protocol consumed by Python."""

import json
from contextlib import suppress

from langchain_core.messages import ToolMessage

from .protocol import PtcError, encode


def tool_result(message, *, max_bytes: int) -> dict:
    """ToolNode owns result policies; this function only converts and bounds data."""
    if not isinstance(message, ToolMessage):
        raise PtcError("UNSUPPORTED_RESULT", "PTC data tools cannot return graph commands")
    try:
        if message.status == "error":
            payload = {"ok": False, "error": {"code": "TOOL_FAILED", "message": str(message.content)}}
        else:
            value = message.content
            if isinstance(value, str):
                with suppress(ValueError):
                    value = json.loads(value)
            payload = {"ok": True, "value": value}
        encode(payload, max_bytes)
        return payload
    except (PtcError, ValueError, TypeError):
        return {"ok": False, "error": {"code": "INVALID_TOOL_RESULT", "message": "Invalid or oversized tool result"}}
