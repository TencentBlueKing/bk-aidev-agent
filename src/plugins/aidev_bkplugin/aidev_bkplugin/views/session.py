# -*- coding: utf-8 -*-

from aidev_agent.enums import ChannelType
from aidev_agent.services.messages_handler.factory import message_handler_factory
from aidev_agent.services.sandbox_pv_files import (
    SandboxFileError,
    SandboxFileInvalidArgumentError,
    SandboxFileInvalidRequestError,
    SandboxFileNotFoundError,
    SandboxFileServerError,
    SandboxPvFileService,
    SandboxVolumeNotFoundError,
    fill_user_image_urls,
    iter_user_images_missing_url,
    normalize_shared_session_prefix,
    third_party_session_volume_name,
    validate_session_upload_files,
    validate_session_upload_stats,
)
from bkapi_client_core.exceptions import HTTPResponseError
from blueapps.core.exceptions import ClientBlueException, ResourceNotFound, ServerBlueException
from django.conf import settings
from django.http import HttpResponse
from rest_framework.decorators import action
from rest_framework.parsers import FileUploadParser, MultiPartParser
from rest_framework.views import Response

from aidev_bkplugin.constants import AGUI_PROTOCOL_VERSION, DEFAULT_SESSION_PAGE, DEFAULT_SESSION_PAGE_SIZE
from aidev_bkplugin.services.agent_session import SessionManager
from aidev_bkplugin.services.session_images import sign_history_markdown_images
from aidev_bkplugin.utils import is_local_dev
from aidev_bkplugin.views.base import PluginResourceManager, PluginViewSet, logger, resolve_tenant_id


def _parse_positive_int(value, default):
    """将分页参数解析为正整数，缺失或非法（非数字、小于 1）时回退默认值"""
    if value is None:
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= 1 else default


class ChatSessionViewSet(PluginViewSet):
    session_type: str = "dev" if is_local_dev() else "agent"

    @property
    def channel_type(self):
        """会话创建渠道；Web 列表的默认可见渠道由平台决定。"""
        return ChannelType.POPUP.value

    def list(self, request):
        params = {
            "session_type": self.session_type,
            "protocol_version": AGUI_PROTOCOL_VERSION,
        }
        # Web 不补渠道，让平台返回小鲸 + 企微；OpenAPI 等入口保留原有筛选。
        if self.channel_type != ChannelType.POPUP.value:
            params["channel_type"] = self.channel_type
        page = request.query_params.get("page")
        page_size = request.query_params.get("page_size")
        # 兼容旧前端：仅当显式传入 page 或 page_size 时启用分页，否则保持数组返回
        has_pagination = page is not None or page_size is not None
        if has_pagination:
            params["page"] = _parse_positive_int(page, DEFAULT_SESSION_PAGE)
            params["page_size"] = _parse_positive_int(page_size, DEFAULT_SESSION_PAGE_SIZE)
        result = self.client.api.list_chat_session(headers={"X-BKAIDEV-USER": request.user.username}, params=params)
        data = result["data"]
        if not isinstance(data, dict):
            # 旧后端未分页（返回数组）：在 Agent 侧过滤协议版本
            data = [each for each in data if each.get("protocol_version") == AGUI_PROTOCOL_VERSION]
        return Response(data=data)

    @action(["POST"], url_path="batch_delete", detail=False)
    def batch_delete(self, request):
        result = self.client.api.batch_delete_chat_session(json=request.data)
        return Response(data=result["data"])

    def create(self, request):
        data = {
            "channel_type": self.channel_type,
            **request.data,
            "protocol_version": AGUI_PROTOCOL_VERSION,
            "session_type": self.session_type,
        }
        result = self.client.api.create_chat_session(json=data, headers={"X-BKAIDEV-USER": request.user.username})
        return Response(data=result["data"])

    def update(self, request, pk, **kwargs):
        result = self.client.api.update_chat_session(path_params={"session_code": pk}, json=request.data)
        return Response(data=result["data"])

    def retrieve(self, request, pk, **kwargs):
        result = self.client.api.retrieve_chat_session(path_params={"session_code": pk})
        return Response(data=result["data"])

    @action(["POST"], url_path="ai_rename", detail=True)
    def ai_rename(self, request, pk, **kwargs):
        result = self.client.api.rename_chat_session(path_params={"session_code": pk})
        return Response(data=result["data"])

    @action(["POST"], url_path="fork", detail=True)
    def fork(self, request, pk, **kwargs):
        """分支会话：消息与文件复制都在平台完成，这里只转发。

        复制会话 PV 要用用户票据换智能体 token，与分享接口一样透传 ``AIDEV-TICKET``。
        """
        result = self.client.api.fork_chat_session(
            path_params={"session_code": pk},
            json={"content_id": request.data.get("content_id")},
            headers=_share_identity_headers(request),
        )
        return Response(data=result["data"])

    @action(["GET"], url_path="is_resume", detail=True)
    def is_resume(self, request, pk, **kwargs):
        logger.info(f"[is_resume][agent] 收到轮询请求, pk={pk}, kwargs={kwargs}, request_path={request.path}")
        result = self.client.api.is_resume_session(path_params={"session_code": pk})
        # is_resume_session 返回 True/False（收到回调即为 True）
        data = result.get("data", False)
        is_resume = bool(data) if isinstance(data, (bool, int)) else False
        return Response(data=is_resume)

    @action(
        ["POST"],
        url_path="upload/(?P<file_name>.+)",
        detail=True,
        parser_classes=[FileUploadParser],
    )
    def upload(self, request, pk, file_name, **kwargs):
        if not request.data.get("file", None):
            raise ClientBlueException(message="file is required")
        _data = dict(
            path_params={"session_code": pk, "file_name": file_name},
            data=request.data.get("file", None).read(),
            keep_data=True,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": f'attachment; filename="{file_name}"',
            },
        )
        logger.info(f"upload_chat_session_file data: {_data}")
        result = self.client.api.upload_chat_session_file(
            **_data,
        )
        return Response(data=result["data"])

    def destroy(self, request, pk, **kwargs):
        result = self.client.api.destroy_chat_session(path_params={"session_code": pk})
        return Response(data=result["data"])

    # ------------------------------------------------------------------
    # 会话沙箱 PV 文件（SDK 前端直连 PaaS 沙箱文件接口）
    # ------------------------------------------------------------------

    @staticmethod
    def _raise_pv_exc(exc: SandboxFileError) -> None:
        """沙箱文件异常 → blueapps 异常，与 path is required 等入口同一套信封。"""
        if isinstance(exc, SandboxFileNotFoundError):
            raise ResourceNotFound(message=str(exc)) from exc
        if isinstance(exc, (SandboxFileInvalidArgumentError, SandboxFileInvalidRequestError)):
            raise ClientBlueException(message=str(exc)) from exc
        raise ServerBlueException(message=str(exc)) from exc

    def _check_session_owner(self, request, session_code: str, require_access: bool = False) -> None:
        """校验 session 归属

        改为实例方法：归属校验须走 ``self.client`` 的用户态凭证，静态方法拿不到按请求构造的 client。
        :param require_access: 是否校验会话归属。默认 False
        """
        if not require_access:
            return
        username = request.user.username
        try:
            self.client.api.retrieve_chat_session(
                path_params={"session_code": session_code},
                headers={"X-BKAIDEV-USER": username},
            )
        except HTTPResponseError as exc:
            status_code = getattr(getattr(exc, "response", None), "status_code", 500)
            if status_code in (403, 404):
                raise ClientBlueException(
                    message=f"无权访问会话 {session_code} 或会话不存在",
                    code=str(status_code),
                )
            raise

    @staticmethod
    def _resolve_third_party_pv_options(
        rm,
        *,
        session_code: str,
        app_code: str,
        username: str,
        tenant_id: str,
    ) -> dict[str, str]:
        """第三方框架智能体复用同用户 session PV 并按 session_code 隔离目录。

        配置查询失败或类型无法确认时 fail-closed，避免已绑定共享卷的会话退回无前缀访问；
        仅当明确识别为原生智能体时返回空选项走原有路径。
        """
        if not session_code or not username:
            return {}
        retrieve_cfg = getattr(rm, "retrieve_agent_config", None)
        if rm is None or not callable(retrieve_cfg):
            raise SandboxFileServerError("无法获取智能体配置以确定会话 PV 隔离策略")
        try:
            get_agent_code = getattr(rm, "get_agent_code", None)
            raw_agent_code = get_agent_code() if callable(get_agent_code) else ""
            agent_code_hint = (raw_agent_code.strip() if isinstance(raw_agent_code, str) else "") or (
                app_code or ""
            ).strip()
            if not agent_code_hint:
                raise SandboxFileServerError("无法确定 agent_code，拒绝访问会话 PV")
            agent_info = retrieve_cfg(agent_code=agent_code_hint, headers={"X-BKAIDEV-USER": username})
        except SandboxFileError:
            raise
        except Exception as exc:
            logger.exception("[pv_files] 查询智能体配置失败，拒绝降级无前缀 PV 访问: agent_code=%s", app_code)
            raise SandboxFileServerError("查询智能体配置失败，请稍后重试") from exc

        if not isinstance(agent_info, dict):
            raise SandboxFileServerError("智能体配置响应格式异常，拒绝访问会话 PV")

        engine_code = agent_info.get("engine_code")
        is_third_party_flag = agent_info.get("is_third_party_agent")
        if is_third_party_flag is not None and not isinstance(is_third_party_flag, bool):
            raise SandboxFileServerError("智能体配置 is_third_party_agent 格式异常，拒绝访问会话 PV")
        if engine_code is not None and not isinstance(engine_code, str):
            raise SandboxFileServerError("智能体配置 engine_code 格式异常，拒绝访问会话 PV")

        normalized_engine = engine_code.strip() if isinstance(engine_code, str) else ""
        is_third_party = is_third_party_flag is True or normalized_engine not in {"", "aidev"}
        if is_third_party:
            resolved_tenant = (tenant_id or str(agent_info.get("tenant_id") or "")).strip()
            resolved_app = (str(agent_info.get("app_code") or "") or app_code).strip()
            resolved_agent = (str(agent_info.get("agent_code") or "") or agent_code_hint).strip()
            if not (resolved_tenant and resolved_app and resolved_agent):
                raise SandboxFileServerError("第三方智能体 PV 隔离上下文缺失（tenant_id/app_code/agent_code）")
            validated_prefix = normalize_shared_session_prefix(session_code)
            return {
                "path_prefix": validated_prefix,
                "volume_name": third_party_session_volume_name(resolved_tenant, resolved_app, resolved_agent, username),
            }

        if is_third_party_flag is False or normalized_engine == "aidev":
            return {}
        raise SandboxFileServerError("智能体配置缺少类型标识，拒绝访问会话 PV")

    def _make_pv_file_service(self, request, *, session_code: str = "") -> SandboxPvFileService:
        # username 优先级：request.user.username(apigw请求+前端请求) → X-BKAIDEV-USER header 兜底
        username = request.user.username if hasattr(request, "user") else ""
        if not username:
            username = request.META.get("HTTP_X_BKAIDEV_USER", "")
        tenant_id = resolve_tenant_id(request)
        # 与 self.client 共用 get_resource_manager()，接入方覆盖的子智能体凭证与换票逻辑才对 PV 接口生效；
        # 无用户名时 get_username() 会抛错，沿用默认 rm 交由下游 PaaS 拒绝
        rm = (self.get_resource_manager() if username else None) or PluginResourceManager(
            username=username, tenant_id=tenant_id
        )

        # 用户ticket获取优先级：
        # 1) cookie[BKAUTH_BACKEND_TYPE]：前端浏览器同域直调场景
        # 2) HTTP_AIDEV_TICKET header：cookie 缺失时的手动兜底
        # 3) access_token：apigw 场景，用 username 通过 rm 换取
        ticket_key, bk_ticket = _request_ticket(request)
        executor_info = {
            # agent 运行时按 rm.app_code 创建会话 PV，沙箱接口路径中的 app_code 必须一致
            "app_code": getattr(rm, "app_code", "") or settings.BK_APP_CODE,
            "app_secret": getattr(rm, "app_secret", "") or settings.BK_APP_SECRET,
            "executor": username,
            "bk_ticket_key": ticket_key,
            "bk_ticket_value": bk_ticket,
        }
        # 多租户：供 get_paas_sbx_client 注入 X-Bk-Tenant-Id
        if tenant_id:
            executor_info["tenant_id"] = tenant_id
        if not bk_ticket:
            if username:
                access_token = rm.resolve_access_token(username)
                if access_token:
                    executor_info["access_token"] = access_token
                    logger.info(
                        "[pv_files] cookie ticket empty, fallback to access_token: user=%s, path=%s",
                        username,
                        request.path,
                    )
                else:
                    logger.warning(
                        "[pv_files] no valid user credential (ticket/access_token): "
                        "user=%s, path=%s; downstream PaaS will reject",
                        username,
                        request.path,
                    )
            else:
                logger.warning(
                    "[pv_files] no username (jwt user empty & no X-BKAIDEV-USER header): "
                    "path=%s; downstream PaaS will reject",
                    request.path,
                )

        pv_options = ChatSessionViewSet._resolve_third_party_pv_options(
            rm,
            session_code=session_code,
            app_code=executor_info["app_code"],
            username=username,
            tenant_id=tenant_id,
        )
        if pv_options:
            return SandboxPvFileService(resource_manager=rm, executor_info=executor_info, **pv_options)
        return SandboxPvFileService(resource_manager=rm, executor_info=executor_info)

    @staticmethod
    def _resolve_upload_snapshot(rm) -> str:
        """走平台 image 表查询：取 file-kit 已构建成功的最新镜像。"""
        try:
            result = rm.get_client().api.retrieve_latest_skill_version_image()
        except Exception:
            logger.exception("[pv_files] resolve_upload_snapshot 调平台失败")
            raise
        data = result.get("data") if isinstance(result, dict) else None
        image = data.get("image") if isinstance(data, dict) else ""
        image = image.strip() if isinstance(image, str) else ""
        if not image:
            logger.warning("[pv_files] resolve_upload_snapshot empty")
        return image

    @action(["GET"], url_path="pv_files", detail=True)
    def pv_files(self, request, pk, **kwargs):
        self._check_session_owner(request, pk, require_access=False)
        try:
            svc = self._make_pv_file_service(request, session_code=pk)
            data = svc.list_files(
                session_code=pk,
                path=request.query_params.get("path"),
                since=None,
                until=None,
            )
        except SandboxFileError as exc:
            self._raise_pv_exc(exc)
        return Response(data=data)

    @pv_files.mapping.delete
    def delete_pv_file(self, request, pk, **kwargs):
        self._check_session_owner(request, pk, require_access=True)
        try:
            self._make_pv_file_service(request, session_code=pk).delete_file(
                session_code=pk, path=request.query_params.get("path")
            )
        # 幂等只覆盖「文件不存在」；会话根本没有 PV 是真错误，不能当删除成功返回 200
        except SandboxVolumeNotFoundError as exc:
            self._raise_pv_exc(exc)
        except SandboxFileNotFoundError:
            pass
        except SandboxFileError as exc:
            self._raise_pv_exc(exc)
        return Response()

    @action(["GET"], url_path="pv_files/stat", detail=True)
    def pv_files_stat(self, request, pk, **kwargs):
        self._check_session_owner(request, pk, require_access=False)
        try:
            data = self._make_pv_file_service(request, session_code=pk).stat_file(
                session_code=pk, path=request.query_params.get("path")
            )
        except SandboxFileError as exc:
            self._raise_pv_exc(exc)
        return Response(data=data)

    @action(["GET"], url_path="pv_files/preview", detail=True)
    def pv_files_preview(self, request, pk, **kwargs):
        self._check_session_owner(request, pk, require_access=False)
        max_bytes = _parse_positive_int(request.query_params.get("max_bytes"), 65536)
        try:
            content, truncated = self._make_pv_file_service(request, session_code=pk).preview_file(
                session_code=pk, path=request.query_params.get("path"), max_bytes=max_bytes
            )
        except SandboxFileError as exc:
            self._raise_pv_exc(exc)
        response = HttpResponse(content, content_type="text/plain; charset=utf-8")
        response["X-Truncated"] = "true" if truncated else "false"
        return response

    @action(["GET"], url_path="pv_files/download_url", detail=True)
    def pv_files_download_url(self, request, pk, **kwargs):
        self._check_session_owner(request, pk, require_access=False)
        expires_in = _parse_positive_int(request.query_params.get("expires_in"), 600)
        try:
            data = self._make_pv_file_service(request, session_code=pk).get_download_url(
                session_code=pk, path=request.query_params.get("path"), expires_in=expires_in
            )
        except SandboxFileError as exc:
            self._raise_pv_exc(exc)
        return Response(data=data)

    @action(
        ["POST"],
        url_path="pv_files/upload",
        detail=True,
        parser_classes=[MultiPartParser],
    )
    def pv_files_upload(self, request, pk, **kwargs):
        """批量上传文件到会话 PV。"""
        self._check_session_owner(request, pk, require_access=True)
        uploaded_files = request.FILES.getlist("files")
        try:
            validate_session_upload_stats(uploaded_files)
            files = [
                {
                    "name": upload_file.name,
                    "content": upload_file.read(),
                    "mime_type": upload_file.content_type or "application/octet-stream",
                }
                for upload_file in uploaded_files
            ]
            validate_session_upload_files(files)
        except SandboxFileError as exc:
            self._raise_pv_exc(exc)

        try:
            svc = self._make_pv_file_service(request, session_code=pk)
            snapshot = self._resolve_upload_snapshot(svc._rm)
            if snapshot:
                svc._executor_info["snapshot"] = snapshot
            data = svc.upload_files(session_code=pk, files=files)
        except SandboxFileError as exc:
            self._raise_pv_exc(exc)
        return Response(data=data)


def _copy_session_content_payload(data):
    """复制写消息 payload，避免改写原始 request.data。"""
    if not isinstance(data, dict):
        return data
    payload = dict(data)
    content = payload.get("content")
    if isinstance(content, list):
        payload["content"] = [dict(item) if isinstance(item, dict) else item for item in content]
    return payload


class ChatSessionContentViewSet(PluginViewSet):
    def create(self, request):
        username = request.user.username
        payload = _copy_session_content_payload(request.data)
        if isinstance(payload, dict) and any(iter_user_images_missing_url(payload)):
            session_code = str(payload.get("session_code") or "").strip()
            try:
                fill_user_image_urls(
                    ChatSessionViewSet._make_pv_file_service(self, request, session_code=session_code),
                    payload,
                )
            except SandboxFileError:
                logger.warning("[pv_files] 构造会话文件服务失败，跳过图片 URL 补签: session=%s", session_code)
        result = self.client.api.create_chat_session_content(json=payload, headers={"X-BKAIDEV-USER": username})
        return Response(data=result["data"])

    @action(["GET"], url_path="content", detail=False)
    def content(self, request, **kwargs):
        result = self.client.api.get_chat_session_contents(params=request.query_params)
        data = result["data"]
        session_code = (request.query_params.get("session_code") or "").strip()
        try:
            sign_history_markdown_images(
                data,
                session_code,
                lambda: ChatSessionViewSet._make_pv_file_service(self, request, session_code=session_code),
            )
        except SandboxFileError:
            logger.warning("[pv_files] 构造会话文件服务失败，跳过历史 Markdown 图片签发: session=%s", session_code)
        return Response(data=data)

    def destroy(self, request, pk, **kwargs):
        result = self.client.api.destroy_chat_session_content(path_params={"id": pk})
        return Response(data=result["data"])

    def update(self, request, pk, **kwargs):
        result = self.client.api.update_chat_session_content(path_params={"id": pk}, json=request.data)
        return Response(data=result["data"])

    @action(["POST"], url_path="batch_delete", detail=False)
    def batch_delete(self, request):
        result = self.client.api.batch_delete_chat_session_content(
            json=request.data, headers={"X-BKAIDEV-USER": request.user.username}
        )
        return Response(data=result["data"])

    @action(["POST"], url_path="stop", detail=False)
    def stop(self, request):
        message_handler = message_handler_factory.get()
        data = SessionManager(
            username=request.user.username,
            resource_manager=self.get_resource_manager(),
        ).stop_chat_content(
            request.data,
            run_id=request.data.get("run_id") or None,
            message_handler=message_handler,
        )
        return Response(data=data)


class ChatSessionContentFeedbackViewSet(PluginViewSet):
    def create(self, request):
        username = request.user.username
        result = self.client.api.create_feedback(json=request.data, headers={"X-BKAIDEV-USER": username})
        return Response(data=result["data"])

    @action(["GET"], url_path="reasons", detail=False)
    def reasons(self, request, **kwargs):
        result = self.client.api.get_feedback_reasons(params=request.query_params)
        return Response(data=result["data"])


def _request_ticket(request) -> tuple[str, str]:
    """取请求中的用户票据，返回 ``(ticket_key, ticket)``：cookie 优先，``HTTP_AIDEV_TICKET`` header 兜底。"""
    ticket_key = getattr(settings, "BKAUTH_BACKEND_TYPE", "bk_ticket")
    return ticket_key, request.COOKIES.get(ticket_key, "") or request.META.get("HTTP_AIDEV_TICKET", "")


def _share_identity_headers(request) -> dict:
    """分享接口的身份透传。

    ``X-BKAIDEV-USER`` 标识分享者或访问者；``AIDEV-TICKET`` 仅在分享者本人请求时被 bk-aidev 用于换取智能体 token，
    以重开 1 小时访问窗口。
    """
    headers = {"X-BKAIDEV-USER": request.user.username}
    _, bk_ticket = _request_ticket(request)
    if bk_ticket:
        headers["AIDEV-TICKET"] = bk_ticket
    return headers


class ChatSessionShareView(PluginViewSet):
    def create(self, request):
        result = self.client.api.share_chat_session(json=request.data, headers=_share_identity_headers(request))
        return Response(data=result["data"])

    def retrieve(self, request, pk, **kwargs):
        result = self.client.api.get_shared_chat(
            path_params={"share_token": pk},
            headers=_share_identity_headers(request),
        )
        return Response(data=result["data"])

    @action(["GET"], detail=True, url_path="pv_files/download_url")
    def pv_files_download_url(self, request, pk, **kwargs):
        """分享页产物下载：转发 bk-aidev 按分享窗口签发，签发只用分享者缓存的 token，不透传请求人身份。"""
        result = self.client.api.get_shared_chat_download_url(
            path_params={"share_token": pk},
            params={"path": request.query_params.get("path", "")},
        )
        return Response(data=result["data"])
