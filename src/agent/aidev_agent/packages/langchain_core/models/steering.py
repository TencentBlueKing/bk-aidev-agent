"""Gateway model variants reuse the execution's clients and credentials."""

from langchain_core.runnables.fallbacks import RunnableWithFallbacks

from aidev_agent.packages.langchain_core.models.llm_gateway import ChatModel
from aidev_agent.packages.langchain_core.models.runtime import RunModelProvider
from aidev_agent.packages.langchain_core.models.utils import is_model_without_function_calling


class GatewayRunModelProvider(RunModelProvider):
    def __init__(self, model, *, support_vision: bool):
        self._model = model
        self._support_vision = support_vision

    def current_model(self):
        return self._model

    def apply(self, configuration: dict) -> dict:
        current = self._model
        primary = current.runnable if isinstance(current, RunnableWithFallbacks) else current
        if not isinstance(primary, ChatModel):
            raise ValueError("MODEL_SWITCH_UNSUPPORTED")
        model_name = configuration.get("model") or primary.model_name
        if configuration.get("support_vision", self._support_vision) != self._support_vision:
            raise ValueError("INCOMPATIBLE_MODEL_VISION")
        updates = {"model_name": model_name}
        if "reasoning_effort" in configuration:
            updates["reasoning_effort"] = configuration["reasoning_effort"]
        elif model_name != primary.model_name:
            updates["reasoning_effort"] = None
        selected = primary.model_copy(update=updates)
        effort = getattr(selected, "reasoning_effort", None)
        if is_model_without_function_calling(selected) != is_model_without_function_calling(primary):
            raise ValueError("INCOMPATIBLE_MODEL_TOOL_CALLING")
        if isinstance(current, RunnableWithFallbacks):
            if not all(isinstance(model, ChatModel) for model in current.fallbacks):
                raise ValueError("MODEL_SWITCH_UNSUPPORTED")
            fallback_updates = {k: v for k, v in updates.items() if k != "model_name"}
            fallbacks = [model.model_copy(update=fallback_updates) for model in current.fallbacks]
            selected = current.model_copy(update={"runnable": selected, "fallbacks": fallbacks})
        # Copies share the original owned clients. The agent closes those clients once.
        self._model = selected
        return {"model": model_name, "reasoning_effort": effort}
