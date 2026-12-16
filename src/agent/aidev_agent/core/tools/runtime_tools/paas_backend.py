# -*- coding: utf-8 -*-
"""aidev_agent.core.tools.paas_sandbox.backend

TencentBlueKing is pleased to support the open source community by making
蓝鲸智云 - AIDev (BlueKing - AIDev) available.
Copyright (C) 2025 THL A29 Limited,
a Tencent company. All rights reserved.
Licensed under the MIT License (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
either express or implied. See the License for the
specific language governing permissions and limitations under the License.
We undertake not to change the open source license (MIT license) applicable
to the current version of the project delivered to anyone in the future.

PaasSandboxBackend: 基于蓝鲸 PaaS 平台 Agent Sandbox HTTP API 的远程沙箱后端实现。

该后端统一承担原 PaasSandboxClient 的认证管理、请求构建、响应解析职责，
同时提供与 `FilesystemBackend` 保持一致的公共方法签名，使其可通过
`RuntimeBackendResolver` 注册并路由到远程沙箱环境执行。

注意：本模块仅提供后端实现，不会自动注册运行时。
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import os
import re
import shlex
import threading
from dataclasses import dataclass
from functools import wraps
from time import sleep
from typing import Any, Optional

from langchain_core.runnables import RunnableConfig
from requests.exceptions import ConnectionError, ConnectTimeout, HTTPError, Timeout

from aidev_agent.config import env, settings
from aidev_agent.packages.security.file_safety import deny_reason
from aidev_agent.utils.tracing import CLIENT_SPAN_KIND, get_current_span, recording_span, trace_headers

from .types import (
    EditResult,
    ExecuteResult,
    FileDownloadResponse,
    FileInfo,
    FileUploadResponse,
    GrepMatch,
    ReadResult,
    RuntimeBackend,
    WriteResult,
)
from .utils import check_empty_content, perform_string_replacement

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 辅助函数 & 装饰器
# ---------------------------------------------------------------------------

_NOT_READY_MSG = "AGENT_SANDBOX_SERVICE_NOT_READY"


class PaasSandboxError(Exception):
    """PaaS 沙箱操作异常。

    由 ``_paas_error_enhance`` 装饰器抛出，携带面向 LLM 的可读错误消息。
    在 ``default_tool_call_handler``（node.py）中被特殊处理，
    直接将 ``str(error)`` 返回给 LLM，而不走通用异常日志路径。
    """

    def __init__(self, message, *, code="SANDBOX_ERROR", retryable=False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable

    @classmethod
    def from_error(cls, error, message):
        if isinstance(error, ConnectTimeout):
            # The HTTP layer already exhausted its connection retry budget.
            return cls(message, code="CONNECT_TIMEOUT", retryable=False)
        if isinstance(error, (Timeout, ConnectionError)):
            return cls(message, code="TRANSPORT_ERROR", retryable=True)
        if isinstance(error, HTTPError) and getattr(error.response, "status_code", None) == 404:
            return cls(message, code="SANDBOX_NOT_FOUND")
        if isinstance(error, FileExistsError):
            return cls(message, code="FILE_EXISTS")
        return cls(message)


def _extract_response_message(response) -> str | None:
    """安全地从 response body（JSON）中提取 ``message`` 字段。"""
    if response is None:
        return None
    try:
        body = response.json()
        logger.debug("[_extract_response_message] HTTPError with message: %s", body)
        if isinstance(body, dict) and "message" in body:
            return body.get("message")
        return str(body)
    except Exception:  # noqa: BLE001
        logger.warning("[_extract_response_message] 解析响应体失败", exc_info=True)
    return None


def _paas_error_enhance(func):
    """装饰器：捕获异常并抛出 ``PaasSandboxError``，保留原始异常链。

    放置于上层公开方法（面向 ToolNode/LLM 的方法），统一将异常转为
    ``PaasSandboxError``，由 ``default_tool_call_handler`` 捕获后
    将 ``str(error)`` 直接返回给 LLM。

    异常处理规则：
    - HTTPError：尝试从 response body 提取 message
    - PaasSandboxError：直接透传
    - FileNotFoundError/FileExistsError/IndexError/ValueError/OSError/re.error：
      包装为 PaasSandboxError 并将 str(exc) 返回给 LLM
    - 其他 Exception：直接使用 str(exc)
    """

    @wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except HTTPError as exc:
            message = _extract_response_message(exc.response)
            if message:
                logger.warning("[Harness] HTTPError with message: %s", message)
                raise PaasSandboxError.from_error(exc, f"[Harness] 出现了{message}的问题") from exc
            logger.warning("[Harness] HTTPError: %s", exc)
            raise PaasSandboxError.from_error(exc, f"[Harness] 出现了{exc}的问题") from exc
        except PaasSandboxError:
            raise
        except Exception as exc:
            logger.warning("[Harness] Exception: %s", exc)
            raise PaasSandboxError.from_error(exc, f"[Harness] 出现了{exc}的问题") from exc

    return wrapper


def _paas_retry_on_not_ready(func):
    """NOT_READY 与连接建立超时共用既有的重试次数及等待间隔。"""

    @wraps(func)
    def wrapper(*args, **kwargs):
        for attempt in range(settings.SBX_PAAS_NOT_READY_MAX_RETRIES + 1):
            try:
                return func(*args, **kwargs)
            except (HTTPError, ConnectTimeout) as exc:
                if isinstance(exc, HTTPError):
                    message = _extract_response_message(exc.response)
                    if not (message and _NOT_READY_MSG in message):
                        raise
                reason = "connect_timeout" if isinstance(exc, ConnectTimeout) else "not_ready"
                span = get_current_span()
                if attempt == settings.SBX_PAAS_NOT_READY_MAX_RETRIES:
                    span.set_attribute("sandbox.retry.exhausted", True)
                    raise
                span.add_event("sandbox.retry", {"retry.reason": reason, "retry.count": attempt + 1})
                logger.warning(
                    "PaaS sandbox %s: retry %d/%d for %s",
                    func.__name__,
                    attempt + 1,
                    settings.SBX_PAAS_NOT_READY_MAX_RETRIES,
                    reason,
                )
                sleep(settings.SBX_PAAS_NOT_READY_SLEEP_SECONDS)

    return wrapper


def _trace_sandbox_operation(operation: str):
    """Trace one logical sandbox API operation, including all retries."""

    def decorator(func):
        signature = inspect.signature(func)

        @wraps(func)
        def wrapper(*args, **kwargs):
            with recording_span(
                f"sandbox.{operation}",
                kind=CLIENT_SPAN_KIND,
                attributes={
                    "sandbox.backend": "paas",
                },
            ) as span:
                if operation == "execute" and span.is_recording():
                    with contextlib.suppress(Exception):
                        parameters = signature.bind(*args, **kwargs).arguments
                        span.set_attribute("sandbox.id", str(parameters["sandbox_id"]))
                        # Commands may carry business payloads; record them only in OTel debug mode.
                        if env.bool("BKAI_AGENT_OTEL_DEBUG", False):
                            command = parameters["cmd"]
                            if isinstance(command, list):
                                command = shlex.join(command)
                            limit = max(1, settings.BKAI_AGENT_MAX_INPUT_ATTRIBUTE_LENGTH)
                            span.set_attribute("process.command_line", command[-limit:])
                result = func(*args, **kwargs)
                if operation == "execute" and span.is_recording():
                    with contextlib.suppress(Exception):
                        # Outputs may carry business data; record them only in OTel debug mode.
                        if env.bool("BKAI_AGENT_OTEL_DEBUG", False):
                            limit = max(1, settings.BKAI_AGENT_MAX_OUTPUT_ATTRIBUTE_LENGTH)
                            span.set_attribute("process.stdout", result.stdout[-limit:])
                            span.set_attribute("process.stderr", result.stderr[-limit:])
                        if result.exit_code is not None:
                            span.set_attribute("process.exit.code", int(result.exit_code))
                return result

        return wrapper

    return decorator


def _trace_request_kwargs() -> dict[str, dict[str, str]]:
    """Build optional W3C trace headers for one sandbox HTTP request."""

    headers = trace_headers()
    return {"headers": headers} if headers else {}


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


@dataclass
class ExecResult:
    """命令执行结果。"""

    stdout: str
    stderr: str
    exit_code: int | None


# ---------------------------------------------------------------------------
# PaasSandboxBackend
# ---------------------------------------------------------------------------


class PaasSandboxBackend(RuntimeBackend):
    """蓝鲸 PaaS Sandbox 远程沙箱后端。

    统一承担认证管理、HTTP 请求构建与响应解析（原 PaasSandboxClient 职责），
    以及在远程沙箱环境中执行文件系统操作与命令执行（原 PaasSandboxBackend 职责）。

    设计要点：
    - 与 `FilesystemBackend` 保持相同的方法签名和返回类型
    - 惰性创建沙箱实例（首次调用任一方法时创建）
    - 提供 `kill()` 方法显式销毁沙箱，支持可配置的重试逻辑应对瞬态 HTTP 故障
    - 支持上下文管理器协议（``with`` 语句），实现显式生命周期管理
    - 移除了 ``__del__`` — 依赖 TTL 自动回收或显式 ``kill()`` / 上下文管理器进行清理
    - 所有配置项均通过构造函数显式注入，不依赖任何环境变量

    认证策略：
    - client 由 resource_manager.get_paas_sbx_client 统一构造并注入，
      PaasSandboxBackend 不再直接依赖 BkPaaSSandboxApi。

    Args:
        app_code: 应用编码，用于 API 鉴权和 URL 路径拼接，可选（默认 ``""``）。
        bk_username: 蓝鲸用户名，用于 ``X-Bkapi-Authorization`` 请求头，可选（默认 ``""``）。
        client: 预构建的已授权 BkPaaSSandboxApi client，必填。
        snapshot: 沙箱基础镜像快照名，必填。
        snapshot_entrypoint: 快照入口命令列表（如 ``["python", "-m", "server"]``），必填。
        env_vars: 沙箱启动时注入的环境变量字典，必填。
        sandbox_id: 已有沙箱 UUID，可选。传入后跳过创建流程，直接复用该沙箱。
        workspace: 沙箱工作目录路径，可选。未传入时回退到 API 默认值。
        ttl_seconds: 沙箱固定寿命秒数（从创建起计时），可选。与 idle_timeout_seconds 互斥。
        idle_timeout_seconds: 沙箱空闲超时秒数（从最近一次接口活动起计时），可选。与 ttl_seconds 互斥。
        cpu: CPU 核数上限（最多两位小数），可选。未传入时由 PaaS 取默认值。
        memory: 内存上限，单位 GB（最多两位小数），可选。未传入时由 PaaS 取默认值。

    注意：
        沙箱环境内命令执行与文件操作均为远程操作，性能与失败模式与本地不同。
    """

    def __init__(
        self,
        *,
        app_code: str = "",
        bk_username: str = "",
        client,
        snapshot: str,
        snapshot_entrypoint: list[str],
        env_vars: dict,
        sandbox_id: str | None = None,
        workspace: str | None = None,
        ttl_seconds: int | None = None,
        extra_sensitive_values: list[str] | None = None,
        request_timeout: int | None = None,
        idle_timeout_seconds: int | None = None,
        cpu: float | None = None,
        memory: float | None = None,
    ) -> None:
        """初始化 PaaS Sandbox 后端。

        Args:
            app_code: 应用编码，可选（默认 ``""``）。
            bk_username: 蓝鲸用户名，可选（默认 ``""``）。
            snapshot: 沙箱基础镜像快照名，必填。
            snapshot_entrypoint: 快照入口命令列表，必填。
            env_vars: 沙箱启动时注入的环境变量字典，必填。
            sandbox_id: 已有沙箱 UUID，可选。传入后跳过创建流程，直接复用该沙箱。
            workspace: 沙箱工作目录路径，可选。未传入时回退到 API 默认值。
            ttl_seconds: 沙箱固定寿命秒数，可选。与 idle_timeout_seconds 互斥。
            idle_timeout_seconds: 沙箱空闲超时秒数，可选。与 ttl_seconds 互斥。
            cpu: CPU 核数上限，可选。
            memory: 内存上限（GB），可选。
            client: 预构建的已授权 BkPaaSSandboxApi client，必填。
                由 resource_manager.get_paas_sbx_client 统一构造，
                resource_manager 负责处理认证逻辑，PaasSandboxBackend 不再直接依赖 BkPaaSSandboxApi。
            extra_sensitive_values: 需额外脱敏的值列表（来自 envs_mask 指定的 env 变量值），可选。
        """

        # 认证属性
        self._app_code = app_code
        self._request_timeout = request_timeout
        self._bk_username = bk_username
        self._extra_sensitive_values = extra_sensitive_values or []
        self.client = client
        logger.info(
            f"[credential] PaasSandboxBackend.__init__: "
            f"app_code={app_code!r}, "
            f"bk_username={bk_username!r}, "
            f"client_type={type(client).__name__}"
        )
        # 沙箱属性
        self._sandbox_id: str | None = sandbox_id
        self._snapshot = snapshot
        self._snapshot_entrypoint = snapshot_entrypoint
        self._env_vars = env_vars
        self._sandbox_lock = threading.Lock()
        self._home_dir: str | None = None
        self._workspace = workspace
        if ttl_seconds is not None and idle_timeout_seconds is not None:
            raise ValueError("ttl_seconds 与 idle_timeout_seconds 不能同时设置")
        self._ttl_seconds = ttl_seconds
        self._idle_timeout_seconds = idle_timeout_seconds
        self._cpu = cpu
        self._memory = memory

    # ---- 额外脱敏值 ----

    @property
    def extra_sensitive_values(self) -> list[str]:
        """该 backend 需额外脱敏的值列表（来自 envs_mask 指定的 env 变量值）。"""
        return self._extra_sensitive_values

    # ---- PaaS HTTP API（原 PaasSandboxClient 公开方法） ----

    @_trace_sandbox_operation("create")
    @_paas_retry_on_not_ready
    def create_sandbox(
        self,
        name: Optional[str] = None,
        env_vars: Optional[dict[str, str]] = None,
        snapshot: Optional[str] = None,
        snapshot_entrypoint: Optional[list[str]] = None,
        workspace: Optional[str] = None,
        ttl_seconds: Optional[int] = None,
        volume_mounts: Optional[list[dict[str, Any]]] = None,
        idle_timeout_seconds: Optional[int] = None,
        cpu: Optional[float] = None,
        memory: Optional[float] = None,
    ) -> str:
        """创建沙箱。

        Args:
            name: 沙箱名称（可选）。
            env_vars: 环境变量（可选）。
            snapshot: 镜像文件
            snapshot_entrypoint: 启动入口(可选)
            workspace: 沙箱工作目录路径（可选）。未传入时回退到实例默认值。
            ttl_seconds: 沙箱固定寿命秒数（可选）。与 idle_timeout_seconds 互斥。
            volume_mounts: 共享文件挂载配置列表（可选）。每项为
                {"volume_id": uuid, "mount_path": str, "read_only": bool(可选，省略时可读写)}。
            idle_timeout_seconds: 沙箱空闲超时秒数（可选）。与 ttl_seconds 互斥。
            cpu: CPU 核数上限（可选）。
            memory: 内存上限，单位 GB（可选）。

            超时字段解析：方法参数优先；方法参数两者都未传时才回退到实例默认值。

        Returns:
            创建的沙箱 UUID。

        Raises:
            ValueError: app_code 未配置、超时字段同时设置或返回格式异常。
            HTTPError: API 请求失败。
        """

        if not self._app_code:
            raise ValueError("app_code 未配置（请通过构造函数 app_code 参数传入）")

        payload: dict[str, Any] = {}
        if name is not None:
            payload["name"] = name
        if env_vars is not None:
            payload["env_vars"] = env_vars
        if snapshot is not None:
            payload["snapshot"] = snapshot
        if snapshot_entrypoint is not None:
            payload["snapshot_entrypoint"] = snapshot_entrypoint

        # workspace: 优先使用方法参数，回退到实例默认值
        effective_workspace = workspace if workspace is not None else self._workspace
        if effective_workspace is not None:
            payload["workspace"] = effective_workspace

        # 超时：ttl_seconds 与 idle_timeout_seconds 互斥（PaaS 同传会校验失败），
        # 方法参数任一传入即整体覆盖实例默认值
        if ttl_seconds is not None and idle_timeout_seconds is not None:
            raise ValueError("ttl_seconds 与 idle_timeout_seconds 不能同时设置")
        if ttl_seconds is None and idle_timeout_seconds is None:
            ttl_seconds, idle_timeout_seconds = self._ttl_seconds, self._idle_timeout_seconds
        if ttl_seconds is not None:
            payload["ttl_seconds"] = ttl_seconds
        if idle_timeout_seconds is not None:
            payload["idle_timeout_seconds"] = idle_timeout_seconds

        # 资源上限：优先使用方法参数，回退到实例默认值
        effective_cpu = cpu if cpu is not None else self._cpu
        if effective_cpu is not None:
            payload["cpu"] = effective_cpu
        effective_memory = memory if memory is not None else self._memory
        if effective_memory is not None:
            payload["memory"] = effective_memory

        # volume_mounts: 无实例默认值，仅使用方法参数
        if volume_mounts is not None:
            payload["volume_mounts"] = volume_mounts
        response = self.client.create_sandbox.request(
            json=payload,
            path_params={"app_code": self._app_code},
            **({"timeout": self._request_timeout} if self._request_timeout is not None else {}),
            **_trace_request_kwargs(),
        )
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict) and data.get("uuid"):
            return str(data["uuid"])
        raise ValueError(f"创建沙箱返回格式异常: {data}")

    @_trace_sandbox_operation("destroy")
    @_paas_retry_on_not_ready
    def destroy_sandbox(self, sandbox_id: str, *, timeout: int = 10) -> None:
        """销毁沙箱。

        Args:
            sandbox_id: 沙箱 UUID。
            timeout: HTTP 请求超时秒数，默认 10 秒。防止进程退出时 HTTP 调用无限期挂起。
        """
        response = self.client.delete_sandbox.request(
            path_params={"sandbox_id": sandbox_id},
            timeout=timeout,
            **_trace_request_kwargs(),
        )
        response.raise_for_status()

    @_trace_sandbox_operation("execute")
    @_paas_retry_on_not_ready
    def exec_command(
        self,
        sandbox_id: str,
        cmd: str | list[str],
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: int | None = None,
    ) -> ExecResult:
        """在沙箱中执行命令。

        Args:
            sandbox_id: 沙箱 UUID。
            cmd: 要执行的命令（字符串或命令列表）。
            cwd: 工作目录（可选）。
            env: 环境变量（可选）。
            timeout: 命令超时时间秒（可选）。

        Returns:
            ExecResult 包含 stdout, stderr, exit_code。
        """
        response = self.client.exec_command.request(
            json={"cmd": cmd},
            path_params={"sandbox_id": sandbox_id},
            **({"timeout": timeout} if timeout is not None else {}),
            **_trace_request_kwargs(),
        )
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict):
            return ExecResult(
                stdout=str(data.get("stdout") or ""),
                stderr=str(data.get("stderr") or ""),
                exit_code=data.get("exit_code"),
            )
        # 兼容：如果 data 不是 dict，将其作为 stdout
        return ExecResult(stdout=str(data or ""), stderr="", exit_code=None)

    @_trace_sandbox_operation("upload_file")
    @_paas_retry_on_not_ready
    def upload_file(self, sandbox_id: str, path: str, content: bytes) -> None:
        """上传文件到沙箱。

        Args:
            sandbox_id: 沙箱 UUID。
            path: 远程文件路径（调用方应确保已展开 ``~``）。
            content: 文件内容（字节）。
        """
        filename = path.rsplit("/", 1)[-1] or "upload"
        # 注意：不能使用 data={"path": path}，因为 bkapi_client_core 的
        # RequestContextBuilder.build_data() 会将 POST 请求的 data 转为 json，
        # 导致 files 参数被忽略，服务端收到 JSON 而非 multipart/form-data 返回 400。
        # 解决方案：将 path 字段以 (None, value) 形式嵌入 files 参数，
        # 使其作为 multipart 表单字段发送。
        response = self.client.upload_file.request(
            files={"file": (filename, content), "path": (None, path)},
            path_params={"sandbox_id": sandbox_id},
            **({"timeout": self._request_timeout} if self._request_timeout is not None else {}),
            **_trace_request_kwargs(),
        )
        response.raise_for_status()

    @_trace_sandbox_operation("download_file")
    @_paas_retry_on_not_ready
    def download_file(self, sandbox_id: str, path: str) -> bytes:
        """从沙箱下载文件。

        Args:
            sandbox_id: 沙箱 UUID。
            path: 远程文件路径（调用方应确保已展开 ``~``）。

        Returns:
            文件内容字节。
        """
        response = self.client.download_file.request(
            params={"path": path},
            path_params={"sandbox_id": sandbox_id},
            **_trace_request_kwargs(),
        )
        response.raise_for_status()
        return response.content

    # ---- 沙箱生命周期 ----

    def _ensure_sandbox(self, *, state: dict | None = None) -> str:
        """确保沙箱实例已创建（惰性初始化，线程安全）。

        使用双重检查锁定模式：外层快速路径不持锁，锁内二次检查防止竞态。

        Args:
            state: LangGraph state 字典，用于读取 PV 信息注入 volume_mounts。

        Returns:
            沙箱 UUID。

        Raises:
            异常由 create_sandbox 向上传播。
        """

        if self._sandbox_id is not None:
            return self._sandbox_id

        with self._sandbox_lock:
            if self._sandbox_id is not None:
                return self._sandbox_id

            volume_mounts = self._build_volume_mounts(state)
            self._sandbox_id = self.create_sandbox(
                snapshot=self._snapshot,
                snapshot_entrypoint=self._snapshot_entrypoint,
                env_vars=self._env_vars,
                workspace=self._workspace,
                ttl_seconds=self._ttl_seconds,
                volume_mounts=volume_mounts,
            )
            logger.info("PaaS Sandbox 已创建: %s", self._sandbox_id)
            return self._sandbox_id

    def _build_volume_mounts(self, state: dict | None) -> list[dict] | None:
        """从 state 中的 PV 信息构造 volume_mounts 参数。

        根据 create_agent_sandbox API 文档，volume_mounts 子项结构：
            {"volume_id": uuid, "mount_path": str, "read_only": bool}  # mount_path 必须是绝对路径

        PV 记录带 read_only 时透传（转为布尔），未带时省略，由 PaaS 默认可读写。

        mount_path 为相对路径，实际挂载位置 = STORAGE_PATH + "/" + mount_path
        """
        pv_list = (state or {}).get("runtime_paas_sbx_pv", [])
        storage_path = self._env_vars.get("STORAGE_PATH", "/app/storage")
        mounts = []
        for pv in pv_list:
            if pv.get("type") == "paas-sbx-pv":
                actual_mount = storage_path.rstrip("/") + "/" + pv["mount_path"]
                mount: dict[str, Any] = {"volume_id": pv["volume_id"], "mount_path": actual_mount}
                if pv.get("read_only") is not None:
                    mount["read_only"] = bool(pv["read_only"])
                mounts.append(mount)
        return mounts or None

    def _run(self, command: str | list, timeout: int | None = None, *, state: dict | None = None) -> ExecResult:
        """在远程沙箱中执行 shell 命令。

        挂载复用的原沙箱可能已被平台 TTL / 外部销毁（记录仍 ACTIVE）：
        首次执行遇到 404（沙箱不存在）时丢弃失效沙箱引用并重建，重试一次
        （CR-A 首用失败自愈）。重建的新沙箱经 release save() 重新登记。
        """

        def _exec() -> ExecResult:
            sandbox_id = self._ensure_sandbox(state=state)
            return self.exec_command(sandbox_id, command, timeout=timeout)

        try:
            return _exec()
        except Exception as exc:  # noqa: BLE001
            if not self._is_sandbox_gone_error(exc):
                raise
            logger.warning(
                "PaaS sandbox %s 已失效（404），丢弃并重建后重试一次",
                self._sandbox_id,
                exc_info=True,
            )
            # 远端已不存在，直接置空引用（无需调 destroy）；home 目录一并失效
            self._sandbox_id = None
            self._home_dir = None
            return _exec()

    @staticmethod
    def _is_sandbox_gone_error(exc: Exception) -> bool:
        """判定异常是否为「沙箱不存在」（HTTP 404，平台 TTL/外部销毁所致）。"""
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        return status_code == 404

    def _resolve_path(self, path: str, *, state: dict | None = None) -> str:
        """将 ``$STORAGE_PATH`` 或 ``~`` 展开为沙箱内绝对路径。

        在每个公开方法入口处调用，确保后续所有操作（shell 命令和 HTTP API）
        都只看到绝对路径。
        """
        storage_path = str(self._env_vars.get("STORAGE_PATH") or "/app/storage").rstrip("/")
        resolved: str | None = None
        for prefix in ("$STORAGE_PATH", "${STORAGE_PATH}"):
            if path == prefix:
                resolved = storage_path
                break
            if path.startswith(f"{prefix}/"):
                resolved = f"{storage_path}{path[len(prefix) :]}"
                break
        if resolved is None:
            if not path.startswith("~"):
                resolved = path
            else:
                if self._home_dir is None:
                    res = self._run(["bash", "-c", "echo $HOME"], state=state)
                    self._home_dir = res.stdout.strip() or "/root"  # PaaS 沙箱默认以 root 用户运行
                resolved = self._home_dir + path[1:] if len(path) > 1 else self._home_dir

        # 敏感路径拒绝清单（.ssh / .aws / .gnupg / .env / 私钥 / 凭据库等）
        # 无条件生效：file_deny_list 开关已随统一配置收口移除，后端不再读取环境变量。
        reason = deny_reason(resolved)
        if reason:
            raise ValueError(f"拒绝访问敏感路径: {path}（{reason}）")

        return resolved

    # ---- 沙箱复用序列化 ----

    def save(self) -> dict:
        """导出 PaaS 沙箱挂载 payload（写入共享存储用）。

        CR：只保存 sandbox_id —— executor_info / construct_params 含凭据与
        连接参数，不允许写入共享存储；client 由每请求 construct_params 全新注入。
        沙箱未创建（sandbox_id 为 None，本次请求未实际用到）时导出 ``{}``，
        表示该槽位此前没有真正拉起过沙箱。

        Returns:
            dict（仅含 sandbox_id，未创建时为 ``{}``）。
        """
        if self._sandbox_id is None:
            return {}
        return {"sandbox_id": self._sandbox_id}

    def load(self, payload: dict) -> None:
        """挂载到既有 PaaS 沙箱（实例方法，就地覆盖 ``self._sandbox_id``）。

        CR：仅从 payload 取 sandbox_id；client/凭据保持本实例构造时来源
        （construct_params 注入），后续 ``_ensure_sandbox`` 跳过创建直接复用。

        Args:
            payload: 由 ``save()`` 导出的 dict。为空（``{}``）说明原沙箱之前
                没有真正拉起来过，保持 lazy（不创建沙箱），不做任何覆盖。
        """
        sandbox_id = payload.get("sandbox_id")
        if not sandbox_id:
            return
        self._sandbox_id = sandbox_id
        self._home_dir = None  # 原沙箱 home 目录未知，待首次使用时重新获取

    def kill(self) -> None:
        """销毁沙箱实例。

        调用后会将内部沙箱 ID 置为 None，以便后续操作重新创建沙箱。
        """

        if getattr(self, "_sandbox_id", None) is None:
            return

        sandbox_id = self._sandbox_id
        try:
            self.destroy_sandbox(sandbox_id)
            logger.info("PaaS Sandbox 已销毁: %s", sandbox_id)
        except Exception:  # noqa: BLE001
            logger.warning("销毁 PaaS Sandbox 失败: %s", sandbox_id, exc_info=True)
        finally:
            self._sandbox_id = None

    def close(self) -> None:
        """释放 PaaS Sandbox 远程资源。"""
        self.kill()

    # ---- 文件系统操作 ----

    @_paas_error_enhance
    def ls_info(self, path: str, *, config: RunnableConfig | None = None, state: dict | None = None) -> list[FileInfo]:
        """列出目录中的文件和目录（非递归）。"""

        path = self._resolve_path(path, state=state)
        qpath = shlex.quote(path)
        cmd = f"ls -1pA -- {qpath}"
        res = self._run(["bash", "-c", cmd], state=state)
        if res.exit_code not in (0, None):
            logger.warning("ls_info 执行失败: path=%r, stdout=%r, exit_code=%s", path, res.stdout[:200], res.exit_code)
            raise OSError(f"Cannot list directory '{path}': exit code {res.exit_code}")

        base = path.rstrip("/") if path != "/" else "/"
        results: list[FileInfo] = []
        for line in res.stdout.splitlines():
            if not line:
                continue
            is_dir = line.endswith("/")
            name = line[:-1] if is_dir else line
            full = (f"/{name}" if name else "/") if base == "/" else f"{base}/{name}"
            if is_dir and not full.endswith("/"):
                full += "/"
            results.append({"path": full, "is_dir": bool(is_dir)})

        results.sort(key=lambda x: x.get("path", ""))
        return results

    @_paas_error_enhance
    def read(
        self,
        file_path: str,
        offset: int = 0,
        limit: int = 2000,
        *,
        config: RunnableConfig | None = None,
        state: dict | None = None,
    ) -> ReadResult | str:
        """读取远端文件，返回选定片段的**原始行数据**（不带行号）。

        远端 ``awk`` **只取无行号原文分页**（``print $0``），行号由 provider
        统一在脱敏之后添加 —— 避免「远端加行号、本地再脱敏」把行号卷进检测。

        文件访问限制（``_resolve_path`` 的敏感路径拒绝）与错误语义
        （``FileNotFoundError`` / ``IndexError``）均保持抛异常，由
        ``@_paas_error_enhance`` 包装为 ``PaasSandboxError``；只有空文件提示
        仍是 ``str`` 返回型诊断（与历史一致）。

        尾部换行处理：``awk print`` 的每一行输出都以 ``"\\n"`` 结尾，故
        stdout 末尾的**单个**换行是「行终止符」而非「多出来的一行」，
        精确剥离一个即可；不使用 ``splitlines()``（会丢掉片段末尾的空行，
        破坏 ``"\\n".join(lines)`` 的无损还原），也不用 ``rstrip``（会吞掉
        文件本身末尾的多个空行）。
        """

        file_path = self._resolve_path(file_path, state=state)
        qfile = shlex.quote(file_path)

        # 1) 存在性检查
        exists = self._run(f"test -f {qfile}", state=state)
        if exists.exit_code not in (0, None):
            raise FileNotFoundError(f"File '{file_path}' not found")

        # 2) 行数检查（awk END{print NR} 正确计算无尾换行文件的行数，wc -l 不行）
        wc = self._run(f"awk 'END{{print NR}}' {qfile}", state=state)
        try:
            total_lines = int(wc.stdout.strip() or "0")
        except ValueError:
            total_lines = 0

        if total_lines == 0:
            return check_empty_content("") or ""

        if offset >= total_lines:
            raise IndexError(f"Line offset {offset} exceeds file length ({total_lines} lines)")

        # 3) 取无行号原文分页（offset 为 0-indexed）
        start_line = int(offset) + 1
        end_exclusive = start_line + int(limit)
        awk_prog = "NR>=start && NR<end { print $0 }"
        cmd = f"awk -v start={start_line} -v end={end_exclusive} '{awk_prog}' {qfile}"
        out = self._run(cmd, state=state)

        raw = out.stdout
        if raw.endswith("\n"):
            raw = raw[:-1]
        return ReadResult(lines=raw.split("\n"), start_line=start_line)

    @_paas_error_enhance
    def write(
        self, file_path: str, content: str, *, config: RunnableConfig | None = None, state: dict | None = None
    ) -> WriteResult:
        """创建新文件并写入内容。"""

        file_path = self._resolve_path(file_path, state=state)
        qfile = shlex.quote(file_path)

        # 文件检查与父目录准备共用一次命令提交；17 表示目标已存在。
        dirname = os.path.dirname(file_path) or "."
        prepared = self._run(
            ["bash", "-c", f"if test -e {qfile}; then exit 17; fi; mkdir -p {shlex.quote(dirname)}"], state=state
        )
        if prepared.exit_code == 17:
            raise FileExistsError(
                f"Cannot write to {file_path} because it already exists. "
                "Read and then make an edit, or write to a new path."
            )
        if prepared.exit_code != 0:
            raise OSError(
                f"Cannot prepare parent directory for {file_path}: "
                f"exit_code={prepared.exit_code}, stderr={prepared.stderr}"
            )
        sandbox_id = self._ensure_sandbox(state=state)

        # 通过文件上传 API 写入
        file_bytes = content.encode("utf-8")
        if not file_bytes:
            raise ValueError("Cannot write empty content. Provide non-empty content or use execute to create the file.")
        self.upload_file(sandbox_id, file_path, file_bytes)

        return WriteResult(path=file_path, files_update=None)

    @_paas_error_enhance
    def edit(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
        *,
        config: RunnableConfig | None = None,
        state: dict | None = None,
    ) -> EditResult:
        """通过替换字符串编辑文件。"""

        file_path = self._resolve_path(file_path, state=state)
        # 1) 通过 shell 读取文件内容（兼容中文路径，download_file API 对非 ASCII 路径不稳定）
        qfile = shlex.quote(file_path)
        cat = self._run(f"cat {qfile}", state=state)
        if cat.exit_code not in (0, None):
            raise FileNotFoundError(f"File '{file_path}' not found")
        content = cat.stdout

        # 2) 执行字符串替换（失败时抛出 ValueError，由 @_paas_error_enhance 转为 PaasSandboxError）
        new_content, occurrences = perform_string_replacement(content, old_string, new_string, replace_all)

        # 3) 写回文件（先删后传，使用 shell 命令删除而非不存在的网关 API）
        sandbox_id = self._ensure_sandbox(state=state)
        self._run(f"rm -f {qfile}", state=state)
        self.upload_file(sandbox_id, file_path, new_content.encode("utf-8"))

        return EditResult(path=file_path, files_update=None, occurrences=int(occurrences))

    @_paas_error_enhance
    def grep_raw(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        config: RunnableConfig | None = None,
        state: dict | None = None,
    ) -> list[GrepMatch] | str:
        """在文件中搜索正则表达式模式（远程执行）。"""

        re.compile(pattern)
        # 正则编译异常 re.error 由 @_paas_error_enhance 转为 PaasSandboxError

        base_path = self._resolve_path(path, state=state) if path else "/"
        qpattern = shlex.quote(pattern)
        qbase = shlex.quote(base_path)

        parts = [
            "grep",
            "-RInE",
            "--binary-files=without-match",
        ]
        if glob:
            parts.append(f"--include={shlex.quote(glob)}")

        cmd = " ".join(parts) + f" -- {qpattern} {qbase}"
        res = self._run(cmd, state=state)
        if res.exit_code not in (0, 1, None):
            return []

        matches: list[GrepMatch] = []
        for line in res.stdout.splitlines():
            # 期望格式：path:line:text
            if not line or ":" not in line:
                continue
            first, rest = line.split(":", 1)
            if ":" not in rest:
                continue
            line_num_str, text = rest.split(":", 1)
            try:
                line_num = int(line_num_str)
            except ValueError:
                continue
            matches.append({"path": first, "line": line_num, "text": text.lstrip()})

        return matches

    @_paas_error_enhance
    def glob_info(
        self, pattern: str, path: str = "/", *, config: RunnableConfig | None = None, state: dict | None = None
    ) -> list[FileInfo]:
        """查找匹配 glob 模式的文件（远程执行）。"""

        base = self._resolve_path(path, state=state) if path else "/"
        qbase = shlex.quote(base)

        p = pattern.lstrip("/")

        # 简单实现：优先使用 -name；若包含目录分隔符则使用 -path。
        if "/" not in p and "**" not in p:
            qname = shlex.quote(p)
            cmd = f"find {qbase} -type f -name {qname}"
        else:
            base_prefix = base.rstrip("/") if base != "/" else "/"
            # 在任意深度匹配该 pattern
            qpathpat = shlex.quote(f"{base_prefix}/{p}")
            cmd = f"find {qbase} -type f -path {qpathpat}"

        res = self._run(cmd, state=state)
        if res.exit_code not in (0, None):
            return []

        results: list[FileInfo] = []
        for line in res.stdout.splitlines():
            if not line:
                continue
            results.append({"path": line, "is_dir": False})

        results.sort(key=lambda x: x.get("path", ""))
        return results

    @_paas_error_enhance
    def upload_files(self, files: list[tuple[str, bytes]], *, state: dict | None = None) -> list[FileUploadResponse]:
        """上传多个文件到沙箱文件系统。"""

        sandbox_id = self._ensure_sandbox(state=state)
        responses: list[FileUploadResponse] = []

        for path, content in files:
            try:
                resolved = self._resolve_path(path, state=state)
                self.upload_file(sandbox_id, resolved, content)
                responses.append({"path": path, "error": None})
            except Exception as e:  # noqa: BLE001
                responses.append({"path": path, "error": str(e)})

        return responses

    @_paas_error_enhance
    def download_files(self, paths: list[str], *, state: dict | None = None) -> list[FileDownloadResponse]:
        """从沙箱文件系统下载多个文件。"""

        sandbox_id = self._ensure_sandbox(state=state)
        responses: list[FileDownloadResponse] = []

        for path in paths:
            try:
                resolved = self._resolve_path(path, state=state)
                content_bytes = self.download_file(sandbox_id, resolved)
                responses.append({"path": path, "content": content_bytes, "error": None})
            except Exception as e:  # noqa: BLE001
                error_msg = "file_not_found" if "404" in str(e) else str(e)
                responses.append({"path": path, "content": None, "error": error_msg})

        return responses

    @_paas_error_enhance
    def execute(
        self,
        command: str,
        timeout: int = 120,
        max_output_size: int = 100000,
        *,
        config: RunnableConfig | None = None,
        state: dict | None = None,
    ) -> ExecuteResult:
        """在沙箱中执行 shell 命令。"""

        res: ExecResult = self._run(["bash", "-c", command], timeout=int(timeout), state=state)
        logger.info(
            f"[credential] PaasSandboxBackend.execute: "
            f"app_code={self._app_code!r}, "
            f"bk_username={self._bk_username!r}, command={command[:80]!r}"
        )

        output = res.stdout
        if res.stderr:
            output = f"{output}\n{res.stderr}" if output else res.stderr

        if not output:
            logger.warning("命令执行返回空输出: command=%r, exit_code=%s", command[:200], res.exit_code)

        truncated = False
        if len(output) > max_output_size:
            output = output[:max_output_size]
            truncated = True

        return ExecuteResult(
            output=output, exit_code=res.exit_code, truncated=truncated, stdout=res.stdout, stderr=res.stderr
        )

    async def aexecute(
        self,
        command: str,
        timeout: int = 120,
        max_output_size: int = 100000,
        *,
        config: RunnableConfig | None = None,
        state: dict | None = None,
    ) -> ExecuteResult:
        """异步执行 shell 命令。"""

        return await asyncio.to_thread(self.execute, command, timeout, max_output_size, state=state, config=config)