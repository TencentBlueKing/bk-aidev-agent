# -*- coding: utf-8 -*-
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from aidev_agent.services.sandbox_pv_files import (
    SandboxFileInvalidArgumentError,
    SandboxFileServerError,
    SandboxPvFileService,
    third_party_session_volume_name,
)
from requests import HTTPError as RequestsHTTPError


def _resp(payload=None, *, ok=True, status_code=200, content=b"", headers=None):
    r = MagicMock()
    r.ok = ok
    r.status_code = status_code
    r.raise_for_status.return_value = None
    r.json.return_value = payload if payload is not None else {}
    r.content = content
    r.headers = headers or {}
    return r


def test_prefixed_service_scopes_list_stat_preview_download_delete_and_rejects_traversal():
    rm = MagicMock()
    rm.retrieve_chat_session.return_value = {"session_property": {"sandbox_pv_id": "vol-old-standalone"}}
    client = MagicMock()
    client.list_agent_sandbox_volumes.request.return_value = _resp(
        {"results": [{"name": "session-det", "uuid": "vol-1"}]}
    )
    client.list_files.request.return_value = _resp(
        {
            "count": 2,
            "results": [
                {"path": "sess-1/files/a.txt", "id": "sess-1/files/a.txt", "is_dir": False},
                {"path": "sess-2/files/b.txt", "id": "sess-2/files/b.txt", "is_dir": False},
            ],
        }
    )
    client.stat_file.request.return_value = _resp({"exists": True, "size": 5})
    client.preview_file.request.return_value = _resp(content=b"hello", headers={"X-Truncated": "false"})
    client.get_download_url.request.return_value = _resp({"download_url": "https://dl/a"})
    client.delete_file.request.return_value = _resp({})
    rm.get_paas_sbx_client.return_value = client

    svc = SandboxPvFileService(
        resource_manager=rm,
        executor_info={"app_code": "app1", "executor": "alice"},
        path_prefix="sess-1",
        volume_name="session-det",
    )
    listed = svc.list_files("sess-1")
    assert listed == {"count": 1, "results": [{"path": "files/a.txt", "id": "files/a.txt", "is_dir": False}]}
    assert client.list_files.request.call_args.kwargs["path_params"]["volume_id"] == "vol-1"
    assert "path=sess-1" in client.list_files.request.call_args.kwargs["params"]

    assert svc.stat_file("sess-1", "files/a.txt") == {"exists": True, "size": 5}
    assert "path=sess-1%2Ffiles%2Fa.txt" in client.stat_file.request.call_args.kwargs["params"]
    assert svc.preview_file("sess-1", "files/a.txt") == (b"hello", False)
    assert svc.get_download_url("sess-1", "files/a.txt") == {"download_url": "https://dl/a"}
    svc.delete_file("sess-1", "files/a.txt")
    assert "path=sess-1%2Ffiles%2Fa.txt" in client.delete_file.request.call_args.kwargs["params"]

    client.stat_file.request.reset_mock()
    client.delete_file.request.reset_mock()
    client.preview_file.request.reset_mock()
    client.get_download_url.request.reset_mock()
    client.list_files.request.reset_mock()
    for bad_path in (
        "../sess-2/files/b.txt",
        "/etc/passwd",
        "$STORAGE_PATH/session//other/secret.txt",
        "$STORAGE_PATH/session///etc/passwd",
    ):
        with pytest.raises(SandboxFileInvalidArgumentError):
            svc.stat_file("sess-1", bad_path)
        with pytest.raises(SandboxFileInvalidArgumentError):
            svc.delete_file("sess-1", bad_path)
        with pytest.raises(SandboxFileInvalidArgumentError):
            svc.preview_file("sess-1", bad_path)
        with pytest.raises(SandboxFileInvalidArgumentError):
            svc.get_download_url("sess-1", bad_path)
        with pytest.raises(SandboxFileInvalidArgumentError):
            svc.list_files("sess-1", path=bad_path)
    client.stat_file.request.assert_not_called()
    client.delete_file.request.assert_not_called()
    client.preview_file.request.assert_not_called()
    client.get_download_url.request.assert_not_called()
    client.list_files.request.assert_not_called()


@pytest.mark.parametrize(
    ("purpose", "expected"),
    [
        ("serving", "session-3cf31506247aa94f6da4ca2856fe3645b18dcb9b"),
        ("debug", "session-eb278dfa9bae97f5f55112bfa03494fd6b1a139a"),
    ],
)
def test_upload_and_download_use_session_volume_and_relative_path(purpose, expected):
    volume_id = f"vol-{purpose}"
    args = ("tenant", "demo-app", "demo", "alice")
    volume_name = third_party_session_volume_name(*args, purpose=purpose)
    assert volume_name == expected
    if purpose == "serving":
        assert third_party_session_volume_name(*args) == expected
    rm = MagicMock()
    rm.retrieve_chat_session.return_value = {"session_property": {"sandbox_pv_id": "vol-old-standalone"}}
    rm.update_chat_session_sandbox_pv_id.return_value = {"session_property": {"sandbox_pv_id": "vol-old-standalone"}}
    client = MagicMock()
    client.list_agent_sandbox_volumes.request.return_value = _resp({"results": [{"name": expected, "uuid": volume_id}]})
    rm.get_paas_sbx_client.return_value = client

    backend = MagicMock()
    backend.create_sandbox.return_value = "sbx-1"
    backend.exec_command.return_value = SimpleNamespace(exit_code=0, stderr="")

    svc = SandboxPvFileService(
        resource_manager=rm,
        executor_info={"app_code": "demo-app", "executor": "alice", "snapshot": "file-kit:latest"},
        path_prefix="sess-up",
        volume_name=volume_name,
    )
    with patch("aidev_agent.services.sandbox_pv_files.PaasSandboxBackend", return_value=backend):
        result = svc.upload_files("sess-up", [{"name": "doc.txt", "content": b"abc", "mime_type": "text/plain"}])

    assert backend.create_sandbox.call_args.kwargs["volume_mounts"][0]["volume_id"] == volume_id
    client.get_download_url.request.return_value = _resp({"download_url": "https://dl/doc"})
    svc.get_download_url("sess-up", "files/doc.txt")
    assert client.get_download_url.request.call_args.kwargs["path_params"]["volume_id"] == volume_id
    backend.exec_command.assert_called_once_with("sbx-1", ["mkdir", "-p", "/app/.storage/session/sess-up/files"])
    backend.upload_file.assert_called_once_with("sbx-1", "/app/.storage/session/sess-up/files/doc.txt", b"abc")
    assert result["succeeded"] == 1
    assert result["results"][0]["path"] == "files/doc.txt"
    assert result["results"][0]["id"] == "files/doc.txt"
    client.delete_agent_sandbox_volume.request.assert_not_called()


def test_named_volume_ensure_create_conflict_and_failure():
    # 1) 命中已有确定性卷（即便旧 session 返回旧独立卷 ID，仍以确定性卷为准）
    rm = MagicMock()
    rm.retrieve_chat_session.return_value = {"session_property": {"sandbox_pv_id": "vol-old-standalone"}}
    rm.update_chat_session_sandbox_pv_id.return_value = {"session_property": {"sandbox_pv_id": "vol-old-standalone"}}
    client = MagicMock()
    client.list_agent_sandbox_volumes.request.return_value = _resp(
        {"results": [{"name": "session-det", "uuid": "vol-shared"}]}
    )
    rm.get_paas_sbx_client.return_value = client

    svc = SandboxPvFileService(
        resource_manager=rm,
        executor_info={"app_code": "app1", "executor": "alice"},
        path_prefix="sess-1",
        volume_name="session-det",
    )
    assert svc.ensure_volume("sess-1") == "vol-shared"
    client.create_agent_sandbox_volume.request.assert_not_called()
    assert svc.clone_volume("sess-1") == ""
    svc.discard_volume("vol-shared")
    client.delete_agent_sandbox_volume.request.assert_not_called()

    # 2) 未命中 -> 按确定性卷名创建并返回新 UUID
    rm_create = MagicMock()
    client_create = MagicMock()
    client_create.list_agent_sandbox_volumes.request.return_value = _resp({"results": []})
    client_create.create_agent_sandbox_volume.request.return_value = _resp({"data": {"uuid": "vol-created"}})
    rm_create.get_paas_sbx_client.return_value = client_create
    svc_create = SandboxPvFileService(
        resource_manager=rm_create,
        executor_info={"app_code": "app1", "executor": "alice"},
        path_prefix="sess-2",
        volume_name="session-det",
    )
    assert svc_create.ensure_volume("sess-2") == "vol-created"
    client_create.create_agent_sandbox_volume.request.assert_called_once_with(
        json={"name": "session-det"},
        path_params={"app_code": "app1"},
    )
    rm_create.update_chat_session_sandbox_pv_id.assert_called_once_with("sess-2", "vol-created")
    client_create.delete_agent_sandbox_volume.request.assert_not_called()

    # 3) 创建冲突（HTTP 409 / 异常） -> 回查复用胜出 UUID，不删共享卷
    for conflict_mode in ("http_409", "exc"):
        rm_race = MagicMock()
        client_race = MagicMock()
        client_race.list_agent_sandbox_volumes.request.side_effect = [
            _resp({"results": []}),
            _resp({"results": [{"name": "session-det", "uuid": "vol-winner"}]}),
        ]
        if conflict_mode == "http_409":
            client_race.create_agent_sandbox_volume.request.return_value = _resp(
                {"message": "exists"}, ok=False, status_code=409
            )
        else:
            client_race.create_agent_sandbox_volume.request.side_effect = RequestsHTTPError("conflict")
        rm_race.get_paas_sbx_client.return_value = client_race
        svc_race = SandboxPvFileService(
            resource_manager=rm_race,
            executor_info={"app_code": "app1", "executor": "alice"},
            path_prefix="sess-3",
            volume_name="session-det",
        )
        assert svc_race.ensure_volume("sess-3") == "vol-winner"
        rm_race.update_chat_session_sandbox_pv_id.assert_called_once_with("sess-3", "vol-winner")
        client_race.delete_agent_sandbox_volume.request.assert_not_called()

    # 4) 创建失败且回查仍未命中 -> 抛错、不写错误绑定、不删共享卷
    rm_fail = MagicMock()
    client_fail = MagicMock()
    client_fail.list_agent_sandbox_volumes.request.side_effect = [
        _resp({"results": []}),
        _resp({"results": []}),
    ]
    client_fail.create_agent_sandbox_volume.request.return_value = _resp(
        {"message": "server error"}, ok=False, status_code=500
    )
    rm_fail.get_paas_sbx_client.return_value = client_fail
    svc_fail = SandboxPvFileService(
        resource_manager=rm_fail,
        executor_info={"app_code": "app1", "executor": "alice"},
        path_prefix="sess-4",
        volume_name="session-det",
    )
    with pytest.raises(SandboxFileServerError):
        svc_fail.ensure_volume("sess-4")
    rm_fail.update_chat_session_sandbox_pv_id.assert_not_called()
    client_fail.delete_agent_sandbox_volume.request.assert_not_called()


def test_named_volume_writeback_exception_continues_upload_caches_uuid_and_never_deletes():
    rm = MagicMock()
    rm.retrieve_chat_session.return_value = {"session_property": {"sandbox_pv_id": "vol-old-standalone"}}
    rm.update_chat_session_sandbox_pv_id.side_effect = RuntimeError("platform patch 500")
    client = MagicMock()
    client.list_agent_sandbox_volumes.request.return_value = _resp(
        {"results": [{"name": "session-det", "uuid": "vol-user-shared"}]}
    )
    client.stat_file.request.return_value = _resp({"exists": True, "size": 3})
    rm.get_paas_sbx_client.return_value = client

    backend = MagicMock()
    backend.create_sandbox.return_value = "sbx-wb-err"
    backend.exec_command.return_value = SimpleNamespace(exit_code=0, stderr="")

    svc = SandboxPvFileService(
        resource_manager=rm,
        executor_info={"app_code": "app1", "executor": "alice", "snapshot": "file-kit:latest"},
        path_prefix="sess-wb",
        volume_name="session-det",
    )
    with patch("aidev_agent.services.sandbox_pv_files.PaasSandboxBackend", return_value=backend):
        result = svc.upload_files("sess-wb", [{"name": "doc.txt", "content": b"abc", "mime_type": "text/plain"}])

    rm.update_chat_session_sandbox_pv_id.assert_called_once_with("sess-wb", "vol-user-shared")
    assert backend.create_sandbox.call_args.kwargs["volume_mounts"][0]["volume_id"] == "vol-user-shared"
    assert result["succeeded"] == 1
    assert result["results"][0]["path"] == "files/doc.txt"
    assert result["results"][0]["id"] == "files/doc.txt"
    assert svc.cached_volume_id("sess-wb") == "vol-user-shared"
    client.delete_agent_sandbox_volume.request.assert_not_called()

    # 后续操作直接复用已缓存的确定性 UUID，不再重查或回退旧卷，也不删共享卷
    client.list_agent_sandbox_volumes.request.reset_mock()
    rm.update_chat_session_sandbox_pv_id.reset_mock()
    assert svc.ensure_volume("sess-wb") == "vol-user-shared"
    assert svc.stat_file("sess-wb", "files/doc.txt") == {"exists": True, "size": 3}
    assert client.stat_file.request.call_args.kwargs["path_params"]["volume_id"] == "vol-user-shared"
    client.list_agent_sandbox_volumes.request.assert_not_called()
    rm.update_chat_session_sandbox_pv_id.assert_not_called()
    client.delete_agent_sandbox_volume.request.assert_not_called()


@pytest.mark.parametrize(
    "bad_prefix",
    [
        "",
        "   ",
        ".",
        "..",
        "./",
        "sess-1/sub",
        "sess-1/",
        " sess-1 ",
        "sess 1",
        "$STORAGE_PATH/session/",
        "$STORAGE_PATH/session/sess-1",
        "/sess-1",
        "sess\\sub",
    ],
)
def test_shared_volume_rejects_empty_or_non_single_segment_prefix_without_querying_paas(bad_prefix):
    rm = MagicMock()
    client = MagicMock()
    rm.get_paas_sbx_client.return_value = client

    with pytest.raises(SandboxFileInvalidArgumentError):
        SandboxPvFileService(
            resource_manager=rm,
            executor_info={"app_code": "app1", "executor": "alice"},
            path_prefix=bad_prefix,
            volume_name="session-det",
        )
    client.list_agent_sandbox_volumes.request.assert_not_called()
    client.list_files.request.assert_not_called()
    client.get_download_url.request.assert_not_called()


def test_native_volume_keeps_empty_prefix():
    rm = MagicMock()
    svc = SandboxPvFileService(resource_manager=rm, executor_info={"app_code": "app1", "executor": "alice"})
    assert svc._path_prefix == ""
    assert svc._volume_name == ""
