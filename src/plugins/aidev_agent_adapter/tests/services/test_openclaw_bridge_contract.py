import json

import pytest
from aidev_agent_adapter.runtimes.openclaw.trace_bridge import install


def test_pinned_bridge_only_injects_chat_send_once(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"version": "2026.11.6"}))
    dist = tmp_path / "dist"
    dist.mkdir()
    server = dist / "server-CDUXLTiq.mjs"
    client = dist / "client-cecYKgQa.mjs"
    server.write_text('this.gateway.request("chat.send", n, { timeoutMs: null })')
    client.write_text("method: t,\n\t\t\t\t\tparams: n\n\t\t\t\t});")
    install(tmp_path)
    assert server.read_text().count("traceparent: e._meta?.traceparent") == 1
    assert client.read_text().count('t === "chat.send" ? r?.traceparent : undefined') == 1
    installed = (server.read_bytes(), client.read_bytes())
    with pytest.raises(ValueError):
        install(tmp_path)
    assert (server.read_bytes(), client.read_bytes()) == installed
    (tmp_path / "package.json").write_text(json.dumps({"version": "unknown"}))
    with pytest.raises(ValueError, match="Review"):
        install(tmp_path)
