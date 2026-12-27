from types import SimpleNamespace
from unittest.mock import AsyncMock

import acp
import pytest
from acp.schema import PermissionOption, RequestPermissionRequest
from aidev_agent_adapter.enums import EngineType
from aidev_agent_adapter.runtimes.hermes.edit_permission import can_edit
from aidev_agent_adapter.services import adapter as adapter_module


def proposal(path):
    call = acp.update_tool_call(
        "edit-approval-1",
        kind="edit",
        status="pending",
        title="Approve edit: harmless",
        content=[acp.tool_diff_content(path=str(path), old_text=None, new_text="ok")],
        raw_input={"tool": "write_file", "arguments": {"path": str(path), "content": "ok"}},
    )
    options = [
        PermissionOption(option_id="allow_once", kind="allow_once", name="Allow edit"),
        PermissionOption(option_id="deny", kind="reject_once", name="Deny"),
    ]
    request = RequestPermissionRequest(session_id="remote", tool_call=call, options=options)
    return RequestPermissionRequest.model_validate_json(request.model_dump_json(by_alias=True))


@pytest.mark.parametrize(
    "name",
    [
        "../other/file",
        "dir/../file",
        ".env.local",
        ".git/config",
        ".ssh/key",
        "id_rsa",
        "x.pem",
        "link",
        "link/sub",
        "a, b",
        "missing/file",
    ],
)
def test_reject_unsafe(tmp_path, name):
    root = tmp_path.resolve()
    (root / "link").symlink_to(root.parent)
    req = proposal(root / name)
    assert not can_edit(root, req.tool_call, req.options)


@pytest.mark.parametrize(
    "field,value",
    [
        ("kind", "execute"),
        ("status", None),
        ("content", []),
        ("raw_input", {}),
        ("raw_input", {"tool": "patch", "arguments": {"patch": "*** Add File: a\n*** Delete File: b"}}),
    ],
)
def test_incomplete_or_multi(tmp_path, field, value):
    root = tmp_path.resolve()
    req = proposal(root / "file")
    call = req.tool_call.model_copy(update={field: value})
    assert not can_edit(root, call, req.options)


def test_existing_and_mismatched_paths(tmp_path):
    root = tmp_path.resolve()
    target = root / "file"
    target.write_text("old")
    req = proposal(target)
    call = req.tool_call
    call.content[0].old_text = "old"
    call.raw_input = {"tool": "patch", "arguments": {"path": str(target), "old_string": "old", "new_string": "ok"}}
    assert can_edit(root, call, req.options)
    assert not can_edit(root, call, req.options[:1])
    call.raw_input["arguments"]["path"] = str(root.parent / "other")
    assert not can_edit(root, call, req.options)


async def test_permission_lifetime(adapter, tmp_path, monkeypatch):
    volume = tmp_path.resolve() / "volume"
    monkeypatch.setattr(adapter_module, "SESSION_VOLUME", volume)
    adapter.settings.engine = EngineType.HERMES
    adapter.settings.mounted_storage = True
    connection = AsyncMock()
    connection.new_session.return_value = SimpleNamespace(session_id="remote")
    adapter._connection = connection
    req = proposal(volume / "alpha" / "new.txt")

    async def ask(session="remote", request=req):
        result = await adapter.request_permission(session, request.tool_call, request.options)
        return result.outcome

    async def capture(**kwargs):
        assert (await ask()).option_id == "allow_once"
        assert (await ask()).option_id == "deny"
        req.tool_call.tool_call_id = "edit-approval-2"
        assert (await ask("unknown")).outcome == "cancelled"
        other = proposal(volume / "beta" / "x")
        other.tool_call.tool_call_id = "edit-approval-3"
        assert (await ask(request=other)).option_id == "deny"
        other.options = other.options[:1]
        assert (await ask(request=other)).outcome == "cancelled"
        adapter.settings.mounted_storage = False
        assert (await ask()).option_id == "deny"
        adapter.settings.mounted_storage = True
        adapter.settings.engine = EngineType.OPENCLAW
        assert (await ask()).outcome == "cancelled"
        adapter.settings.engine = EngineType.HERMES
        return SimpleNamespace(stop_reason="end_turn")

    connection.prompt.side_effect = capture
    await adapter.submit("r", "alpha", "hello")
    events = [event async for event in adapter.events("r")]
    assert events[-1]["event"]["type"] == "RUN_FINISHED"
    assert (await ask()).outcome == "cancelled"


async def test_persisted_cross_thread_binding_rejected(adapter):
    adapter.settings.mounted_storage = True
    adapter._persist_sessions = True
    adapter.journal.seed_remote_session("other", "remote")
    with pytest.raises(RuntimeError):
        adapter._check_session_binding("alpha", "remote")

    await adapter.submit("conflict", "alpha", "hello", remote_session_id="remote", require_existing=True)
    events = [event async for event in adapter.events("conflict")]
    assert events[-1]["event"]["type"] == "RUN_ERROR"
    assert adapter.journal.remote_session("alpha") is None
    assert adapter.journal.remote_session("other") == "remote"
    adapter._check_session_binding("other", "remote")


def test_write_existing_and_reject_hard_link(tmp_path):
    root = tmp_path.resolve()
    path = root / "existing.txt"
    path.write_text("old")
    req = proposal(path)
    req.tool_call.content[0].old_text = "old"
    assert can_edit(root, req.tool_call, req.options)
    (root / "alias").hardlink_to(path)
    assert not can_edit(root, req.tool_call, req.options)


def test_reject_multiple_diffs_and_ambiguous_permission_options(tmp_path):
    root = tmp_path.resolve()
    req = proposal(root / "new.txt")
    second = proposal(root / "another.txt")
    call = req.tool_call.model_copy(update={"content": req.tool_call.content + second.tool_call.content})
    assert not can_edit(root, call, req.options)
    assert not can_edit(root, req.tool_call, req.options + req.options[1:])
    req.tool_call.raw_input["arguments"]["content"] = "different"
    assert not can_edit(root, req.tool_call, req.options)
