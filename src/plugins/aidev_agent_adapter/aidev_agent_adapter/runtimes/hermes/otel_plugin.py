"""Hermes v0.23.6 observer plugin. This standalone file is copied into HERMES_HOME."""

import json
import os
import socket
from contextlib import suppress

SOCKET_ENV = "AIDEV_HERMES_OBSERVER_SOCKET"
PLUGIN_NAME = "aidev-observe"


def register(ctx):
    address = os.getenv(SOCKET_ENV)
    if not address:
        return

    def report(failed, *, task_id=None, api_request_id=None, started_at=None, ended_at=None, **_):
        # No model ID, raw request, response, URL, error, or credential leaves Hermes.
        if (
            not isinstance(task_id, str)
            or not 0 < len(task_id) <= 256
            or not isinstance(api_request_id, str)
            or not 0 < len(api_request_id) <= 256
            or type(started_at) not in (int, float)
            or type(ended_at) not in (int, float)
        ):
            return
        with suppress(OSError, OverflowError, ValueError):
            body = json.dumps([task_id, api_request_id, int(started_at * 10**9), int(ended_at * 10**9), failed])
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
                client.setblocking(False)
                client.sendto(body.encode(), address)

    def success(**kwargs):
        report(False, **kwargs)

    def failure(**kwargs):
        report(True, **kwargs)

    for hook, callback in (("post_api_request", success), ("api_request_error", failure)):
        # Older Hermes versions without provider-attempt hooks still run normally.
        with suppress(ValueError):
            ctx.register_hook(hook, callback)
