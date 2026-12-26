# -*- coding: utf-8 -*-
"""aidev_bkplugin ChatSessionViewSet.pv_files* action 单测。

覆盖点：
- 构造沙箱文件 Service 时注入 get_resource_manager() 的 rm + executor_info（含接入方覆盖场景）
- 6 个 action 参数透传（GET list / DELETE / stat / preview / download_url / upload）
- 上传会话归属校验与沙箱文件异常映射
- 沙箱文件异常 → blueapps 异常映射（404 / 400 / 500）
- preview 返回 HttpResponse(text/plain) + X-Truncated 头透传
- path/max_bytes/expires_in 缺失或默认值回退
"""

import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse

if not settings.configured:
    settings.configure(
        DEFAULT_CHARSET="utf-8",
        INSTALLED_APPS=[],
        PLATFORM_CODE="00",
        REST_FRAMEWORK={},
        USE_I18N=False,
        BK_APP_CODE="app-code",
        BK_APP_SECRET="app-secret",
        BKAUTH_BACKEND_TYPE="bk_ticket",
    )
else:
    # 显式补齐相关配置，供 _make_pv_file_service 读取
    setattr(settings, "BK_APP_CODE", getattr(settings, "BK_APP_CODE", "app-code"))
    setattr(settings, "BK_APP_SECRET", getattr(settings, "BK_APP_SECRET", "app-secret"))
    setattr(settings, "BKAUTH_BACKEND_TYPE", getattr(settings, "BKAUTH_BACKEND_TYPE", "bk_ticket"))


base_mod = types.ModuleType("aidev_bkplugin.views.base")
base_mod.IgnoreClientContentNegotiation = object
base_mod.PluginResourceManager = MagicMock()
base_mod.PluginResourceManager.return_value.resolve_access_token.return_value = None
base_mod.PluginViewSet = object
base_mod.logger = MagicMock()
# session.py 从 base 导入 resolve_tenant_id；此处 stub 返回空串（不改变既有 executor_info 断言）
base_mod.resolve_tenant_id = lambda request: ""
sys.modules["aidev_bkplugin.views.base"] = base_mod

# view 层已改为按请求取 ``self.client``，不再有模块级 client 可 patch；
# 这里保留一个跨用例共享的 fake client，由 view fixture 注入到实例上。
fake_client = SimpleNamespace(api=MagicMock())

agent_config_mod = types.ModuleType("aidev_bkplugin.services.agent_config")
agent_config_mod.AgentConfigFetcher = MagicMock()
sys.modules["aidev_bkplugin.services.agent_config"] = agent_config_mod

from aidev_agent.services.sandbox_pv_files import (  # noqa: E402
    SandboxFileError,
    SandboxFileInvalidArgumentError,
    SandboxFileInvalidRequestError,
    SandboxFileNotFoundError,
    SandboxFileServerError,
    SandboxVolumeNotFoundError,
    third_party_session_volume_name,
)
from aidev_bkplugin.views import session as session_mod  # noqa: E402
from blueapps.core.exceptions import ClientBlueException, ServerBlueException  # noqa: E402


def _request(
    query_params=None,
    username="alice",
    method="GET",
    cookies=None,
    meta=None,
    path="/pv-files",
    files=None,
):
    return SimpleNamespace(
        query_params=query_params or {},
        user=SimpleNamespace(username=username),
        method=method,
        COOKIES=cookies or {},
        META=meta or {},
        path=path,
        FILES=SimpleNamespace(getlist=lambda field_name: files or [] if field_name == "files" else []),
    )


@pytest.fixture
def view():
    instance = session_mod.ChatSessionViewSet()
    # PluginViewSet 是假基类（object），client 非 property，可直接实例赋值
    instance.client = fake_client
    # 对齐真实基类的默认实现：按请求用户构造 PluginResourceManager
    instance.get_resource_manager = lambda: session_mod.PluginResourceManager(username="alice", tenant_id="")
    return instance


@pytest.fixture
def mock_svc():
    """打桩沙箱文件 Service 实例；测试点：view 层是否正确构造 + 参数透传。"""
    with patch.object(session_mod, "SandboxPvFileService") as svc_cls:
        instance = MagicMock()
        instance._executor_info = {}

        def _build(resource_manager, executor_info):
            instance._rm = resource_manager
            return instance

        svc_cls.side_effect = _build
        yield instance, svc_cls


def _sub_agent_rm(access_token="sub-agent-token"):
    """接入方覆盖 get_resource_manager() 返回的子智能体 rm。"""
    rm = MagicMock()
    rm.app_code = "sub-agent"
    rm.app_secret = "sub-agent-secret"
    rm.get_agent_code.return_value = "sub-agent"
    rm.retrieve_agent_config.return_value = {"engine_code": "aidev", "is_third_party_agent": False}
    rm.resolve_access_token.return_value = access_token
    return rm


@pytest.fixture(autouse=True)
def _reset_retrieve_chat_session_mock():
    """fake_client 是 module 级 mock，跨测试共享；每个用例前重置 retrieve_chat_session
    的 side_effect / return_value / call_history，避免 TestCheckSessionOwner 里配的
    side_effect 泄露到后续 TestPvFiles* 用例（那些用例默认应"归属校验通过"）。
    """
    fake_client.api.retrieve_chat_session.reset_mock(side_effect=True, return_value=True)
    session_mod.PluginResourceManager.reset_mock()
    # 标准插件部署下 SaaS 即 Agent，默认 rm 的应用凭证与 settings 一致
    session_mod.PluginResourceManager.return_value.app_code = settings.BK_APP_CODE
    session_mod.PluginResourceManager.return_value.app_secret = settings.BK_APP_SECRET
    session_mod.PluginResourceManager.return_value.get_agent_code.return_value = settings.BK_APP_CODE
    session_mod.PluginResourceManager.return_value.retrieve_agent_config.return_value = {
        "engine_code": "aidev",
        "is_third_party_agent": False,
    }
    session_mod.PluginResourceManager.return_value.resolve_access_token.return_value = None
    latest_image = (
        session_mod.PluginResourceManager.return_value.get_client.return_value.api.retrieve_latest_skill_version_image
    )
    latest_image.reset_mock()
    yield


# ---------------------------------------------------------------------------
# _make_pv_file_service：构造凭证注入
# ---------------------------------------------------------------------------


class TestMakePvFileService:
    def test_injects_rm_and_executor_info(self, view, mock_svc):
        """默认场景：cookie/meta 均无 ticket，executor_info 里 bk_ticket_value 为空串。"""
        instance, svc_cls = mock_svc
        result = view._make_pv_file_service(_request())
        assert result is instance
        # PluginResourceManager 应以 username + tenant_id 构造（tenant_id 由 resolve_tenant_id 解析，此处 stub 返回空串）
        session_mod.PluginResourceManager.assert_called_with(username="alice", tenant_id="")
        # 沙箱文件 Service 构造参数验证
        call_kwargs = svc_cls.call_args.kwargs
        assert call_kwargs["resource_manager"] is session_mod.PluginResourceManager.return_value
        assert call_kwargs["executor_info"] == {
            "app_code": settings.BK_APP_CODE,
            "app_secret": settings.BK_APP_SECRET,
            "executor": "alice",
            "bk_ticket_key": "bk_ticket",
            "bk_ticket_value": "",
        }

    def test_reads_bk_ticket_from_cookie(self, view, mock_svc):
        """前端直调路径：cookie 里的 bk_ticket 被读取并透传到 executor_info。"""
        _, svc_cls = mock_svc
        view._make_pv_file_service(_request(cookies={"bk_ticket": "cookie-ticket-abc"}))
        call_kwargs = svc_cls.call_args.kwargs
        assert call_kwargs["executor_info"]["bk_ticket_key"] == "bk_ticket"
        assert call_kwargs["executor_info"]["bk_ticket_value"] == "cookie-ticket-abc"

    def test_falls_back_to_meta_header_when_cookie_missing(self, view, mock_svc):
        """兜底：cookie 无 ticket 时读 HTTP_AIDEV_TICKET header。"""
        _, svc_cls = mock_svc
        view._make_pv_file_service(_request(meta={"HTTP_AIDEV_TICKET": "meta-ticket-xyz"}))
        call_kwargs = svc_cls.call_args.kwargs
        assert call_kwargs["executor_info"]["bk_ticket_value"] == "meta-ticket-xyz"

    def test_cookie_wins_over_meta_when_both_present(self, view, mock_svc):
        """优先级：cookie > meta header。"""
        _, svc_cls = mock_svc
        view._make_pv_file_service(
            _request(
                cookies={"bk_ticket": "cookie-wins"},
                meta={"HTTP_AIDEV_TICKET": "meta-loser"},
            )
        )
        call_kwargs = svc_cls.call_args.kwargs
        assert call_kwargs["executor_info"]["bk_ticket_value"] == "cookie-wins"

    def test_uses_bk_token_key_for_open_env(self, view, mock_svc, monkeypatch):
        """外部环境：BKAUTH_BACKEND_TYPE=bk_token 时读 cookie[bk_token]。"""
        monkeypatch.setattr(settings, "BKAUTH_BACKEND_TYPE", "bk_token")
        _, svc_cls = mock_svc
        view._make_pv_file_service(_request(cookies={"bk_token": "open-token-123"}))
        call_kwargs = svc_cls.call_args.kwargs
        assert call_kwargs["executor_info"]["bk_ticket_key"] == "bk_token"
        assert call_kwargs["executor_info"]["bk_ticket_value"] == "open-token-123"

    def test_upload_injects_file_kit_snapshot(self, view, mock_svc):
        """上传时走平台 latest image 接口，把 file-kit 镜像写入 snapshot。"""
        instance, svc_cls = mock_svc
        rm = session_mod.PluginResourceManager.return_value
        rm.get_client.return_value.api.retrieve_latest_skill_version_image.return_value = {
            "data": {"image": "mirrors.tencent.com/bkpaas-sandbox/bkaidev/file-kit:0.0.9"}
        }
        uploaded_file = SimpleUploadedFile("report.txt", b"report", content_type="text/plain")

        view.pv_files_upload(_request(method="POST", files=[uploaded_file]), pk="s1")

        assert "snapshot" not in svc_cls.call_args.kwargs["executor_info"]
        assert instance._executor_info["snapshot"] == ("mirrors.tencent.com/bkpaas-sandbox/bkaidev/file-kit:0.0.9")
        rm.get_client.return_value.api.retrieve_latest_skill_version_image.assert_called_once_with()

    def test_uses_overridden_resource_manager(self, view, mock_svc):
        """接入方覆盖 get_resource_manager()：PV 接口用其 rm，应用凭证与 access_token 均取自该 rm。"""
        _, svc_cls = mock_svc
        sub_rm = _sub_agent_rm()
        view.get_resource_manager = lambda: sub_rm

        view._make_pv_file_service(_request())

        call_kwargs = svc_cls.call_args.kwargs
        assert call_kwargs["resource_manager"] is sub_rm
        assert call_kwargs["executor_info"]["app_code"] == "sub-agent"
        assert call_kwargs["executor_info"]["app_secret"] == "sub-agent-secret"
        assert call_kwargs["executor_info"]["access_token"] == "sub-agent-token"
        sub_rm.resolve_access_token.assert_called_once_with("alice")
        session_mod.PluginResourceManager.assert_not_called()

    def test_falls_back_to_settings_when_rm_has_no_app_credential(self, view, mock_svc):
        """自定义 rm 未提供 app_code/app_secret 时回退 settings，保持旧行为。"""
        _, svc_cls = mock_svc
        bare_rm = MagicMock(spec=["resolve_access_token", "retrieve_chat_session", "get_paas_sbx_client"])
        bare_rm.resolve_access_token.return_value = None
        view.get_resource_manager = lambda: bare_rm

        view._make_pv_file_service(_request())

        executor_info = svc_cls.call_args.kwargs["executor_info"]
        assert svc_cls.call_args.kwargs["resource_manager"] is bare_rm
        assert executor_info["app_code"] == settings.BK_APP_CODE
        assert executor_info["app_secret"] == settings.BK_APP_SECRET

    def test_falls_back_to_default_rm_when_override_returns_none(self, view, mock_svc):
        _, svc_cls = mock_svc
        view.get_resource_manager = lambda: None

        view._make_pv_file_service(_request())

        session_mod.PluginResourceManager.assert_called_once_with(username="alice", tenant_id="")
        assert svc_cls.call_args.kwargs["resource_manager"] is session_mod.PluginResourceManager.return_value

    def test_no_username_keeps_degraded_path(self, view, mock_svc):
        """无用户名时不调 get_resource_manager()（其 get_username 会抛错），仍返回 service 交由下游拒绝。"""
        instance, svc_cls = mock_svc
        view.get_resource_manager = MagicMock(side_effect=ValueError("无法获取用户名"))

        result = view._make_pv_file_service(_request(username=""))

        assert result is instance
        view.get_resource_manager.assert_not_called()
        session_mod.PluginResourceManager.assert_called_once_with(username="", tenant_id="")
        assert svc_cls.call_args.kwargs["executor_info"]["executor"] == ""

    def test_upload_snapshot_uses_overridden_resource_manager(self, view, mock_svc):
        instance, _ = mock_svc
        sub_rm = _sub_agent_rm()
        sub_rm.get_client.return_value.api.retrieve_latest_skill_version_image.return_value = {
            "data": {"image": "file-kit:1.0.0"}
        }
        view.get_resource_manager = lambda: sub_rm
        uploaded_file = SimpleUploadedFile("report.txt", b"report", content_type="text/plain")

        view.pv_files_upload(_request(method="POST", files=[uploaded_file]), pk="s1")

        sub_rm.get_client.return_value.api.retrieve_latest_skill_version_image.assert_called_once_with()
        session_mod.PluginResourceManager.assert_not_called()
        assert instance._executor_info["snapshot"] == "file-kit:1.0.0"


class TestPvFilesWithOverriddenResourceManager:
    def test_download_url_queries_session_and_paas_with_sub_agent_credential(self, view):
        """真实 SandboxPvFileService 链路：会话查询与 PaaS 沙箱请求都使用覆盖后的 rm 和其 app_code。"""
        sub_rm = _sub_agent_rm()
        sub_rm.retrieve_chat_session.return_value = {"session_property": {"sandbox_pv_id": "v1"}}
        paas_client = sub_rm.get_paas_sbx_client.return_value
        paas_client.get_download_url.request.return_value.json.return_value = {"download_url": "https://cdn/x"}
        view.get_resource_manager = lambda: sub_rm

        response = view.pv_files_download_url(_request({"path": "report.md"}), pk="[sub-agent]s1")

        assert response.data == {"download_url": "https://cdn/x"}
        sub_rm.retrieve_chat_session.assert_called_once_with("[sub-agent]s1")
        executor_info = sub_rm.get_paas_sbx_client.call_args.args[0]
        assert executor_info["app_code"] == "sub-agent"
        assert executor_info["access_token"] == "sub-agent-token"
        request_kwargs = paas_client.get_download_url.request.call_args.kwargs
        assert request_kwargs["path_params"] == {"app_code": "sub-agent", "volume_id": "v1"}
        session_mod.PluginResourceManager.assert_not_called()


# ---------------------------------------------------------------------------
# pv_files (GET / DELETE)
# ---------------------------------------------------------------------------


class TestPvFilesGet:
    def test_list_forwards_path_and_returns_data(self, view, mock_svc):
        instance, _ = mock_svc
        instance.list_files.return_value = {"count": 1, "results": [{"path": "a.txt"}]}
        response = view.pv_files(_request({"path": "sub/"}), pk="s1")
        assert response.data == {"count": 1, "results": [{"path": "a.txt"}]}
        # 视图只透传原始入参，归一化由 Service 负责
        instance.list_files.assert_called_once_with(session_code="s1", path="sub/", since=None, until=None)

    def test_list_translates_not_found(self, view, mock_svc):
        from blueapps.core.exceptions import ResourceNotFound

        instance, _ = mock_svc
        instance.list_files.side_effect = SandboxFileNotFoundError("nf")
        with pytest.raises(ResourceNotFound) as excinfo:
            view.pv_files(_request(), pk="s1")
        assert excinfo.value.STATUS_CODE == 404


# ---------------------------------------------------------------------------
# _check_session_owner：归属校验
# 默认 require_access=False 跳过校验（对齐平台侧 PV 只读入口）；
# 仅当显式 require_access=True 时才透传平台归属校验结果。
# ---------------------------------------------------------------------------


class TestCheckSessionOwner:
    @staticmethod
    def _make_http_error(status: int):
        """构造带 response.status_code 的 HTTPResponseError（bkapi_client_core 走 requests.RequestException 签名）。"""
        from bkapi_client_core.exceptions import HTTPResponseError

        response = MagicMock()
        response.status_code = status
        # RequestException 支持 response=... 作为构造 kwarg
        exc = HTTPResponseError(response=response)
        return exc

    def test_default_skips_owner_check(self, view):
        """默认 require_access=False：直接跳过，不调用 retrieve_chat_session（对齐平台侧 PV 只读入口）。"""
        view._check_session_owner(_request(username="alice"), "s1")
        fake_client.api.retrieve_chat_session.assert_not_called()

    def test_owner_ok_passes_through(self, view):
        """require_access=True 且归属校验通过：调 client.api.retrieve_chat_session 无异常，不抛。"""
        # fake_client.api 默认是 MagicMock，任意调用返回新 MagicMock；autouse 已重置 side_effect
        view._check_session_owner(_request(username="alice"), "s1", require_access=True)
        fake_client.api.retrieve_chat_session.assert_called_once_with(
            path_params={"session_code": "s1"},
            headers={"X-BKAIDEV-USER": "alice"},
        )

    @pytest.mark.parametrize("status", [403, 404])
    def test_owner_denied_or_not_found_translates_to_client_error(self, view, status):
        """require_access=True 时：403（非归属）/ 404（会话不存在）→ ClientBlueException，附带对应 code。"""
        fake_client.api.retrieve_chat_session.side_effect = self._make_http_error(status)

        from blueapps.core.exceptions import ClientBlueException

        with pytest.raises(ClientBlueException) as excinfo:
            view._check_session_owner(_request(username="alice"), "s1", require_access=True)
        assert str(status) == excinfo.value.code

    def test_owner_other_http_error_reraises(self, view):
        """require_access=True 时：非 403/404 的 HTTPResponseError 原样抛出，不被吞掉。"""
        from bkapi_client_core.exceptions import HTTPResponseError

        fake_client.api.retrieve_chat_session.side_effect = self._make_http_error(500)

        with pytest.raises(HTTPResponseError):
            view._check_session_owner(_request(username="alice"), "s1", require_access=True)

    def test_pv_files_does_not_check_owner_by_default(self, view, mock_svc):
        """集成：pv_files 默认 require_access=False，即使归属校验会 403，也照常放行调用 Service。"""
        # 即便配置了 403 side_effect，pv_files 因默认跳过归属校验，根本不会触发
        fake_client.api.retrieve_chat_session.side_effect = self._make_http_error(403)

        instance, _ = mock_svc
        instance.list_files.return_value = {"count": 0, "results": []}

        response = view.pv_files(_request(username="alice"), pk="s1")
        assert response.data == {"count": 0, "results": []}
        instance.list_files.assert_called_once()
        fake_client.api.retrieve_chat_session.assert_not_called()


# ---------------------------------------------------------------------------
# pv_files DELETE
# ---------------------------------------------------------------------------


class TestPvFilesDelete:
    def test_delete_forwards_path_and_returns_ok(self, view, mock_svc):
        instance, _ = mock_svc
        instance.delete_file.return_value = None
        response = view.delete_pv_file(_request({"path": "files/a.txt"}, method="DELETE"), pk="s1")
        assert response.status_code == 200
        instance.delete_file.assert_called_once_with(session_code="s1", path="files/a.txt")
        fake_client.api.retrieve_chat_session.assert_called_once()

    def test_delete_invalid_path_is_not_idempotent(self, view, mock_svc):
        """非法路径由 Service 判定；幂等分支不能把它一起吞成 200。"""
        from blueapps.core.exceptions import ClientBlueException

        instance, _ = mock_svc
        instance.delete_file.side_effect = SandboxFileInvalidArgumentError("invalid path")
        with pytest.raises(ClientBlueException) as excinfo:
            view.delete_pv_file(_request({"path": "files/../secret.txt"}, method="DELETE"), pk="s1")
        assert excinfo.value.STATUS_CODE == 400

    def test_delete_not_found_is_idempotent(self, view, mock_svc):
        instance, _ = mock_svc
        instance.delete_file.side_effect = SandboxFileNotFoundError("nf")
        response = view.delete_pv_file(_request({"path": "files/gone.txt"}, method="DELETE"), pk="s1")
        assert response.status_code == 200

    def test_delete_missing_volume_is_not_idempotent(self, view, mock_svc):
        """会话没有 PV 不属于「文件已删掉」，不能被幂等吞成 200。"""
        from blueapps.core.exceptions import ResourceNotFound

        instance, _ = mock_svc
        instance.delete_file.side_effect = SandboxVolumeNotFoundError("session s1 未初始化沙箱 PersistentVolume")
        with pytest.raises(ResourceNotFound):
            view.delete_pv_file(_request({"path": "files/a.txt"}, method="DELETE"), pk="s1")

    def test_delete_checks_owner(self, view, mock_svc):
        from blueapps.core.exceptions import ClientBlueException

        fake_client.api.retrieve_chat_session.side_effect = TestCheckSessionOwner._make_http_error(403)
        with pytest.raises(ClientBlueException):
            view.delete_pv_file(_request({"path": "files/a.txt"}, method="DELETE"), pk="s1")


# ---------------------------------------------------------------------------
# pv_files_stat
# ---------------------------------------------------------------------------


class TestPvFilesStat:
    def test_stat_forwards_path(self, view, mock_svc):
        instance, _ = mock_svc
        instance.stat_file.return_value = {"exists": True, "size": 42}
        response = view.pv_files_stat(_request({"path": "x.txt"}), pk="s1")
        assert response.data == {"exists": True, "size": 42}
        instance.stat_file.assert_called_once_with(session_code="s1", path="x.txt")

    def test_stat_translates_invalid_arg(self, view, mock_svc):
        from blueapps.core.exceptions import ClientBlueException

        instance, _ = mock_svc
        instance.stat_file.side_effect = SandboxFileInvalidArgumentError("ia")
        with pytest.raises(ClientBlueException) as excinfo:
            view.pv_files_stat(_request({"path": "x.txt"}), pk="s1")
        assert excinfo.value.STATUS_CODE == 400


# ---------------------------------------------------------------------------
# pv_files_preview
# ---------------------------------------------------------------------------


class TestPvFilesPreview:
    def test_preview_returns_text_plain_with_x_truncated_true(self, view, mock_svc):
        instance, _ = mock_svc
        instance.preview_file.return_value = (b"hello", True)
        response = view.pv_files_preview(_request({"path": "x.txt"}), pk="s1")
        assert isinstance(response, HttpResponse)
        assert response["Content-Type"].startswith("text/plain")
        assert response["X-Truncated"] == "true"
        assert response.content == b"hello"
        instance.preview_file.assert_called_once_with(session_code="s1", path="x.txt", max_bytes=65536)

    def test_preview_x_truncated_false_default(self, view, mock_svc):
        instance, _ = mock_svc
        instance.preview_file.return_value = (b"hi", False)
        response = view.pv_files_preview(_request({"path": "x.txt"}), pk="s1")
        assert response["X-Truncated"] == "false"

    def test_preview_max_bytes_forwarded(self, view, mock_svc):
        instance, _ = mock_svc
        instance.preview_file.return_value = (b"", False)
        view.pv_files_preview(_request({"path": "x.txt", "max_bytes": "1024"}), pk="s1")
        assert instance.preview_file.call_args.kwargs["max_bytes"] == 1024

    def test_preview_max_bytes_invalid_fallback(self, view, mock_svc):
        instance, _ = mock_svc
        instance.preview_file.return_value = (b"", False)
        view.pv_files_preview(_request({"path": "x.txt", "max_bytes": "abc"}), pk="s1")
        assert instance.preview_file.call_args.kwargs["max_bytes"] == 65536

    def test_preview_translates_415(self, view, mock_svc):
        from blueapps.core.exceptions import ClientBlueException

        instance, _ = mock_svc
        instance.preview_file.side_effect = SandboxFileInvalidRequestError("415")
        with pytest.raises(ClientBlueException) as excinfo:
            view.pv_files_preview(_request({"path": "x.bin"}), pk="s1")
        assert excinfo.value.STATUS_CODE == 400


# ---------------------------------------------------------------------------
# pv_files_download_url
# ---------------------------------------------------------------------------


class TestPvFilesDownloadUrl:
    def test_download_url_forwards_expires(self, view, mock_svc):
        instance, _ = mock_svc
        instance.get_download_url.return_value = {"download_url": "https://cdn/x"}
        response = view.pv_files_download_url(_request({"path": "x.txt", "expires_in": "300"}), pk="s1")
        assert response.data == {"download_url": "https://cdn/x"}
        instance.get_download_url.assert_called_once_with(session_code="s1", path="x.txt", expires_in=300)

    def test_download_url_expires_default(self, view, mock_svc):
        instance, _ = mock_svc
        instance.get_download_url.return_value = {"download_url": "https://x"}
        view.pv_files_download_url(_request({"path": "x.txt"}), pk="s1")
        assert instance.get_download_url.call_args.kwargs["expires_in"] == 600

    def test_download_url_translates_server_error(self, view, mock_svc):
        from blueapps.core.exceptions import ServerBlueException

        instance, _ = mock_svc
        instance.get_download_url.side_effect = SandboxFileServerError("boom")
        with pytest.raises(ServerBlueException) as excinfo:
            view.pv_files_download_url(_request({"path": "x.txt"}), pk="s1")
        assert excinfo.value.STATUS_CODE == 500


class TestPvFilesUpload:
    def test_upload_forwards_files_to_local_service(self, view, mock_svc):
        instance, _ = mock_svc
        upload_result = {
            "count": 1,
            "succeeded": 1,
            "failed": 0,
            "results": [{"path": "files/report.txt", "status": "success"}],
        }
        instance.upload_files.return_value = upload_result
        uploaded_file = SimpleUploadedFile("report.txt", b"report", content_type="text/plain")

        response = view.pv_files_upload(_request(method="POST", files=[uploaded_file]), pk="s1")

        assert response.data == upload_result
        instance.upload_files.assert_called_once_with(
            session_code="s1",
            files=[{"name": "report.txt", "content": b"report", "mime_type": "text/plain"}],
        )

    def test_upload_rejects_invalid_files_before_resolving_snapshot(self, view, mock_svc):
        from blueapps.core.exceptions import ClientBlueException

        instance, _ = mock_svc

        with pytest.raises(ClientBlueException) as excinfo:
            view.pv_files_upload(
                _request(method="POST", files=[SimpleUploadedFile("payload.exe", b"binary")]),
                pk="s1",
            )

        assert excinfo.value.message == "文件类型 .exe 不支持"
        assert excinfo.value.STATUS_CODE == 400
        instance.upload_files.assert_not_called()
        session_mod.PluginResourceManager.return_value.get_client.return_value.api.retrieve_latest_skill_version_image.assert_not_called()

    def test_upload_rejects_oversized_file_without_reading(self, view, mock_svc):
        from aidev_agent.services.sandbox_pv_files import MAX_SESSION_UPLOAD_FILE_SIZE
        from blueapps.core.exceptions import ClientBlueException

        instance, _ = mock_svc
        uploaded_file = SimpleNamespace(
            name="big.txt",
            size=MAX_SESSION_UPLOAD_FILE_SIZE + 1,
            content_type="text/plain",
            read=MagicMock(side_effect=AssertionError("oversized file must not be read")),
        )

        with pytest.raises(ClientBlueException) as excinfo:
            view.pv_files_upload(_request(method="POST", files=[uploaded_file]), pk="s1")

        assert str(MAX_SESSION_UPLOAD_FILE_SIZE) in excinfo.value.message
        assert excinfo.value.STATUS_CODE == 400
        uploaded_file.read.assert_not_called()
        instance.upload_files.assert_not_called()

    def test_upload_rejects_too_many_files_without_reading(self, view, mock_svc):
        from aidev_agent.services.sandbox_pv_files import MAX_SESSION_UPLOAD_FILES
        from blueapps.core.exceptions import ClientBlueException

        instance, _ = mock_svc
        uploaded_files = [
            SimpleNamespace(
                name=f"f{index}.txt",
                size=1,
                content_type="text/plain",
                read=MagicMock(side_effect=AssertionError("too many files must not be read")),
            )
            for index in range(MAX_SESSION_UPLOAD_FILES + 1)
        ]

        with pytest.raises(ClientBlueException) as excinfo:
            view.pv_files_upload(_request(method="POST", files=uploaded_files), pk="s1")

        assert str(MAX_SESSION_UPLOAD_FILES) in excinfo.value.message
        assert excinfo.value.STATUS_CODE == 400
        for uploaded_file in uploaded_files:
            uploaded_file.read.assert_not_called()
        instance.upload_files.assert_not_called()


# ---------------------------------------------------------------------------
# 异常映射：SandboxFileError 基类兜底为 ServerBlueException
# ---------------------------------------------------------------------------


class TestExceptionMapping:
    def test_base_error_fallback_to_500(self):
        from blueapps.core.exceptions import ServerBlueException

        with pytest.raises(ServerBlueException) as excinfo:
            session_mod.ChatSessionViewSet._raise_pv_exc(SandboxFileError("unknown"))
        assert excinfo.value.STATUS_CODE == 500

    def test_not_found_error_maps_to_404(self):
        from blueapps.core.exceptions import ResourceNotFound

        with pytest.raises(ResourceNotFound) as excinfo:
            session_mod.ChatSessionViewSet._raise_pv_exc(SandboxFileNotFoundError("nf"))
        assert excinfo.value.STATUS_CODE == 404

    def test_invalid_argument_maps_to_400(self):
        from blueapps.core.exceptions import ClientBlueException

        with pytest.raises(ClientBlueException) as excinfo:
            session_mod.ChatSessionViewSet._raise_pv_exc(SandboxFileInvalidArgumentError("ia"))
        assert excinfo.value.STATUS_CODE == 400

    def test_invalid_request_maps_to_400(self):
        from blueapps.core.exceptions import ClientBlueException

        with pytest.raises(ClientBlueException) as excinfo:
            session_mod.ChatSessionViewSet._raise_pv_exc(SandboxFileInvalidRequestError("ir"))
        assert excinfo.value.STATUS_CODE == 400


class TestThirdPartyPvRouting:
    def test_third_party_agent_passes_path_prefix_and_deterministic_volume_name(self, view):
        rm = MagicMock()
        rm.app_code = "ai-pi-01"
        rm.app_secret = "sec"
        rm.get_agent_code.return_value = "ai-pi-01"
        rm.resolve_access_token.return_value = "tok"
        rm.retrieve_agent_config.return_value = {
            "engine_code": "pi",
            "is_third_party_agent": True,
            "tenant_id": "t-demo",
            "agent_code": "ai-pi-01",
            "app_code": "ai-pi-01",
        }
        view.get_resource_manager = lambda: rm

        with patch.object(session_mod, "SandboxPvFileService") as svc_cls:
            view._make_pv_file_service(_request(username="alice"), session_code="sess-pi-1")

        call_kwargs = svc_cls.call_args.kwargs
        assert call_kwargs["path_prefix"] == "sess-pi-1"
        assert call_kwargs["volume_name"] == third_party_session_volume_name("t-demo", "ai-pi-01", "ai-pi-01", "alice")

    def test_native_agent_keeps_default_pv_service_args(self, view):
        rm = MagicMock()
        rm.app_code = "ai-native"
        rm.app_secret = "sec"
        rm.get_agent_code.return_value = "ai-native"
        rm.resolve_access_token.return_value = "tok"
        rm.retrieve_agent_config.return_value = {
            "engine_code": "aidev",
            "is_third_party_agent": False,
            "tenant_id": "t-demo",
            "agent_code": "ai-native",
            "app_code": "ai-native",
        }
        view.get_resource_manager = lambda: rm

        with patch.object(session_mod, "SandboxPvFileService") as svc_cls:
            view._make_pv_file_service(_request(username="alice"), session_code="sess-native-1")

        call_kwargs = svc_cls.call_args.kwargs
        assert "path_prefix" not in call_kwargs
        assert "volume_name" not in call_kwargs

    def test_config_lookup_exception_fails_closed_across_pv_actions(self, view):
        rm = MagicMock()
        rm.app_code = "ai-pi-01"
        rm.app_secret = "sec"
        rm.get_agent_code.return_value = "ai-pi-01"
        rm.resolve_access_token.return_value = "tok"
        rm.retrieve_agent_config.side_effect = RuntimeError("platform timeout")
        view.get_resource_manager = lambda: rm

        uploaded = SimpleUploadedFile("report.txt", b"report", content_type="text/plain")
        with patch.object(session_mod, "SandboxPvFileService") as svc_cls:
            with pytest.raises(ServerBlueException):
                view.pv_files(_request(username="alice"), pk="sess-pi-1")
            with pytest.raises(ServerBlueException):
                view.delete_pv_file(_request(username="alice", query_params={"path": "files/a.txt"}), pk="sess-pi-1")
            with pytest.raises(ServerBlueException):
                view.pv_files_stat(_request(username="alice", query_params={"path": "files/a.txt"}), pk="sess-pi-1")
            with pytest.raises(ServerBlueException):
                view.pv_files_preview(_request(username="alice", query_params={"path": "files/a.txt"}), pk="sess-pi-1")
            with pytest.raises(ServerBlueException):
                view.pv_files_download_url(
                    _request(username="alice", query_params={"path": "files/a.txt"}), pk="sess-pi-1"
                )
            with pytest.raises(ServerBlueException):
                view.pv_files_upload(_request(username="alice", method="POST", files=[uploaded]), pk="sess-pi-1")
            svc_cls.assert_not_called()

    @pytest.mark.parametrize(
        "agent_info",
        [
            None,
            [],
            {},
            {"engine_code": 123},
            {"is_third_party_agent": "yes"},
            {"is_third_party_agent": True, "engine_code": "pi", "tenant_id": "", "agent_code": "ai-pi-01"},
        ],
    )
    def test_ambiguous_or_incomplete_agent_config_fails_closed(self, view, agent_info):
        rm = MagicMock()
        rm.app_code = "ai-pi-01"
        rm.app_secret = "sec"
        rm.get_agent_code.return_value = "ai-pi-01"
        rm.resolve_access_token.return_value = "tok"
        rm.retrieve_agent_config.return_value = agent_info
        view.get_resource_manager = lambda: rm

        with patch.object(session_mod, "SandboxPvFileService") as svc_cls:
            with pytest.raises(ServerBlueException):
                view.pv_files(_request(username="alice"), pk="sess-pi-2")
            svc_cls.assert_not_called()

    @pytest.mark.parametrize(
        "bad_pk",
        [
            "   ",
            ".",
            "..",
            "sess-pi/sub",
            " sess-pi ",
            "sess pi",
            "$STORAGE_PATH/session/",
        ],
    )
    def test_third_party_rejects_blank_or_invalid_session_pk_across_read_actions(self, view, bad_pk):
        rm = MagicMock()
        rm.app_code = "ai-pi-01"
        rm.app_secret = "sec"
        rm.get_agent_code.return_value = "ai-pi-01"
        rm.resolve_access_token.return_value = "tok"
        rm.retrieve_agent_config.return_value = {
            "engine_code": "pi",
            "is_third_party_agent": True,
            "tenant_id": "t-demo",
            "agent_code": "ai-pi-01",
            "app_code": "ai-pi-01",
        }
        view.get_resource_manager = lambda: rm

        with patch.object(session_mod, "SandboxPvFileService") as svc_cls:
            with pytest.raises(ClientBlueException):
                view.pv_files(_request(username="alice"), pk=bad_pk)
            with pytest.raises(ClientBlueException):
                view.pv_files_stat(_request(username="alice", query_params={"path": "files/a.txt"}), pk=bad_pk)
            with pytest.raises(ClientBlueException):
                view.pv_files_preview(_request(username="alice", query_params={"path": "files/a.txt"}), pk=bad_pk)
            with pytest.raises(ClientBlueException):
                view.pv_files_download_url(_request(username="alice", query_params={"path": "files/a.txt"}), pk=bad_pk)
            svc_cls.assert_not_called()

    @pytest.mark.parametrize("bad_session_code", ["   ", "sess-pi/sub", "."])
    def test_content_history_skips_signing_for_blank_or_invalid_session_code(self, bad_session_code):
        content_view = session_mod.ChatSessionContentViewSet()
        content_view.client = SimpleNamespace(
            api=SimpleNamespace(
                get_chat_session_contents=MagicMock(
                    return_value={
                        "data": [{"role": "assistant", "content": "![img](/app/.storage/session/files/a.png)"}]
                    }
                )
            )
        )
        rm = MagicMock()
        rm.app_code = "ai-pi-01"
        rm.app_secret = "sec"
        rm.get_agent_code.return_value = "ai-pi-01"
        rm.resolve_access_token.return_value = "tok"
        rm.retrieve_agent_config.return_value = {
            "engine_code": "pi",
            "is_third_party_agent": True,
            "tenant_id": "t-demo",
            "agent_code": "ai-pi-01",
            "app_code": "ai-pi-01",
        }
        content_view.get_resource_manager = lambda: rm

        with patch.object(session_mod, "SandboxPvFileService") as svc_cls:
            resp = content_view.content(_request(query_params={"session_code": bad_session_code}, username="alice"))
            assert resp.data[0]["content"] == "![img](/app/.storage/session/files/a.png)"
            svc_cls.assert_not_called()
