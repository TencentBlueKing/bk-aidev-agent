"""Application-authenticated answer preview and history for standard plugin executions."""

import re
from threading import BoundedSemaphore

from blueapps.account.decorators import login_exempt
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.utils.decorators import method_decorator
from rest_framework.response import Response
from rest_framework.views import APIView

from aidev_bkplugin.packages.drf.renderers import APIRenderer, get_response_trace_id
from aidev_bkplugin.services.answer_stream import (
    answer_stream_capability,
    reasoning_messages,
    replay_handler,
    stream_answer,
)

_stream_slots = BoundedSemaphore(8)
_TRACE_ID_PATTERN = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_ERROR_MESSAGES = {
    "not_found": "Plugin execution not found",
    "unsupported": "Plugin execution does not support answer previews",
    "execution_mismatch": "The node execution does not match",
    "not_ready": "Answer history is not available until execution ends",
}


def _preview_execution_error(request, execution) -> str | None:
    storage = execution.storage
    if not storage.get("answer_stream") or storage.get("agent_type") != "chat":
        return "unsupported"
    expected = request.GET.get("node_execution_id")
    if not expected or storage.get("node_execution_id") != expected:
        return "execution_mismatch"
    return None


def output_stream(request, execution):
    error = _preview_execution_error(request, execution)
    from bk_plugin_framework.constants import State
    from bk_plugin_framework.kit.execution import get_execution_state
    from bk_plugin_framework.kit.sse import encode_sse, sse_response

    if execution.state not in {State.POLL, State.SUCCESS, State.FAIL}:
        error = error or "unsupported"
    if error is not None:
        return JsonResponse(
            {
                "result": False,
                "data": None,
                "message": _ERROR_MESSAGES[error],
                "trace_id": getattr(request, "trace_id", ""),
                "reason": error,
            },
            status=409,
        )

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


@method_decorator(login_exempt, name="dispatch")
class AnswerHistory(APIView):
    """Read the completed turn using the application that invoked it."""

    authentication_classes = []
    permission_classes = []
    renderer_classes = [APIRenderer]
    http_method_names = ["get"]

    @staticmethod
    def _error(reason: str, status: int) -> Response:
        return Response(
            {"code": str(status), "message": _ERROR_MESSAGES[reason], "data": {"reason": reason}},
            status=status,
            headers={"Cache-Control": "no-store"},
        )

    def handle_exception(self, exc):
        response = super().handle_exception(exc)
        if isinstance(response.data, dict) and "detail" in response.data:
            response.data = {"code": str(response.status_code), "message": response.data["detail"]}
        return response

    def get(self, request, trace_id: str):
        if not _TRACE_ID_PATTERN.fullmatch(trace_id):
            return self._error("not_found", 404)
        if not answer_stream_capability():
            return self._error("unsupported", 404)

        from bk_plugin_framework.constants import State
        from bk_plugin_framework.kit.execution import (
            InvalidExecutionRecord,
            get_execution,
            require_execution_caller,
            verified_caller_app_code,
        )

        if not verified_caller_app_code(request):
            return self._error("not_found", 404)
        try:
            execution = get_execution(trace_id)
            if execution is None:
                return self._error("not_found", 404)
            require_execution_caller(request, execution)
        except PermissionDenied:
            return self._error("not_found", 404)
        except InvalidExecutionRecord:
            return self._error("unsupported", 409)

        error = _preview_execution_error(request, execution)
        if error is not None:
            return self._error(error, 409)
        if execution.state not in {State.SUCCESS, State.FAIL}:
            return self._error("not_ready", 409)

        from aidev_bkplugin.services.agent_session import SessionManager

        storage = execution.storage
        session_code, turn_id = storage.get("session_code"), storage.get("turn_id")
        if not session_code or not turn_id:
            return self._error("unsupported", 409)
        contents = SessionManager(storage.get("plugin_username") or "").list_session_contents(session_code)
        return Response(
            {
                "result": True,
                "data": {"messages": reasoning_messages(contents, turn_id)},
                "code": "success",
                "message": "ok",
                "trace_id": get_response_trace_id(request),
            },
            headers={"Cache-Control": "no-store"},
        )
