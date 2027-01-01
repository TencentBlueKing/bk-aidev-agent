"""独立于会话状态和可丢弃的预览事件，按插件 trace_id 跟踪异步 Chat。"""

import logging
import time
from datetime import timedelta

from aidev_agent.enums import SessionsStatus
from django.conf import settings
from django.db import DatabaseError, IntegrityError
from django.utils import timezone

from ..models import PluginChatExecution

logger = logging.getLogger(__name__)
_next_cleanup = 0.0


def _timeout(status: str) -> timedelta:
    if status == SessionsStatus.PENDING.value:
        return timedelta(seconds=getattr(settings, "BKAI_CHAT_QUEUE_TIMEOUT", 300))
    return timedelta(seconds=getattr(settings, "BKAI_CHAT_WAIT_TIMEOUT", 1800))


def queue_execution(trace_id: str) -> None:
    try:
        PluginChatExecution.objects.create(trace_id=trace_id, status=SessionsStatus.PENDING.value)
    except IntegrityError as exc:
        raise RuntimeError("插件执行已提交，请勿重复投递") from exc


def start_execution(trace_id: str) -> bool:
    """只有未过期的待执行任务可领取，重复投递不再执行。"""
    now = timezone.now()
    pending = SessionsStatus.PENDING.value
    return bool(
        PluginChatExecution.objects.filter(pk=trace_id, status=pending, updated_at__gt=now - _timeout(pending)).update(
            status=SessionsStatus.RUNNING.value, updated_at=now
        )
    )


def finish_execution(trace_id: str, status: str, error: str = "", *, queued: bool = False) -> None:
    previous = SessionsStatus.PENDING if queued else SessionsStatus.RUNNING
    PluginChatExecution.objects.filter(pk=trace_id, status=previous.value).update(
        status=status, error=error, updated_at=timezone.now()
    )


def execution_status(trace_id: str) -> tuple[str, str]:
    try:
        execution = PluginChatExecution.objects.get(pk=trace_id)
    except PluginChatExecution.DoesNotExist:
        return SessionsStatus.FAILED.value, "插件执行记录不存在或已过期"
    active = execution.status in (SessionsStatus.PENDING.value, SessionsStatus.RUNNING.value)
    if active and timezone.now() - execution.updated_at >= _timeout(execution.status):
        queued = execution.status == SessionsStatus.PENDING.value
        error = "Agent 排队超时" if queued else "Agent 执行超时"
        finish_execution(trace_id, SessionsStatus.FAILED.value, error, queued=queued)
        execution.refresh_from_db()
    return execution.status, execution.error


def cleanup_executions() -> None:
    """由 Worker 顺带清理，未开启预览时也能回收过期记录。"""
    global _next_cleanup
    if time.monotonic() < _next_cleanup:
        return
    _next_cleanup = time.monotonic() + 60
    try:
        expired = PluginChatExecution.objects.filter(updated_at__lt=timezone.now() - timedelta(days=30))
        ids = list(expired.order_by("updated_at").values_list("pk", flat=True)[:1000])
        if ids:
            expired.filter(pk__in=ids).delete()
    except DatabaseError:
        logger.exception("Failed to clean up plugin Chat executions")
