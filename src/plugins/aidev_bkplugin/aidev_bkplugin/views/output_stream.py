# -*- coding: utf-8 -*-
"""标准插件实时输出的 SSE 响应。"""

from threading import BoundedSemaphore

from bk_plugin_framework.constants import State
from django.http import JsonResponse
from rest_framework import status

from aidev_bkplugin.services.execution_preview import (
    PREVIEW_ERROR_MESSAGES,
    get_preview_execution_error,
    iter_output_stream,
    parse_after_sequence,
)

_stream_slots = BoundedSemaphore(8)


def output_stream(request, execution):
    from bk_plugin_framework.kit.execution import get_execution_state
    from bk_plugin_framework.kit.sse import encode_sse, sse_response

    error = get_preview_execution_error(execution, request)
    if execution.state not in {State.POLL, State.SUCCESS, State.FAIL}:
        error = error or "unsupported"
    if error is not None:
        return JsonResponse(
            {
                "result": False,
                "data": None,
                "message": PREVIEW_ERROR_MESSAGES[error],
                "trace_id": getattr(request, "trace_id", ""),
                "reason": error,
            },
            status=status.HTTP_404_NOT_FOUND if error == "not_found" else status.HTTP_409_CONFLICT,
        )

    trace_id = execution.trace_id
    # EventSource 自动重连时 URL 不变，最新游标在 Last-Event-ID 中。
    after_sequence = parse_after_sequence(request.META.get("HTTP_LAST_EVENT_ID")) or parse_after_sequence(
        request.GET.get("after_sequence")
    )

    def is_finished() -> bool:
        return execution.state in {State.SUCCESS, State.FAIL} or get_execution_state(trace_id) in {
            None,
            State.SUCCESS,
            State.FAIL,
        }

    def events():
        if not _stream_slots.acquire(blocking=False):
            yield encode_sse("end", {"reason": "busy"})
            return
        try:
            yield from iter_output_stream(trace_id, is_finished, encode_sse, after_sequence=after_sequence)
        finally:
            _stream_slots.release()

    return sse_response(
        events(),
        trace_id=trace_id,
        error_event=encode_sse("end", {"reason": "upstream_error"}),
    )
