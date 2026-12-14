"""Explicitly injected, execution-local model selection."""

from abc import ABC, abstractmethod
from typing import Any


class RunModelProvider(ABC):
    """A model reference accepted through the node's single llm argument."""

    @abstractmethod
    def current_model(self) -> Any:
        """Return a snapshot for one model invocation and all its retries."""
        ...

    @abstractmethod
    def apply(self, configuration: dict) -> dict:
        """Apply an input at the steer boundary, or raise ValueError."""
        ...
