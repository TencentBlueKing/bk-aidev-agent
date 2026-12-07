"""Application-authenticated answer preview and history for standard plugin executions."""

from threading import BoundedSemaphore

from blueapps.account.decorators import login_exempt
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from aidev_bkplugin.services.answer_stream import (
    answer_stream_capability,
    reasoning_messages,
    replay_handler,
    stream_answer,
)

_stream_slots = BoundedSemaphore(8)


def _error(reason: str, status: int) -> JsonResponse:
    return JsonResponse({"result": False, "reason": reason}, status=status)


def _load_execution(request, trace_id: str):
    if not answer_stream_capability():
        return _error("unsupported", 404)

    from bk_plugin_framework.kit.execution import InvalidExecutionRecord, get_execution, require_execution_caller

    try:
        execution = get_execution(trace_id)
        if execution is None:
            return _error("not_found", 404)
        require_execution_caller(request, execution)
    except PermissionDenied:
        return _error("not_found", 404)
    except InvalidExecutionRecord:
        return _error("unsupported", 409)

    return _preview_execution_error(request, execution) or execution


def _preview_execution_error(request, execution):
    storage = execution.storage
    if not storage.get("answer_stream") or storage.get("agent_type") != "chat":
        return _error("unsupported", 409)
    expected = request.GET.get("node_execution_id")
    if not expected or storage.get("node_execution_id") != expected:
        return _error("execution_mismatch", 409)
    return None


def output_stream(request, execution):
    error = _preview_execution_error(request, execution)
    if error is not None:
        return error

    from bk_plugin_framework.constants import State
    from bk_plugin_framework.kit.execution import get_execution_state
    from bk_plugin_framework.kit.sse import encode_sse, sse_response

    if execution.state not in {State.POLL, State.SUCCESS, State.FAIL}:
        return _error("unsupported", 409)

    trace_id = execution.trace_id

    def is_finished() -> bool:
        return get_execution_state(trace_id) in {None, State.SUCCESS, State.FAIL}

    def events():
        if not _stream_slots.acquire(blocking=False):
            yield encode_sse("end", {"reason": "busy"})
            return
        try:
            handler = replay_handler()
            if handler is None:
                yield encode_sse("end", {"reason": "unsupported"})
                return
            yield from stream_answer(trace_id, handler, is_finished, encode_sse)
        finally:
            _stream_slots.release()

    return sse_response(
        events(),
        trace_id=trace_id,
        error_event=encode_sse("end", {"reason": "upstream_error"}),
    )


@login_exempt
@require_GET
def answer_history(request, trace_id: str):
    execution = _load_execution(request, trace_id)
    if isinstance(execution, JsonResponse):
        return execution

    from bk_plugin_framework.constants import State

    if execution.state not in {State.SUCCESS, State.FAIL}:
        return _error("not_ready", 409)

    from aidev_bkplugin.services.agent_session import SessionManager

    storage = execution.storage
    session_code, turn_id = storage.get("session_code"), storage.get("turn_id")
    if not session_code or not turn_id:
        return _error("unsupported", 409)
    contents = SessionManager(storage.get("plugin_username") or "").list_session_contents(session_code)
    response = JsonResponse({"result": True, "data": {"messages": reasoning_messages(contents, turn_id)}})
    response["Cache-Control"] = "no-store"
    return response
