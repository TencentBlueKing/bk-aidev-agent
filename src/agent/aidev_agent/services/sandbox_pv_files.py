# -*- coding: utf-8 -*-
"""会话沙箱 PersistentVolume 文件业务层。

三大调用场景共享同一份实现：
1. bk-aidev 平台调试页：Django Service 层薄适配后调用（凭证 = 平台自身）
2. SDK 前端应用：`aidev_bkplugin` View 层调用（凭证 = Agent 应用自身）
3. Agent 运行时：如轮次产物识别节点直接调用（凭证 = executor_info）

Service 层职责：
- 通过 `ResourceManager` 反查 `session_code → volume_id`
- 通过 `ResourceManager` 构造 PaaS Sandbox Client
- 6 个业务方法（upload/list/delete/stat/preview/get_download_url）
- Fork 复制会话 PV（clone_volume / discard_volume）
- `list_files` 内部分页拉全量 + `time.sleep` 超频保护 + 过滤目录
- PaaS HTTP 错误 → SDK 侧业务异常映射
"""

from __future__ import annotations

import hashlib
import json
import logging
import posixpath
import re
import shlex
import threading
import time
from collections.abc import Mapping
from contextvars import copy_context
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import NotRequired, Optional, TypedDict
from urllib.parse import quote, urlencode
from uuid import uuid4

from bkapi_client_core.exceptions import HTTPResponseError
from requests import HTTPError as RequestsHTTPError

from aidev_agent.core.tools.runtime_tools.paas_backend import PaasSandboxBackend
from aidev_agent.packages.resource_manager.registry import ResourceManagerProtocol
from aidev_agent.utils.file_reference import (
    clear_image_content_url,
    image_content_url,
    image_session_file_path,
    session_file_identity,  # noqa: F401 - 兼容旧模块导入路径
    set_image_content_url,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 业务异常
# ---------------------------------------------------------------------------
# 按语义分层：调用方可 catch `SandboxFileError` 基类做统一处理，也可按子类做细分。
# Service 层不做 HTTP 状态映射（那是各自 Web 层的职责）。


class SandboxFileError(Exception):
    """会话沙箱 PV 文件操作基类异常。"""


class SandboxFileNotFoundError(SandboxFileError):
    """PV / 文件不存在。"""


class SandboxVolumeNotFoundError(SandboxFileNotFoundError):
    """session 未初始化 sandbox_pv_id。

    与「文件不存在」分开：删除这类幂等语义只能吞后者，吞掉本异常会把「会话根本没有 PV」
    当成删除成功。仍继承 SandboxFileNotFoundError，HTTP 侧的 404 映射和 ensure_volume
    的「没有就建」分支保持原样。
    """


class SandboxFileInvalidRequestError(SandboxFileError):
    """PaaS 侧拒绝的请求（文件类型不支持、体积过大等）。"""


class SandboxFileInvalidArgumentError(SandboxFileError):
    """PaaS 侧因参数问题拒绝执行的操作。"""


class SandboxFileServerError(SandboxFileError):
    """PaaS / 沙箱服务端错误，或未识别的失败。"""


class SandboxQuotaExceededError(SandboxFileServerError):
    """应用存活沙箱数已达 PaaS 上限，稍后重试。

    继承 SandboxFileServerError：只认基类的调用方映射不变，需要区分的调用方再单独 catch。
    """


class SandboxFilesTooManyError(SandboxFileInvalidRequestError):
    """会话 PV 总大小超过复制上限。"""


# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

# list_files 分页与超频保护
PV_LIST_PAGE_SIZE = 500  # PaaS 上限
PV_LIST_MAX_PAGES = 20  # 保护上限（20 * 500 = 1w 文件）
PV_LIST_PAGE_SLEEP_SECONDS = 0.5  # 翻页前预防性等待，避免打爆 PaaS apigw
SESSION_VOLUME_PATH = "$STORAGE_PATH/session"
SESSION_FILES_DIR = "files"
TEMP_UPLOAD_VOLUME_MOUNT_PATH = "/app/.storage/session"
# 临时上传 sandbox 的 PaaS 存活时长，同时作为进程内复用缓存的过期阈值：
# 复用期内不再建/销毁，到期由 PaaS 自动回收；临界点若命中已回收 sandbox，由 fallback 重建兜底
# PaaS sandbox ttl_seconds 上限为 30 分钟（1800s）
TEMP_UPLOAD_SANDBOX_TTL_SECONDS = 1800
# Fork 上限单位为 MiB；不随 coreutils 对目录 apparent-size 的版本差异变化。
FORK_MAX_BYTES = 300 * 1024 * 1024
FORK_SRC_MOUNT_PATH = "/app/.storage/fork-src"
FORK_DST_MOUNT_PATH = "/app/.storage/fork-dst"
# 成功路径采用异步销毁临时沙箱，缩短 TTL 以加快异常退出时的配额自动回收
FORK_SANDBOX_TTL_SECONDS = 180
_FORK_COPY_DONE_MARKER = "AIDEV_FORK_COPY_DONE"
_FORK_COPY_TOO_LARGE_MARKER = "AIDEV_FORK_COPY_TOO_LARGE"
_FORK_SRC_BYTES_PREFIX = "AIDEV_FORK_SRC_BYTES="
_FORK_HELPER = Path(__file__).with_name("sandbox_pv_fork.py").read_text(encoding="utf-8")


def _fork_helper_command(mode: str, max_bytes: int) -> str:
    return f"python3 -c {shlex.quote(_FORK_HELPER)} {mode} {int(max_bytes)} {shlex.quote(FORK_SRC_MOUNT_PATH)}"


def _fork_size_script(max_bytes: int = FORK_MAX_BYTES) -> str:
    """仅扫描源卷，用于复制前/后大小校验。"""
    return _fork_helper_command("size", max_bytes)


def _fork_copy_script(max_bytes: int = FORK_MAX_BYTES) -> str:
    """复制前复核 + 流式 tar 预算 + 复制后复核；任一步失败都不发布完成标记。"""
    check = _fork_size_script(max_bytes)
    return (
        "set -o pipefail\n"
        f"{check} || exit $?\n"
        f'if tar -C "{FORK_SRC_MOUNT_PATH}" --numeric-owner -cf - . '
        f"| {_fork_helper_command('copy', max_bytes)} "
        f'| tar -C "{FORK_DST_MOUNT_PATH}" --numeric-owner -xpof - ; then\n'
        f"  {check} && echo {_FORK_COPY_DONE_MARKER}\n"
        "else\n"
        "  status=$?\n"
        # tar 检测到读取中变化时也复核大小，将超限映射为明确的业务错误。
        f"  {check}\n"
        "  exit $status\n"
        "fi\n"
    )


FORK_COPY_SCRIPT = _fork_copy_script()
# 前端 <img> / 视觉模型共用的临时 download_url 有效期
IMAGE_DOWNLOAD_URL_EXPIRES_IN = 3600
# 会话 PV 上传限制：平台与 SDK 插件 HTTP 入口共用，只在此维护一份。
MAX_SESSION_UPLOAD_FILES = 9
MAX_SESSION_UPLOAD_FILE_SIZE = int(20 * 1024 * 1024)
# 允许的图片后缀与其 MIME 只维护这一份：上传校验、read_image 入参校验和缺失 MIME 的推断
# 都从这里取。拆成两份的话，新增一种图片格式漏改一处，就会出现「能上传但装配链不认它是图片」。
SESSION_UPLOAD_IMAGE_MIME_TYPES = {
    ".gif": "image/gif",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
SESSION_UPLOAD_IMAGE_EXTENSIONS = frozenset(SESSION_UPLOAD_IMAGE_MIME_TYPES)
SESSION_UPLOAD_FILE_EXTENSIONS = (
    frozenset(
        {
            ".bash",
            ".c",
            ".conf",
            ".cpp",
            ".cs",
            ".css",
            ".csv",
            ".doc",
            ".docx",
            ".epub",
            ".go",
            ".h",
            ".hpp",
            ".html",
            ".ini",
            ".java",
            ".js",
            ".json",
            ".jsx",
            ".kt",
            ".log",
            ".md",
            ".mobi",
            ".pdf",
            ".php",
            ".ppt",
            ".pptx",
            ".py",
            ".rb",
            ".rs",
            ".rst",
            ".scss",
            ".sh",
            ".sql",
            ".swift",
            ".toml",
            ".ts",
            ".tsx",
            ".txt",
            ".vue",
            ".xls",
            ".xlsx",
            ".xml",
            ".yaml",
            ".yml",
        }
    )
    | SESSION_UPLOAD_IMAGE_EXTENSIONS
)
# PaaS download_url 等接口解码后校验 path：空格、`&`、括号等会 VALIDATION_ERROR。
# 只改落盘文件名，展示仍用原始 name。
# 正则保留 \w（含 Unicode 字母，如中文已验证通过）与 . - ，只把空格、`&`、括号等 ASCII 标点替换为 `_`；
# PaaS 接受 Unicode 字母（中文已验证），仅拒绝字典/路径中的非法字符，故中文文件名原样保留。
_UNSAFE_FILE_NAME_RE = re.compile(r"[^\w.\-]+", flags=re.UNICODE)
_REPEAT_UNDERSCORE_RE = re.compile(r"_+")

# PaaS 沙箱文件接口错误码 → 语义分组
PV_PAAS_ERROR_NOT_FOUND_CODES = frozenset({"AGENT_SANDBOX_FILE_NOT_FOUND", "VOLUME_NOT_FOUND"})
PV_PAAS_ERROR_NOT_PREVIEWABLE_CODES = frozenset({"AGENT_SANDBOX_FILE_NOT_PREVIEWABLE"})
PV_PAAS_ERROR_TOO_LARGE_CODES = frozenset({"AGENT_SANDBOX_FILE_TOO_LARGE"})
PV_PAAS_ERROR_INVALID_ARG_CODES = frozenset({"AGENT_SANDBOX_FILE_OPERATION_FAILED"})
PV_PAAS_ERROR_QUOTA_CODES = frozenset({"AGENT_SANDBOX_ACTIVE_COUNT_LIMIT_EXCEEDED"})
# 复用上传沙箱被回收：只认 404 / 容器不存在，不认 FILE_TOO_LARGE 等业务错误
PV_PAAS_SANDBOX_GONE_CODES = frozenset({"AGENT_SANDBOX_NOT_FOUND", "SANDBOX_NOT_FOUND"})


# ---------------------------------------------------------------------------
# 进程内复用缓存（sandbox 容器）
# ---------------------------------------------------------------------------
# sandbox 容器按 app_code + session_code + volume_id 缓存 sandbox_id，复用期内不再 create/destroy。
# 凭证（client）每次请求新建，只复用 PaaS 侧的 sandbox 容器，避免缓存过期凭证。
#
# 仅做「进程内」复用：Agent SaaS 不假设存在 Redis 等跨进程共享协调组件，多 worker / 多 pod 下
# 无法保证复用，跨进程复用需引入平台数据库原子注册等额外复杂度、收益有限，故不做。
_UPLOAD_SANDBOX_CACHE: dict[tuple[str, str, str], tuple[str, float]] = {}
_UPLOAD_SANDBOX_CACHE_LOCK = threading.Lock()
# 进程内会话锁：串行化同一进程内的 sandbox exec/upload，避免单容器并发冲突。
# 锁随缓存条目失效一并清理（见 _get_cached_upload_sandbox / _invalidate_cached_upload_sandbox），
# 避免长生命周期进程下随会话数持续累积。
_UPLOAD_SESSION_LOCKS: dict[str, threading.Lock] = {}
_UPLOAD_SESSION_LOCKS_LOCK = threading.Lock()


def _get_session_op_lock(session_code: str) -> threading.Lock:
    """获取进程内会话操作锁（懒创建）。"""
    with _UPLOAD_SESSION_LOCKS_LOCK:
        lock = _UPLOAD_SESSION_LOCKS.get(session_code)
        if lock is None:
            lock = threading.Lock()
            _UPLOAD_SESSION_LOCKS[session_code] = lock
        return lock


def _get_cached_upload_sandbox(app_code: str, session_code: str, volume_id: str) -> str:
    """返回未过期的缓存 sandbox_id，无则空串。"""
    cache_key = (app_code, session_code, volume_id)
    with _UPLOAD_SANDBOX_CACHE_LOCK:
        entry = _UPLOAD_SANDBOX_CACHE.get(cache_key)
        if not entry:
            return ""
        sandbox_id, created_at = entry
        if time.monotonic() - created_at >= TEMP_UPLOAD_SANDBOX_TTL_SECONDS:
            _UPLOAD_SANDBOX_CACHE.pop(cache_key, None)
            # 缓存已过期，对应会话锁一并清理，避免锁对象持续累积
            with _UPLOAD_SESSION_LOCKS_LOCK:
                _UPLOAD_SESSION_LOCKS.pop(session_code, None)
            return ""
        return sandbox_id


def _set_cached_upload_sandbox(
    app_code: str,
    session_code: str,
    volume_id: str,
    sandbox_id: str,
    created_at: float | None = None,
) -> None:
    cache_key = (app_code, session_code, volume_id)
    with _UPLOAD_SANDBOX_CACHE_LOCK:
        if created_at is None:
            existing = _UPLOAD_SANDBOX_CACHE.get(cache_key)
            if existing and existing[0] == sandbox_id:
                return
            created_at = time.monotonic()
        _UPLOAD_SANDBOX_CACHE[cache_key] = (sandbox_id, created_at)


def _invalidate_cached_upload_sandbox(app_code: str, session_code: str, volume_id: str) -> None:
    cache_key = (app_code, session_code, volume_id)
    with _UPLOAD_SANDBOX_CACHE_LOCK:
        _UPLOAD_SANDBOX_CACHE.pop(cache_key, None)
    # 显式失效时一并清理会话锁，避免锁对象持续累积
    with _UPLOAD_SESSION_LOCKS_LOCK:
        _UPLOAD_SESSION_LOCKS.pop(session_code, None)


class SandboxUploadFile(TypedDict):
    """上传到会话 PV 的文件。"""

    name: str
    content: bytes
    mime_type: NotRequired[str]


def encode_paas_query_params(params: dict) -> str:
    """把 query 编成 RFC 3986 形式，空格为 `%20` 而不是 form 的 `+`。

    bkapi / requests 默认 `quote_plus`，PaaS agent-sandbox 的 path 校验不认 `+`。
    预编码成字符串再传给 client，避免 dict params 被二次 `quote_plus`。
    """
    return urlencode(params, doseq=True, safe="", quote_via=quote)


def _invalid_path(raw: str | None, reason: str) -> SandboxFileInvalidArgumentError:
    """非法路径异常：带上拒绝原因和原始入参，装配期排障和 HTTP 400 都要能直接定位。

    用 repr 而不是裸拼，控制字符和首尾空白才看得见，也不会把原样字节写进日志。
    """
    return SandboxFileInvalidArgumentError(f"invalid path（{reason}）: {raw!r}")


def normalize_session_pv_path(path: str | None, *, required: bool = True) -> str:
    """清洗会话 PV 相对路径：去空白、剥卷前缀、拒绝绝对路径 / `..` / 控制字符。"""
    normalized = (path or "").strip().replace("\\", "/")
    if required and not normalized:
        raise SandboxFileInvalidArgumentError("path is required")
    if not normalized:
        return ""

    mount_prefix = f"{SESSION_VOLUME_PATH}/"
    if normalized.startswith(mount_prefix):
        normalized = normalized[len(mount_prefix) :]
        if normalized.startswith(("/", "$")):
            raise _invalid_path(path, "不允许绝对路径")
    elif normalized.startswith(("/", "$")):
        raise _invalid_path(path, "不属于会话 PV")
    if any(ord(char) < 32 for char in normalized):
        raise _invalid_path(path, "含控制字符")
    if ".." in normalized.split("/"):
        raise _invalid_path(path, "包含 ..")

    # 只剩卷前缀（normalized 已被剥空）时 normpath 得到 "."，与下面的空值分支一起兜住
    normalized = posixpath.normpath(normalized)
    if normalized.startswith("/") or ".." in normalized.split("/"):
        raise _invalid_path(path, "不允许绝对路径")
    if normalized in {"", "."}:
        if required:
            raise _invalid_path(path, "归一化后为空")
        return ""
    return normalized


def session_file_relpath(item: dict) -> str:
    """会话文件归一化后的 PV 相对路径；身份缺失或路径非法时返回空串。

    展示侧（匹配历史 binary、批量签发图片 URL）按「非法即当作没有」处理，历史脏数据不该
    中断整轮对话；装配期要 fail-fast 的路径仍直接用 normalize_session_pv_path。
    两侧必须用同一套归一规则，否则同一个文件的不同写法会被当成两个文件。
    """
    try:
        return normalize_session_pv_path(image_session_file_path(item), required=False)
    except SandboxFileInvalidArgumentError:
        return ""


def _validate_upload_count(files) -> None:
    """数量护栏。read() 前后各校验一次，两处必须同规则。"""
    if not files:
        raise SandboxFileInvalidArgumentError("上传文件不能为空")
    if len(files) > MAX_SESSION_UPLOAD_FILES:
        raise SandboxFileInvalidArgumentError(f"单次上传文件不能超过 {MAX_SESSION_UPLOAD_FILES} 个")


def _validate_upload_size(name: str, size: int) -> None:
    """单文件大小护栏。read() 前取 UploadedFile.size，read() 后取实际字节数。"""
    if size > MAX_SESSION_UPLOAD_FILE_SIZE:
        raise SandboxFileInvalidArgumentError(f"文件 {name} 超过单文件大小限制 {MAX_SESSION_UPLOAD_FILE_SIZE} 字节")


def validate_session_upload_stats(files) -> None:
    """read() 前按数量和 UploadedFile.size 做内存护栏。平台与插件 HTTP 入口共用。"""
    _validate_upload_count(files)
    for upload_file in files:
        _validate_upload_size(getattr(upload_file, "name", "") or "", getattr(upload_file, "size", 0) or 0)


def validate_session_upload_files(files: list[SandboxUploadFile]) -> None:
    """校验上传数量、扩展名和单文件大小。HTTP 入口与 Service 共用。"""
    _validate_upload_count(files)
    for upload_file in files:
        name = str(upload_file.get("name") or "")
        extension = PurePosixPath(name.replace("\\", "/")).suffix.lower()
        if extension not in SESSION_UPLOAD_FILE_EXTENSIONS:
            raise SandboxFileInvalidArgumentError(f"文件类型 {extension or '无扩展名'} 不支持")
        _validate_upload_size(name, len(upload_file.get("content") or b""))


def image_mime_type(item: dict, path: str) -> str | None:
    """获取图片 MIME；兼容历史字段，缺失时按已允许的图片后缀推断。"""
    mime_type = str(
        item.get("mime_type") or item.get("mimeType") or item.get("mime") or item.get("content_type") or ""
    ).strip()
    if mime_type:
        return mime_type.lower() if mime_type.lower().startswith("image/") else None
    return SESSION_UPLOAD_IMAGE_MIME_TYPES.get(PurePosixPath(path).suffix.lower())


def iter_user_image_binaries(content):
    """找出用户消息里带 PV 路径的图片内容项，产出 ``(item, 归一化相对路径)``。

    兼容展示用 ``binary``、顶层 URL 和嵌套 ``image_url.url`` 三种形态。路径在这里算一次
    就随 item 带出去，调用方不必再解析一遍身份；产出即代表这条图片有合法可用的 PV 路径，
    身份缺失和路径非法的脏数据在这里就被滤掉，下游不用再判一次。
    """
    if not isinstance(content, list):
        return
    for item in content:
        if not isinstance(item, dict) or item.get("type") not in {"binary", "image", "image_url"}:
            continue
        path = session_file_relpath(item)
        if path and image_mime_type(item, path):
            yield item, path


def iter_user_images_missing_url(payload: dict):
    """找出用户消息里缺展示 URL 的图片内容项。"""
    if payload.get("role") != "user":
        return
    for item, _ in iter_user_image_binaries(payload.get("content")):
        if not image_content_url(item):
            yield item


def fill_user_image_urls(
    file_service: "SandboxPvFileService",
    payload: dict,
    *,
    only_missing: bool = True,
    url_cache: dict[tuple[str, str], str] | None = None,
    session_code: str = "",
    clear_on_failure: bool = False,
) -> None:
    """给用户图片内容项签发 / 刷新 download_url。

    ``only_missing=True``：写消息时只补缺 URL。
    ``only_missing=False``：读历史或组模型输入时强制刷新，按归一化 path 去重，并把历史
    记录里大小写不一或缺失的图片 MIME 归一到 ``mime_type``。
    ``clear_on_failure``：签发失败时去掉旧 URL，避免把过期链接送给模型。

    ``url_cache`` 只存签发成功的 URL，可以跨多个消费方复用，key 是 ``(session_code, path)``：
    签出来的 URL 是会话私有的，只按 path 做 key 会让共享同一缓存的不同会话互相取到对方的
    文件链接。失败不进这个缓存，只在本次调用内去重：同一轮里组模型输入和组快照都会遍历
    历史，把失败写进共享缓存会让一次瞬时失败连累后面的消费方，令其拿不到本可重签成功的 URL。
    """
    if payload.get("role") != "user":
        return
    session_code = session_code or payload.get("session_code") or ""
    if not session_code:
        return
    cache = url_cache if url_cache is not None else {}
    failed: set[str] = set()
    for item, path in iter_user_image_binaries(payload.get("content")):
        # mime_type 只在读路径归一，供前端按统一字段取；写消息只补 URL，不改调用方要落库的 payload。
        if not only_missing and (mime_type := image_mime_type(item, path)):
            item["mime_type"] = mime_type
        if only_missing and image_content_url(item):
            continue
        cached = cache.get((session_code, path))
        if cached:
            set_image_content_url(item, cached)
            continue
        if path not in failed:
            try:
                url_data = file_service.get_download_url(
                    session_code=session_code,
                    path=path,
                    expires_in=IMAGE_DOWNLOAD_URL_EXPIRES_IN,
                )
            except SandboxFileError:
                logger.exception("签发用户图片 URL 失败: session=%s path=%s", session_code, path)
            else:
                url = url_data.get("download_url") or ""
                if url:
                    cache[(session_code, path)] = url
                    set_image_content_url(item, url)
                    continue
            failed.add(path)
        if clear_on_failure:
            clear_image_content_url(item)


_PV_IMAGE_PATH_PREFIXES = (f"{TEMP_UPLOAD_VOLUME_MOUNT_PATH}/", f"{SESSION_VOLUME_PATH}/", "${STORAGE_PATH}/session/")
# file://<运行时>/ 前缀：运行时名可为空（file:///…），其后的斜杠数量不限。
_FILE_URI_PREFIX_RE = re.compile(r"file://[^/]*/+")
# 匹配 Markdown 图片语法 ``![alt](目标)``，目标允许一层括号配对（如 a(1).png）。
# 是否为会话 PV 图片由 ``_signable_markdown_pv_image_path`` 判定，正文里的普通路径不改写。
_MARKDOWN_PV_IMAGE_RE = re.compile(r"(!\[[^\]\n]*\]\()((?:[^()\s]|\([^()\s]*\))+)\)")


def _signable_markdown_pv_image_path(match: re.Match[str]) -> str:
    """Markdown 图片语法匹配项对应的可签发 PV 相对路径；非会话 PV 图片、路径非法或非图片后缀时返回空串。

    目标可写成挂载路径，也可写成 ``file://<运行时>/…``：剥掉运行时前缀后统一归一为挂载路径形式。
    只签发图片后缀：分享页匿名读取时，图片语法里引用的任意 PV 文件都不应拿到下载链接。
    """
    target = match.group(2)
    if file_uri := _FILE_URI_PREFIX_RE.match(target):
        rest = target[file_uri.end() :]
        target = rest if rest.startswith("$") else f"/{rest}"
    prefix = next((p for p in _PV_IMAGE_PATH_PREFIXES if target.startswith(p)), None)
    if prefix is None:
        return ""
    try:
        path = normalize_session_pv_path(target[len(prefix) :], required=True)
    except SandboxFileInvalidArgumentError:
        return ""
    return path if image_mime_type({}, path) is not None else ""


def has_markdown_pv_image(text: str) -> bool:
    """文本是否含可签发的 Markdown 会话 PV 图片语法；调用方据此决定要不要构建签发服务。

    与 ``fill_markdown_pv_image_urls`` 共用 ``_signable_markdown_pv_image_path``，纯外链或非图片 PV 文件不付出构建成本。
    """
    return any(_signable_markdown_pv_image_path(match) for match in _MARKDOWN_PV_IMAGE_RE.finditer(text))


def fill_markdown_pv_image_urls(
    file_service: "SandboxPvFileService | None",
    text: str,
    *,
    url_cache: dict[tuple[str, str], str] | None = None,
    session_code: str = "",
) -> str:
    """把 Markdown 图片中的会话 PV 路径替换为签发的 download_url，只供快照副本使用。

    download_url 有时效，只写进快照副本；账本与 DB 仍保存 PV 路径。签发失败或路径非法时保留原文，
    不让单张图片失败影响整段消息。缓存 key 与 ``fill_user_image_urls`` 共用 ``(session_code, path)``。
    """
    if file_service is None or not session_code or "![" not in text:
        return text
    cache = url_cache if url_cache is not None else {}
    failed: set[str] = set()

    def _sign(match: re.Match[str]) -> str:
        path = _signable_markdown_pv_image_path(match)
        if not path:
            return match.group(0)
        url = cache.get((session_code, path))
        if not url and path not in failed:
            try:
                url_data = file_service.get_download_url(
                    session_code=session_code,
                    path=path,
                    expires_in=IMAGE_DOWNLOAD_URL_EXPIRES_IN,
                )
            except Exception:  # 单张签发失败（含网络、解析异常）只降级为原文，不打断历史、分享页或 SSE 首帧
                logger.exception("签发 Markdown 图片 URL 失败: session=%s path=%s", session_code, path)
                url_data = {}
            url = url_data.get("download_url") or ""
            if url:
                cache[(session_code, path)] = url
            else:
                failed.add(path)
        return f"{match.group(1)}{url})" if url else match.group(0)

    return _MARKDOWN_PV_IMAGE_RE.sub(_sign, text)


def third_party_session_volume_name(
    tenant_id: str, app_code: str, agent_code: str, username: str, *, purpose: str = "serving"
) -> str:
    """与 Channel Gateway 一致的第三方框架用户级 session PV 确定性卷名。"""
    scope = [tenant_id, app_code, agent_code, username]
    if purpose == "debug":
        scope.append(purpose)
    return f"session-{hashlib.sha256(json.dumps(scope).encode()).hexdigest()[:40]}"


def normalize_shared_session_prefix(path_prefix: str | None) -> str:
    """校验共享用户 session PV 的会话目录前缀：必须为非空单段会话标识。"""
    if not isinstance(path_prefix, str):
        raise SandboxFileInvalidArgumentError("共享会话 PV 模式要求非空会话目录前缀")
    raw = path_prefix.strip()
    if not raw or raw != path_prefix:
        raise _invalid_path(path_prefix, "共享会话 PV 前缀不能为空或包含首尾空白")
    if any(ch.isspace() for ch in raw) or "/" in raw or "\\" in raw:
        raise _invalid_path(path_prefix, "共享会话 PV 前缀必须为单段会话标识")
    normalized = normalize_session_pv_path(raw, required=True)
    if "/" in normalized or normalized in {"", ".", ".."}:
        raise _invalid_path(path_prefix, "共享会话 PV 前缀必须为单段会话标识")
    return normalized


class SandboxPvFileService:
    """会话沙箱 PV 文件业务层。

    :param resource_manager: 资源管理器实例，需实现 `retrieve_chat_session` / `get_paas_sbx_client`
    :param executor_info: 传给 `get_paas_sbx_client` 的凭证信息，键：
        - app_code / app_secret：应用凭证（首选）
        - executor：用户名，用于 X-Bkapi-Authorization
        - access_token：可选
    :param path_prefix: 可选卷内目录前缀（三方共享用户 session PV 传 session_code；原生留空）
    :param volume_name: 可选确定性卷名（三方共享用户 session PV 传确定性卷名，幂等按名解析/创建）
    """

    def __init__(
        self,
        resource_manager: ResourceManagerProtocol,
        executor_info: dict,
        *,
        path_prefix: str = "",
        volume_name: str = "",
    ) -> None:
        self._rm = resource_manager
        self._executor_info = executor_info
        self._volume_id_cache: dict[str, str] = {}
        self._volume_name = (volume_name or "").strip()
        if self._volume_name:
            self._path_prefix = normalize_shared_session_prefix(path_prefix)
        else:
            self._path_prefix = normalize_session_pv_path(path_prefix, required=False)

    def _to_volume_path(self, path: str | None, *, required: bool = True) -> str:
        rel = normalize_session_pv_path(path, required=required)
        if rel.startswith("/"):
            raise _invalid_path(path, "不允许绝对路径")
        if not self._path_prefix:
            return rel
        joined = posixpath.join(self._path_prefix, rel) if rel else self._path_prefix
        if joined != self._path_prefix and not joined.startswith(f"{self._path_prefix}/"):
            raise _invalid_path(path, "路径越界")
        return joined

    def _strip_path_prefix(self, raw_path: str) -> str | None:
        normalized = (raw_path or "").strip().lstrip("/")
        if not self._path_prefix:
            return normalized
        prefix = f"{self._path_prefix}/"
        if not normalized.startswith(prefix):
            return None
        return normalized[len(prefix) :]

    def _find_volume_by_name(self, client, app_code: str) -> str:
        if not self._volume_name:
            return ""
        try:
            resp = client.list_agent_sandbox_volumes.request(
                path_params={"app_code": app_code},
                params=encode_paas_query_params({"name": self._volume_name}),
            )
            resp.raise_for_status()
        except (HTTPResponseError, RequestsHTTPError) as exc:
            self._raise_mapped_paas_error("list_agent_sandbox_volumes", exc)
        payload = resp.json() or {}
        data = payload.get("data") if isinstance(payload, dict) and "data" in payload else payload
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            items = data["results"]
        elif isinstance(data, list):
            items = data
        else:
            items = []
        for item in items:
            if isinstance(item, dict) and item.get("name") == self._volume_name and item.get("uuid"):
                return str(item["uuid"])
        return ""

    def _ensure_named_volume(self, client, app_code: str) -> str:
        existing = self._find_volume_by_name(client, app_code)
        if existing:
            return existing
        try:
            response = client.create_agent_sandbox_volume.request(
                json={"name": self._volume_name},
                path_params={"app_code": app_code},
            )
        except (HTTPResponseError, RequestsHTTPError) as exc:
            raced = self._find_volume_by_name(client, app_code)
            if raced:
                return raced
            self._raise_mapped_paas_error("create_agent_sandbox_volume", exc)
        if not response.ok:
            raced = self._find_volume_by_name(client, app_code)
            if raced:
                return raced
            raise SandboxFileServerError(f"创建 sandbox PV 失败: HTTP {getattr(response, 'status_code', '')}")
        created = self._extract_created_volume_id(response.json())
        if not created:
            raise SandboxFileServerError("创建 sandbox PV 返回格式异常")
        return created

    # ------------------------------------------------------------------
    # 反查 & Client 构造
    # ------------------------------------------------------------------

    def cached_volume_id(self, session_code: str) -> str | None:
        """历史图片签发已经确认的卷，无网络请求。"""
        return self._volume_id_cache.get(session_code)

    def _get_volume_id(self, session_code: str) -> str:
        """解析会话对应的 volume_id；指定确定性卷名时以确定性卷名为唯一准绳，忽略旧持久化 ID。

        volume_id 在会话内不变，按 service 实例缓存：批量签发历史图片 URL 时每张图都会
        走 `_call_single`，不缓存就等于在循环里反复查卷（平台是 DB 查询，插件是一次 HTTP）。
        缓存只在实例生命周期内有效，不跨请求。
        """
        cached = self._volume_id_cache.get(session_code)
        if cached:
            return cached
        if self._volume_name:
            volume_id = self._find_volume_by_name(self._get_client(), self._executor_info.get("app_code") or "")
            if not volume_id:
                raise SandboxVolumeNotFoundError(
                    f"session {session_code} 未初始化共享沙箱 PersistentVolume（{self._volume_name} 缺失）"
                )
            self._volume_id_cache[session_code] = volume_id
            return volume_id
        session = self._rm.retrieve_chat_session(session_code) or {}
        session_property = session.get("session_property") or {}
        volume_id = session_property.get("sandbox_pv_id")
        if not volume_id:
            raise SandboxVolumeNotFoundError(
                f"session {session_code} 未初始化沙箱 PersistentVolume（sandbox_pv_id 缺失）"
            )
        self._volume_id_cache[session_code] = volume_id
        return volume_id

    def _get_client(self):
        return self._rm.get_paas_sbx_client(self._executor_info)

    def _build_path_params(self, volume_id: str) -> dict:
        app_code = self._executor_info.get("app_code") or ""
        return {"app_code": app_code, "volume_id": volume_id}

    @staticmethod
    def _extract_volume_id(session: dict) -> str:
        volume_id = ((session or {}).get("session_property") or {}).get("sandbox_pv_id")
        return str(volume_id) if volume_id else ""

    @staticmethod
    def _extract_created_volume_id(payload) -> str:
        """兼容 PaaS 直出 `{"uuid": ...}` 与 APIGW 信封 `{"data": {"uuid": ...}}`。"""
        if not isinstance(payload, dict):
            return ""
        # data 为 null / 空时退回顶层，与 pv 节点解析保持一致
        data = payload.get("data") or payload
        if not isinstance(data, dict):
            return ""
        return str(data.get("uuid") or "")

    @staticmethod
    def _delete_volume_quietly(client, app_code: str, volume_id: str) -> None:
        try:
            response = client.delete_agent_sandbox_volume.request(
                path_params={"app_code": app_code, "volume_id": volume_id}
            )
            response.raise_for_status()
        except Exception:  # noqa: BLE001
            logger.warning("清理未关联的 sandbox PV 失败: volume_id=%s", volume_id, exc_info=True)

    def _create_volume(self, client, app_code: str, session_code: str) -> str:
        """创建一个未关联会话的 PV，返回 volume_id；失败时抛 SandboxFileServerError 或 HTTP 异常。"""
        volume_name = f"session-pv-{session_code}-{uuid4().hex[:8]}"
        response = client.create_agent_sandbox_volume.request(
            json={"name": volume_name},
            path_params={"app_code": app_code},
        )
        if not response.ok:
            create_payload = {}
            try:
                create_payload = response.json()
            except Exception:  # noqa: BLE001
                create_payload = {}
            logger.error(
                "create_agent_sandbox_volume failed: status=%s payload=%s",
                getattr(response, "status_code", None),
                create_payload,
            )
            paas_message = ""
            if isinstance(create_payload, dict):
                paas_message = str(create_payload.get("message") or create_payload)
            raise SandboxFileServerError(
                paas_message or f"创建 sandbox PV 失败: HTTP {getattr(response, 'status_code', '')}"
            )

        create_payload = response.json()
        created_volume_id = self._extract_created_volume_id(create_payload)
        if not created_volume_id:
            logger.error("create_agent_sandbox_volume response missing uuid: %s", create_payload)
            paas_message = ""
            if isinstance(create_payload, dict):
                paas_message = str(create_payload.get("message") or "")
            raise SandboxFileServerError(paas_message or "创建 sandbox PV 返回格式异常")
        return created_volume_id

    def ensure_volume(self, session_code: str) -> str:
        """幂等获取会话 PV；不存在时创建并写回会话。"""
        if self._volume_name:
            cached = self._volume_id_cache.get(session_code)
            if cached:
                return cached
            client = self._get_client()
            app_code = self._executor_info.get("app_code") or ""
            volume_id = self._ensure_named_volume(client, app_code)
            try:
                self._rm.update_chat_session_sandbox_pv_id(session_code, volume_id)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "回写第三方会话共享 sandbox PV ID 失败（忽略旧值并继续使用确定性卷）: session=%s volume_id=%s",
                    session_code,
                    volume_id,
                    exc_info=True,
                )
            self._volume_id_cache[session_code] = volume_id
            return volume_id

        try:
            return self._get_volume_id(session_code)
        except SandboxFileNotFoundError:
            pass

        client = self._get_client()
        app_code = self._executor_info.get("app_code") or ""

        created_volume_id = ""
        try:
            created_volume_id = self._create_volume(client, app_code, session_code)

            updated_session = self._rm.update_chat_session_sandbox_pv_id(
                session_code,
                created_volume_id,
            )
            persisted_volume_id = self._extract_volume_id(updated_session)
            if not persisted_volume_id:
                persisted_volume_id = self._extract_volume_id(self._rm.retrieve_chat_session(session_code))
            if not persisted_volume_id:
                raise SandboxFileServerError(f"会话 {session_code} 的 sandbox PV 写回失败")

            if persisted_volume_id != created_volume_id:
                self._delete_volume_quietly(client, app_code, created_volume_id)
            self._volume_id_cache[session_code] = persisted_volume_id
            return persisted_volume_id
        except HTTPResponseError as exc:
            if created_volume_id:
                self._delete_volume_quietly(client, app_code, created_volume_id)
            self._raise_mapped_paas_error("ensure_volume", exc)
        except SandboxFileError:
            if created_volume_id:
                self._delete_volume_quietly(client, app_code, created_volume_id)
            raise
        except Exception as exc:
            if created_volume_id:
                self._delete_volume_quietly(client, app_code, created_volume_id)
            raise SandboxFileServerError(f"创建会话 sandbox PV 失败: {exc}") from exc

    # ------------------------------------------------------------------
    # 错误映射
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_paas_body(exc: Exception) -> dict:
        response = getattr(exc, "response", None)
        if response is None:
            return {}
        try:
            body = response.json()
        except Exception:  # noqa: BLE001 - 响应体可能不是 JSON
            return {}
        return body if isinstance(body, dict) else {}

    @classmethod
    def _parse_paas_code(cls, exc: Exception) -> str:
        return str(cls._parse_paas_body(exc).get("code") or "")

    @classmethod
    def _parse_paas_message(cls, exc: Exception) -> str:
        body = cls._parse_paas_body(exc)
        return str(body.get("message") or body.get("detail") or "")

    @classmethod
    def _is_sandbox_gone(cls, exc: HTTPResponseError) -> bool:
        """复用路径上判断 sandbox 容器是否已被 PaaS 回收。

        只认 HTTP 404 或明确的容器不存在错误码，避免 FILE_TOO_LARGE 等业务错误触发重建。
        """
        status_code = getattr(getattr(exc, "response", None), "status_code", 0) or 0
        if status_code == 404:
            return True
        return cls._parse_paas_code(exc) in PV_PAAS_SANDBOX_GONE_CODES

    @classmethod
    def _map_paas_error(cls, exc: Exception) -> SandboxFileError:
        """PaaS HTTP 错误 → 沙箱文件业务异常（表驱动）。

        规则：(match_status_code, matched_paas_codes, exception_cls)
        - status_code 命中 或 paas_code 命中 即归到该规则
        - match_status_code=None 时仅按 paas_code 匹配（400 系不能按 status 盲判）
        未命中的错误统一归 `SandboxFileServerError`。
        """
        status_code = getattr(getattr(exc, "response", None), "status_code", 0) or 0
        paas_code = cls._parse_paas_code(exc)
        message = f"PaaS 沙箱文件接口调用失败: status={status_code} code={paas_code or '-'}"
        extra = cls._parse_paas_message(exc)
        if extra:
            message = f"{message}; {extra}"

        rules: tuple[tuple[Optional[int], frozenset[str], type[SandboxFileError]], ...] = (
            (None, PV_PAAS_ERROR_QUOTA_CODES, SandboxQuotaExceededError),
            (404, PV_PAAS_ERROR_NOT_FOUND_CODES, SandboxFileNotFoundError),
            (415, PV_PAAS_ERROR_NOT_PREVIEWABLE_CODES, SandboxFileInvalidRequestError),
            (413, PV_PAAS_ERROR_TOO_LARGE_CODES, SandboxFileInvalidRequestError),
            (None, PV_PAAS_ERROR_INVALID_ARG_CODES, SandboxFileInvalidArgumentError),
        )
        for match_status, code_set, exc_cls in rules:
            if (match_status is not None and match_status == status_code) or paas_code in code_set:
                return exc_cls(message)
        return SandboxFileServerError(message)

    @classmethod
    def _extract_paas_error_context(cls, exc: Exception) -> tuple[str, str]:
        """提取 PaaS 失败响应的 request_id 与错误体摘要，仅用于诊断日志。"""
        response = getattr(exc, "response", None)
        if response is None:
            return "-", ""
        headers = getattr(response, "headers", None)
        request_id = (
            next((str(v) for k, v in headers.items() if str(k).lower() == "x-bkapi-request-id" and v), "-")
            if isinstance(headers, Mapping)
            else "-"
        )
        body = cls._parse_paas_body(exc)
        if body:
            summary = {k: body[k] for k in ("code", "code_name", "message", "detail", "data") if k in body}
            return request_id, str(summary or body)[:500]
        raw_text = getattr(response, "text", None)
        return request_id, raw_text[:500] if isinstance(raw_text, str) else ""

    @classmethod
    def _raise_mapped_paas_error(cls, action: str, exc: Exception) -> None:
        mapped = cls._map_paas_error(exc)
        request_id, body_excerpt = cls._extract_paas_error_context(exc)
        logger.warning(
            "call paas sandbox file api failed: action=%s error=%s request_id=%s response_body=%s",
            action,
            mapped,
            request_id,
            body_excerpt,
            exc_info=True,
        )
        raise mapped from exc

    # ------------------------------------------------------------------
    # 参数组装
    # ------------------------------------------------------------------

    @staticmethod
    def _to_iso8601_z(value: Optional[datetime]) -> Optional[str]:
        """tz-aware datetime → PaaS ISO 8601 UTC 秒精度格式：`2026-06-24T10:23:11Z`。

        - 只接受 tz-aware datetime；naive datetime 直接报错（避免按运行环境时区隐式假设）
        - 强制秒精度，microseconds 被裁掉
        """
        if value is None:
            return None
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            raise SandboxFileInvalidArgumentError("since/until 必须是 tz-aware datetime（含时区信息）")
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _call_single(self, action: str, session_code: str, params: dict, *, volume_id=None, client=None):
        """调用 PaaS 单个操作（非分页），返回原始 Response。

        `action` 同时用作 Client 属性名与错误日志 tag（当前所有单请求方法都对齐）。
        `volume_id` / `client` 可选：调用方已算好的可传入，避免分页等循环场景重复
        `_get_volume_id`（一次会话 HTTP 查询）与 `_get_client` 构造。
        """
        volume_id = volume_id or self._get_volume_id(session_code)
        client = client or self._get_client()
        try:
            resp = getattr(client, action).request(
                path_params=self._build_path_params(volume_id),
                params=encode_paas_query_params(params),
            )
            resp.raise_for_status()
            return resp
        except (HTTPResponseError, RequestsHTTPError) as exc:
            self._raise_mapped_paas_error(action, exc)

    # ------------------------------------------------------------------
    # 6 个业务方法
    # ------------------------------------------------------------------

    @staticmethod
    def _safe_file_name(name: str) -> str:
        file_name = PurePosixPath(name.replace("\\", "/")).name
        if not file_name or file_name in {".", ".."}:
            raise SandboxFileInvalidArgumentError("文件名不能为空")
        stem, suffix = posixpath.splitext(file_name)
        # 只剥尾部点/下划线：前导点文件（如 .gitignore）与「...png」这类多点名要保留，
        # 否则会吃掉扩展名（...png -> png）或把隐藏文件改成普通文件。
        safe_stem = _REPEAT_UNDERSCORE_RE.sub("_", _UNSAFE_FILE_NAME_RE.sub("_", stem)).strip("_").rstrip(".")
        if not safe_stem:
            safe_stem = "file"
        return f"{safe_stem}{suffix}"

    def _resolve_upload_snapshot(self) -> str:
        """读取平台注入的 snapshot；未注入则报错。"""
        snapshot = str(self._executor_info.get("snapshot") or "").strip()
        if snapshot:
            return snapshot
        raise SandboxFileInvalidArgumentError("创建临时 sandbox 需要 file-kit Skill 的已构建镜像")

    def _create_upload_sandbox(
        self,
        session_code: str,
        volume_id: str,
        snapshot: str,
        backend: PaasSandboxBackend,
    ) -> tuple[str, float]:
        """创建临时上传 sandbox，并返回 sandbox_id 与创建时间。"""
        started = time.monotonic()
        sandbox_id = backend.create_sandbox(
            name=f"aidev-upload-{uuid4().hex[:12]}",
            ttl_seconds=TEMP_UPLOAD_SANDBOX_TTL_SECONDS,
            snapshot=snapshot,
            snapshot_entrypoint=[],
            volume_mounts=[{"volume_id": volume_id, "mount_path": TEMP_UPLOAD_VOLUME_MOUNT_PATH}],
        )
        created_at = time.monotonic()
        logger.info(
            "[pv_files] create_sandbox session=%s sandbox_id=%s elapsed=%.2fs",
            session_code,
            sandbox_id,
            created_at - started,
        )
        return sandbox_id, created_at

    def _write_files_to_sandbox(
        self,
        session_code: str,
        sandbox_id: str,
        backend: PaasSandboxBackend,
        files_dir: str,
        absolute_files_dir: str,
        files: list[SandboxUploadFile],
        sandbox_gone: dict[str, bool] | None = None,
    ) -> list[dict]:
        """在指定 sandbox 的统一 files 目录内上传文件，返回每文件结果。

        不再固定 sleep 等待 sandbox 就绪：exec_command 自带 NOT_READY 重试，
        沙箱未就绪时会自动重试，就绪快时省去固定等待。
        """
        mkdir_result = backend.exec_command(sandbox_id, ["mkdir", "-p", absolute_files_dir])
        if mkdir_result.exit_code not in (0, None):
            raise SandboxFileServerError(
                f"创建上传目录失败: exit_code={mkdir_result.exit_code}, stderr={mkdir_result.stderr}"
            )

        used_names: set[str] = set()
        results: list[dict] = []
        for upload_file in files:
            original_name = upload_file["name"]
            file_name = self._safe_file_name(original_name)
            if file_name in used_names:
                stem, suffix = posixpath.splitext(file_name)
                file_name = f"{stem}-{uuid4().hex[:8]}{suffix}"
            used_names.add(file_name)
            relative_path = posixpath.join(files_dir, file_name)
            absolute_path = posixpath.join(TEMP_UPLOAD_VOLUME_MOUNT_PATH, relative_path)
            result = {
                "type": "file",
                "id": relative_path,
                "path": relative_path,
                "name": original_name,
                "mime_type": upload_file.get("mime_type", ""),
                "size": len(upload_file["content"]),
            }
            try:
                backend.upload_file(sandbox_id, absolute_path, upload_file["content"])
                result["status"] = "success"
            except HTTPResponseError as exc:
                # 单文件失败不阻断同批：标记失败原因并继续，整批返回部分成功结果。
                # gone 信号供 upload_files 判断是否需重建 sandbox。
                if sandbox_gone is not None and self._is_sandbox_gone(exc):
                    sandbox_gone["flag"] = True
                result.update(
                    status="failed",
                    error=f"上传失败[{self._parse_paas_code(exc)}]: {self._map_paas_error(exc)}",
                )
            except Exception as exc:  # noqa: BLE001 单文件失败不阻断同批其他文件
                logger.warning(
                    "上传文件到会话 PV 失败: session_code=%s, file=%s",
                    session_code,
                    original_name,
                    exc_info=True,
                )
                result.update(status="failed", error=str(exc))
            results.append(result)
        return results

    def upload_files(
        self,
        session_code: str,
        files: list[SandboxUploadFile],
    ) -> dict:
        """通过进程内会话复用的临时 sandbox 将一批文件写入会话 PV。

        sandbox 容器按 app_code、session_code 和 volume_id 缓存复用（ttl=TEMP_UPLOAD_SANDBOX_TTL_SECONDS），
        同一进程的复用期内不再 create/destroy，到期由 PaaS 自动回收；复用失败（容器已被回收）
        时 fallback 重建一次。同一进程内的会话操作加锁串行化，避免单容器并发冲突。

        同名文件直接覆盖会话 PV 中已有文件的内容，路径（``files/<filename>``）保持不变；
        同一请求内若出现多个同名文件，后者追加短 hash 后缀（``files/<stem>-<hash><suffix>``）
        以避免互相覆盖，跨请求的同名文件不做去重、按原路径覆盖。
        """
        validate_session_upload_files(files)

        snapshot = self._resolve_upload_snapshot()
        volume_id = self.ensure_volume(session_code)
        client = self._get_client()
        backend = PaasSandboxBackend(
            app_code=self._executor_info.get("app_code") or "",
            bk_username=self._executor_info.get("executor") or "",
            client=client,
            snapshot=snapshot,
            snapshot_entrypoint=[],
            env_vars={},
        )
        files_dir = posixpath.join(self._path_prefix, SESSION_FILES_DIR) if self._path_prefix else SESSION_FILES_DIR
        absolute_files_dir = posixpath.join(TEMP_UPLOAD_VOLUME_MOUNT_PATH, files_dir)

        # 进程内会话锁：串行化同一进程内的 sandbox exec/upload，避免单容器并发冲突
        with _get_session_op_lock(session_code):
            app_code = self._executor_info.get("app_code") or ""
            sandbox_id = _get_cached_upload_sandbox(app_code, session_code, volume_id)
            sandbox_created_at: float | None = None
            if not sandbox_id:
                sandbox_id, sandbox_created_at = self._create_upload_sandbox(session_code, volume_id, snapshot, backend)

            gone_signal: dict[str, bool] = {}
            try:
                results = self._write_files_to_sandbox(
                    session_code, sandbox_id, backend, files_dir, absolute_files_dir, files, sandbox_gone=gone_signal
                )
            except HTTPResponseError as exc:
                # exec_command(mkdir) 等整批级别失败：sandbox 可能已被 PaaS 回收，
                # 失效缓存并重建一次后重试；单文件 upload 失败已在内部标记为失败、不冒泡。
                if self._is_sandbox_gone(exc):
                    logger.warning(
                        "[pv_files] sandbox 疑似已回收，重建重试 session=%s sandbox_id=%s",
                        session_code,
                        sandbox_id,
                    )
                    _invalidate_cached_upload_sandbox(app_code, session_code, volume_id)
                    sandbox_id, sandbox_created_at = self._create_upload_sandbox(
                        session_code, volume_id, snapshot, backend
                    )
                    try:
                        results = self._write_files_to_sandbox(
                            session_code,
                            sandbox_id,
                            backend,
                            files_dir,
                            absolute_files_dir,
                            files,
                            sandbox_gone=gone_signal,
                        )
                    except HTTPResponseError as exc2:
                        self._raise_mapped_paas_error("upload_files", exc2)
                else:
                    self._raise_mapped_paas_error("upload_files", exc)
            except SandboxFileError:
                raise
            except Exception as exc:
                raise SandboxFileServerError(f"临时 sandbox 上传失败: {exc}") from exc

            # sandbox 已被 PaaS 回收时整批会全部失败：失效缓存并重建一次后重试，
            # 重试结果同样可能部分成功（逐个文件标记失败原因），不保证原子性。
            if not any(item["status"] == "success" for item in results) and gone_signal.get("flag"):
                logger.warning(
                    "[pv_files] sandbox 疑似已回收，重建重试 session=%s sandbox_id=%s",
                    session_code,
                    sandbox_id,
                )
                _invalidate_cached_upload_sandbox(app_code, session_code, volume_id)
                sandbox_id, sandbox_created_at = self._create_upload_sandbox(session_code, volume_id, snapshot, backend)
                results = self._write_files_to_sandbox(
                    session_code, sandbox_id, backend, files_dir, absolute_files_dir, files
                )
            _set_cached_upload_sandbox(
                app_code,
                session_code,
                volume_id,
                sandbox_id,
                created_at=sandbox_created_at,
            )

        if self._path_prefix:
            for item in results:
                stripped = self._strip_path_prefix(str(item.get("path") or ""))
                if stripped is not None:
                    item["path"] = stripped
                    item["id"] = stripped
        self._attach_image_download_urls(session_code, results)
        succeeded = sum(item["status"] == "success" for item in results)
        return {
            "count": len(results),
            "succeeded": succeeded,
            "failed": len(results) - succeeded,
            "results": results,
        }

    def _attach_image_download_urls(self, session_code: str, results: list[dict]) -> None:
        """给成功上传的图片签发 download_url，供输入框和首条 user 消息展示。

        签发失败不得打垮整批：该文件改为 failed 并写入原因，其它已成功文件不受影响。
        """
        for item in results:
            if item.get("status") != "success":
                continue
            if not str(item.get("mime_type") or "").startswith("image/"):
                continue
            path = item.get("path")
            if not path:
                continue
            try:
                url_data = self.get_download_url(session_code, path, expires_in=IMAGE_DOWNLOAD_URL_EXPIRES_IN)
            except (SandboxFileError, HTTPResponseError, RequestsHTTPError) as exc:
                # 文件已成功写入 PV，失败的只是「签发展示用临时 URL」；保留 status=success，
                # 仅记 download_url_error，避免前端把「已落盘但缺 URL」误判为上传失败。
                logger.warning(
                    "签发上传图片 URL 失败（文件已落 PV，仅缺可访问 URL）: session=%s path=%s",
                    session_code,
                    path,
                    exc_info=True,
                )
                item["download_url_error"] = str(exc)
                continue
            url = url_data.get("download_url")
            if url:
                item["download_url"] = url

    def list_files(
        self,
        session_code: str,
        path: str = "",
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
    ) -> dict:
        """列出会话 PV 内所有非目录文件（内部分页拉全量）。

        - 硬编码 `is_recursive=True`，对前端不暴露
        - 循环拉 PaaS 全量（page_size=500，max_pages=20 保护）
        - 翻页前 `time.sleep(0.5)` 预防性等待
        - 过滤 `is_dir=false`，`count` 使用过滤后数量

        返回结构：
            {
                "count": int,               # 过滤后文件数 (= len(results))
                "results": list[dict],      # 仅文件，不含目录
                "truncated": true,          # 仅在触达 max_pages 上限时附加
            }
        """
        path = self._to_volume_path(path, required=False)
        volume_id = self._get_volume_id(session_code)
        client = self._get_client()

        base_params: dict = {
            "path": path,
            "is_recursive": True,
            "page_size": PV_LIST_PAGE_SIZE,
        }
        since_str = self._to_iso8601_z(since)
        if since_str:
            base_params["since"] = since_str
        until_str = self._to_iso8601_z(until)
        if until_str:
            base_params["until"] = until_str

        all_results: list = []
        truncated = False
        for page in range(1, PV_LIST_MAX_PAGES + 1):
            if page >= 2:
                time.sleep(PV_LIST_PAGE_SLEEP_SECONDS)

            params = dict(base_params, page=page)
            # 走 _call_single：统一接住 HTTPResponseError 与 requests.HTTPError，
            # 避免 PaaS 返回 4xx/5xx 时 raise_for_status 抛出的 requests.HTTPError 冒泡成整次 500。
            resp = self._call_single("list_files", session_code, params, volume_id=volume_id, client=client)
            data = resp.json() or {}

            page_items = data.get("results") or []
            all_results.extend(page_items)
            total = int(data.get("count") or 0)
            if not page_items or len(all_results) >= total:
                break
        else:
            truncated = True
            logger.warning(
                "list_files hit max_pages=%d for volume=%s session=%s, truncated at %d items",
                PV_LIST_MAX_PAGES,
                volume_id,
                session_code,
                len(all_results),
            )

        files_only: list[dict] = []
        for item in all_results:
            if not isinstance(item, dict) or item.get("is_dir"):
                continue
            if self._path_prefix:
                stripped = self._strip_path_prefix(str(item.get("path") or ""))
                if stripped is None:
                    continue
                item = dict(item)
                item["path"] = stripped
                if "id" in item and isinstance(item["id"], str):
                    stripped_id = self._strip_path_prefix(item["id"])
                    if stripped_id is not None:
                        item["id"] = stripped_id
            files_only.append(item)
        result: dict = {"count": len(files_only), "results": files_only}
        if truncated:
            result["truncated"] = True
        return result

    def delete_file(self, session_code: str, path: str) -> None:
        """删除 PV 内指定文件。文件不存在时由 PaaS 返回 404，HTTP 入口再收成幂等。"""
        path = self._to_volume_path(path, required=True)
        self._call_single("delete_file", session_code, {"path": path})

    def stat_file(self, session_code: str, path: str) -> dict:
        """查询文件/目录元数据（不存在时 PaaS 返回 `exists=false`，透传）。"""
        path = self._to_volume_path(path, required=True)
        resp = self._call_single("stat_file", session_code, {"path": path})
        return resp.json() or {}

    def preview_file(self, session_code: str, path: str, max_bytes: int = 65536) -> tuple[bytes, bool]:
        """返回文件前 max_bytes 字节纯文本内容，及是否被截断（`X-Truncated` header）。"""
        path = self._to_volume_path(path, required=True)
        resp = self._call_single("preview_file", session_code, {"path": path, "max_bytes": max_bytes})
        truncated = str(resp.headers.get("X-Truncated", "false")).lower() == "true"
        return resp.content, truncated

    def get_download_url(self, session_code: str, path: str, expires_in: int = 600) -> dict:
        """签发临时 download_url / preview_url。"""
        path = self._to_volume_path(path, required=True)
        resp = self._call_single("get_download_url", session_code, {"path": path, "expires_in": expires_in})
        return resp.json() or {}

    # ------------------------------------------------------------------
    # Fork：复制会话 PV
    # ------------------------------------------------------------------

    def _count_volume_entries(self, session_code: str, volume_id: str, client) -> int:
        """只拉一条递归列表，读 PaaS 返回的总数（文件 + 目录）。"""
        resp = self._call_single(
            "list_files",
            session_code,
            {"path": "", "is_recursive": True, "page_size": 1, "page": 1},
            volume_id=volume_id,
            client=client,
        )
        return int((resp.json() or {}).get("count") or 0)

    @staticmethod
    def _parse_fork_src_bytes(stdout: str) -> int | None:
        sizes = []
        for line in (stdout or "").splitlines():
            if line.startswith(_FORK_SRC_BYTES_PREFIX):
                raw = line.split("=", 1)[1].strip()
                if raw.isdigit():
                    sizes.append(int(raw))
        return max(sizes, default=None)

    @classmethod
    def _check_fork_result(cls, result, max_bytes: int, *, copied: bool = False) -> None:
        output = f"{result.stdout or ''}\n{result.stderr or ''}"
        if _FORK_COPY_TOO_LARGE_MARKER in output.splitlines():
            src_bytes = cls._parse_fork_src_bytes(output)
            size_desc = f"至少 {src_bytes} 字节" if src_bytes is not None else "未知"
            raise SandboxFilesTooManyError(
                f"会话文件总大小 {size_desc}，超过上限 {max_bytes} 字节（{max_bytes / 1024 / 1024:g} MiB）"
            )
        src_bytes = cls._parse_fork_src_bytes(output)
        if (
            result.exit_code != 0
            or src_bytes is None
            or (copied and _FORK_COPY_DONE_MARKER not in (result.stdout or "").splitlines())
        ):
            raise SandboxFileServerError(
                f"复制会话文件失败: exit_code={result.exit_code}, stderr={(result.stderr or '')[:500]}"
            )

    @staticmethod
    def _destroy_fork_sandbox(backend, sandbox_id: str) -> None:
        if sandbox_id:
            try:
                backend.destroy_sandbox(sandbox_id)
            except Exception:  # noqa: BLE001 TTL 兜底；不得覆盖原始复制错误
                logger.warning("[pv_files] 销毁 fork 临时沙箱失败: sandbox_id=%s", sandbox_id, exc_info=True)

    @classmethod
    def _destroy_fork_sandbox_async(cls, backend, sandbox_id: str) -> None:
        """拷贝成功后在后台线程异步销毁临时沙箱，继承当前上下文且不阻塞返回。"""
        if not sandbox_id:
            return
        ctx = copy_context()
        try:
            thread = threading.Thread(
                target=ctx.run,
                args=(cls._destroy_fork_sandbox, backend, sandbox_id),
                name=f"fork-destroy-{sandbox_id[:8]}",
                daemon=True,
            )
            thread.start()
        except Exception:  # noqa: BLE001 TTL 兜底；不得影响已成功的克隆结果
            logger.warning("[pv_files] 启动异步销毁 fork 临时沙箱线程失败: sandbox_id=%s", sandbox_id, exc_info=True)

    def clone_volume(self, session_code: str, *, max_bytes: int = FORK_MAX_BYTES) -> str:
        """把会话 PV 复制到一个新建、未关联任何会话的 PV，返回新 volume_id。

        - 源会话没有 PV 或 PV 为空：返回空串，不建卷也不起沙箱
        - 单次沙箱同时挂源卷与目标卷：脚本先校验 ``max_bytes`` 再流式 tar 拷贝并复核，
          超限时抛 ``SandboxFilesTooManyError`` 并同步销毁沙箱、删除空目标卷
        - 新卷写到哪个会话由调用方决定；调用方后续步骤失败时用 ``discard_volume`` 清理

        需要 ``executor_info["snapshot"]``（file-kit 镜像，带 GNU tar / Python 3 / bash）。
        拷贝失败或超量时先同步销毁临时沙箱再删新卷；成功时后台异步销毁沙箱（TTL 兜底）。
        """
        if self._volume_name or self._path_prefix:
            return ""
        try:
            source_volume_id = self._get_volume_id(session_code)
        except SandboxVolumeNotFoundError:
            return ""
        client = self._get_client()
        entries = self._count_volume_entries(session_code, source_volume_id, client)
        if entries == 0:
            return ""

        snapshot = self._resolve_upload_snapshot()
        app_code = self._executor_info.get("app_code") or ""
        backend = PaasSandboxBackend(
            app_code=app_code,
            bk_username=self._executor_info.get("executor") or "",
            client=client,
            snapshot=snapshot,
            snapshot_entrypoint=[],
            env_vars={},
        )
        new_volume_id = ""
        sandbox_id = ""
        succeeded = False

        def _discard_new_volume() -> None:
            if new_volume_id:
                self._delete_volume_quietly(client, app_code, new_volume_id)

        try:
            new_volume_id = self._create_volume(client, app_code, session_code)
            sandbox_id = backend.create_sandbox(
                name=f"aidev-fork-{uuid4().hex[:12]}",
                ttl_seconds=FORK_SANDBOX_TTL_SECONDS,
                snapshot=snapshot,
                snapshot_entrypoint=[],
                volume_mounts=[
                    {"volume_id": source_volume_id, "mount_path": FORK_SRC_MOUNT_PATH},
                    {"volume_id": new_volume_id, "mount_path": FORK_DST_MOUNT_PATH},
                ],
            )
            script = _fork_copy_script(max_bytes)
            result = backend.exec_command(sandbox_id, ["bash", "-c", script])
            stdout = result.stdout or ""
            src_bytes = self._parse_fork_src_bytes(stdout)
            self._check_fork_result(result, max_bytes, copied=True)
            logger.info(
                "[pv_files] clone_volume session=%s entries=%d bytes=%s source=%s target=%s",
                session_code,
                entries,
                src_bytes,
                source_volume_id,
                new_volume_id,
            )
            succeeded = True
            return new_volume_id
        except SandboxFileError:
            raise
        except (HTTPResponseError, RequestsHTTPError) as exc:
            self._raise_mapped_paas_error("clone_volume", exc)
        except Exception as exc:
            raise SandboxFileServerError(f"复制会话文件失败: {exc}") from exc
        finally:
            if succeeded:
                # 拷贝成功无需删卷，后台异步销毁临时沙箱以降低同步耗时，TTL 兜底回收
                self._destroy_fork_sandbox_async(backend, sandbox_id)
            else:
                # 失败/超限时必须先同步卸挂载再删卷，避免 PaaS 因卷仍被沙箱占用而删失败
                self._destroy_fork_sandbox(backend, sandbox_id)
                _discard_new_volume()

    def discard_volume(self, volume_id: str) -> None:
        """删除 ``clone_volume`` 建出、但调用方最终没有用上的 PV；失败只记日志。"""
        if self._volume_name or self._path_prefix:
            return
        if volume_id:
            self._delete_volume_quietly(self._get_client(), self._executor_info.get("app_code") or "", volume_id)
