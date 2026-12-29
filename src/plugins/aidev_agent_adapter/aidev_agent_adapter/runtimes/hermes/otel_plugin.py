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

    def report(failed, *, task_id=None, api_request_id=None, started_at=None, ended_at=None, **_):
        # No model ID, raw request, response, URL, error, or credential leaves Hermes.
        if (
            not _short_string(task_id)
            or not _short_string(api_request_id)
            or type(started_at) not in (int, float)
            or type(ended_at) not in (int, float)
        ):
            return
        with suppress(OverflowError, ValueError):
            send([task_id, api_request_id, int(started_at * 10**9), int(ended_at * 10**9), failed])

    def success(**kwargs):
        report(False, **kwargs)

    def failure(**kwargs):
        report(True, **kwargs)

    for hook, callback in (
        ("pre_api_request", associate),
        ("post_api_request", success),
        ("api_request_error", failure),
    ):
        # Older Hermes versions without provider-attempt hooks still run normally.
        with suppress(ValueError):
            ctx.register_hook(hook, callback)
