"""Hermes provider observer. This standalone file is copied into HERMES_HOME."""

import json
import os
import socket
from contextlib import suppress

try:
    # Hermes Gateway publishes its rotation-stable affinity key in the request's context.
    from agent.portal_tags import get_affinity_scope
except ImportError:
    get_affinity_scope = None

SOCKET_ENV = "AIDEV_HERMES_OBSERVER_SOCKET"
PLUGIN_NAME = "aidev-observe"


def _short_string(value):
    return isinstance(value, str) and 0 < len(value) <= 256


def register(ctx):
    address = os.getenv(SOCKET_ENV)
    if not address:
        return

    def send(report):
        with suppress(OSError), socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
            client.setblocking(False)
            client.sendto(json.dumps(report).encode(), address)

    def associate(*, task_id=None, started_at=None, **_):
        # The gateway's HTTP session-affinity key is not its ACP ID. Bind the scope only
        # using trusted Hermes runtime metadata for the specific ACP task and request.
        if not _short_string(task_id) or type(started_at) not in (int, float):
            return
        affinity = get_affinity_scope() if get_affinity_scope is not None else None
        with suppress(OverflowError, ValueError):
            send(["affinity", task_id, affinity if _short_string(affinity) else None, int(started_at * 10**9)])

    # 模型调用由代理记录。这里只关联当前轮次与 Gateway 的会话标识。
    with suppress(ValueError):
        ctx.register_hook("pre_api_request", associate)
