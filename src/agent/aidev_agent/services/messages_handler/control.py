"""Run-scoped, bounded input channels. Transport acceptance is not graph application."""

import hashlib
import json
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from aidev_agent.enums import ReasoningEffort

MAX_INPUTS = 128
MAX_CONTENT = 16_000


@runtime_checkable
class RunControlChannel(Protocol):
    """Optional capability; unsupported handlers retain their existing behavior."""

    def open_control(self, thread_id: str, run_id: str) -> None: ...

    def publish_control(
        self, thread_id: str, run_id: str, message_id: str, content: str, *, configuration: dict | None = None
    ) -> str: ...

    def publish_current_control(
        self, thread_id: str, message_id: str, content: str, *, configuration: dict | None = None
    ) -> str: ...

    def drain_control(self, thread_id: str, run_id: str, *, close: bool = False) -> list[dict]: ...

    def release_control(self, thread_id: str, run_id: str) -> None: ...


def control_run_id(run_id: str, generation: str) -> str:
    """Fence late inputs even when a transport retries the same logical run ID."""
    if not isinstance(generation, str) or not generation or len(generation) > 128:
        raise ControlInputError("INVALID_GENERATION")
    return hashlib.sha256(json.dumps([run_id, generation]).encode()).hexdigest()


class ControlInputError(ValueError):
    """A rejected run input; safe to expose as a conflict to the caller."""


def encode_input(run_id: str, message_id: str, content: str, *, configuration: dict | None = None) -> str:
    if (
        not isinstance(run_id, str)
        or not isinstance(message_id, str)
        or not run_id
        or not message_id
        or len(run_id) > 128
        or len(message_id) > 128
    ):
        raise ControlInputError("INVALID_INPUT_ID")
    if not isinstance(content, str) or not content.strip() or len(content) > MAX_CONTENT:
        raise ControlInputError("INVALID_CONTENT")
    value = {"run_id": run_id, "message_id": message_id, "content": content}
    if configuration:
        if not isinstance(configuration, dict) or set(configuration) - {"model", "reasoning_effort", "support_vision"}:
            raise ControlInputError("INVALID_MODEL_CONFIGURATION")
        model = configuration.get("model")
        if model is not None and (not isinstance(model, str) or not model.strip() or len(model) > 255):
            raise ControlInputError("INVALID_MODEL_CONFIGURATION")
        effort = configuration.get("reasoning_effort")
        if effort is not None and (
            not isinstance(effort, str) or effort not in {value.value for value in ReasoningEffort}
        ):
            raise ControlInputError("INVALID_MODEL_CONFIGURATION")
        if "support_vision" in configuration and not isinstance(configuration["support_vision"], bool):
            raise ControlInputError("INVALID_MODEL_CONFIGURATION")
        value["configuration"] = configuration
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


@dataclass
class ControlInbox:
    run_id: str
    pending: deque = field(default_factory=deque)
    seen: dict = field(default_factory=dict)
    accepting: bool = True
    lock: threading.Lock = field(default_factory=threading.Lock)

    def publish(self, payload: str) -> None:
        value = json.loads(payload)
        with self.lock:
            if not self.accepting or value["run_id"] != self.run_id:
                raise ControlInputError("NO_ACTIVE_RUN")
            previous = self.seen.get(value["message_id"])
            if previous is not None:
                if previous != payload:
                    raise ControlInputError("MESSAGE_ID_CONFLICT")
                return
            if len(self.seen) >= MAX_INPUTS:
                raise ControlInputError("INPUT_LIMIT")
            self.seen[value["message_id"]] = payload
            self.pending.append(value)

    def drain(self, *, close: bool = False) -> list[dict]:
        with self.lock:
            values = list(self.pending)
            self.pending.clear()
            if close and not values:
                self.accepting = False
            return values
