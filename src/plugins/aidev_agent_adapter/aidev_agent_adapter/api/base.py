"""AIDev 当前 OpenAPI 的独立 HTTP 客户端，不加载 Django/Agent 执行图。"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from typing import Generic, TypeVar
from urllib.parse import quote, urlsplit

import httpx
from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from ..exceptions import (
    PlatformAPIError,
    PlatformError,
    PlatformResponseFormatError,
    PlatformTransportError,
    sanitize_request_id,
)
from ..protocols.models import Settings

_PROPAGATOR = TraceContextTextMapPropagator()
_GroupT = TypeVar("_GroupT", bound="OperationGroup")


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_loopback: bool = False) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if not allow_loopback and ip.is_loopback:
        return True
    return ip.is_link_local or ip.is_unspecified or ip.is_multicast


def _is_blocked_local_host(hostname: str, *, resolve_dns: bool = True, allow_loopback: bool = False) -> bool:
    host = hostname.strip().lower().rstrip(".")
    if not host:
        return True
    if not allow_loopback and (host == "localhost" or host.endswith(".localhost")):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return _is_blocked_ip(ip, allow_loopback=allow_loopback)
    except ValueError:
        pass
    # 捕获 127.1 / 2130706433 / 0x7f000001 / 0177.0.0.1 等非标准 IPv4 字面量，防绕过 ipaddress 解析。
    try:
        packed = socket.inet_aton(host)
        return _is_blocked_ip(ipaddress.IPv4Address(packed), allow_loopback=allow_loopback)
    except OSError:
        pass
    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except OSError:
            return False
        for info in infos:
            addr = info[4][0]
            try:
                if _is_blocked_ip(ipaddress.ip_address(addr), allow_loopback=allow_loopback):
                    return True
            except ValueError:
                continue
    return False


def origin(url: str, *, allow_http: bool = False, allow_local: bool = True) -> str:
    allowed_schemes = {"https", "http"} if allow_http else {"https"}
    scheme_label = "HTTP(S)" if allow_http else "HTTPS"
    if not isinstance(url, str) or any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise PlatformError(f"{scheme_label} URL without embedded credentials required")
    parsed = urlsplit(url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise PlatformError(f"{scheme_label} URL has an invalid port") from exc
    if (
        parsed.scheme not in allowed_schemes
        or not parsed.hostname
        or "@" in parsed.netloc
        or parsed.username
        or parsed.password
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise PlatformError(f"{scheme_label} URL without embedded credentials required")
    if not allow_local and _is_blocked_local_host(parsed.hostname):
        raise PlatformError("loopback or link-local MCP URLs are not allowed")
    if parsed.fragment:
        raise PlatformError("URL fragments are not supported")
    default_port = 443 if parsed.scheme == "https" else 80
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    return f"{parsed.scheme}://{host}:{default_port if port is None else port}"


@dataclass(frozen=True)
class Operation:
    """与 bkapi_client_core.base.Operation 对齐的轻量异步声明。"""

    method: str
    path: str
    name: str = ""

    def __set_name__(self, owner: type, name: str) -> None:
        if not self.name:
            object.__setattr__(self, "name", name)

    def __get__(self, instance: OperationGroup | None, owner: type | None = None) -> Operation | BoundOperation:
        if instance is None:
            return self
        return BoundOperation(instance._client, self)


class BoundOperation:
    """绑定到具体 AsyncBaseClient 实例的可调用 Operation。"""

    def __init__(self, client: AsyncBaseClient, operation: Operation):
        self._client = client
        self._operation = operation

    @property
    def name(self) -> str:
        return self._operation.name

    @property
    def method(self) -> str:
        return self._operation.method

    @property
    def path(self) -> str:
        return self._operation.path

    async def __call__(
        self,
        params: dict | None = None,
        *,
        path_params: dict[str, str | int] | None = None,
        span: trace.Span | None = None,
    ) -> dict:
        return await self._client.request(self._operation, params or {}, path_params=path_params, span=span)


class OperationGroup:
    """与 bkapi_client_core.base.OperationGroup 对齐的接口分组基类。"""

    def __init__(self, client: AsyncBaseClient):
        self._client = client


class _GroupDescriptor(Generic[_GroupT]):
    def __init__(self, group_cls: type[_GroupT]):
        self._group_cls = group_cls

    def __get__(self, instance: AsyncBaseClient | None, owner: type | None = None) -> type[_GroupT] | _GroupT:
        if instance is None:
            return self._group_cls
        return self._group_cls(instance)


def bind_group(group_cls: type[_GroupT]) -> _GroupDescriptor[_GroupT]:
    """将 OperationGroup 绑定为 AsyncBaseClient 的分组属性。"""
    return _GroupDescriptor(group_cls)


class AsyncBaseClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        origin(settings.endpoint)
        if urlsplit(settings.endpoint).query:
            raise PlatformError("platform endpoint must not contain a query")
        self.client = httpx.AsyncClient(
            transport=transport,
            timeout=30,
            follow_redirects=False,
            trust_env=False,
            headers=settings.gateway_headers(),
        )
        # 下载使用无认证独立客户端，绝不泄露平台凭据给制品域名。
        self.download_client = httpx.AsyncClient(
            transport=transport,
            timeout=60,
            follow_redirects=False,
            trust_env=False,
        )
        self.allowed_origins = {origin(settings.endpoint), *(origin(url) for url in settings.download_origins)}
        self.last_response_meta: tuple[int | None, str | None] = (None, None)

    async def close(self) -> None:
        await self.client.aclose()
        await self.download_client.aclose()

    async def get_openapi(self, path: str, params: dict, *, span: trace.Span | None = None) -> dict:
        return await self.request(Operation("GET", "/openapi/aidev/" + path.lstrip("/")), params, span=span)

    async def request(
        self,
        operation: Operation,
        params: dict,
        *,
        path_params: dict[str, str | int] | None = None,
        span: trace.Span | None = None,
    ) -> dict:
        segments = {key: quote(str(value), safe="") for key, value in (path_params or {}).items()}
        path = operation.path.format_map(segments) if path_params else operation.path
        url = self.settings.endpoint.rstrip("/") + path
        headers: dict[str, str] = {}
        _PROPAGATOR.inject(headers)
        self.last_response_meta = (None, None)
        try:
            payload_args = {"json": params} if operation.method == "POST" else {"params": params}
            response = await self.client.request(operation.method, url, headers=headers, **payload_args)
            request_id = sanitize_request_id(
                response.headers.get("X-Bkapi-Request-Id") or response.headers.get("X-Request-Id")
            )
            self.last_response_meta = (response.status_code, request_id)
            if span is not None:
                attrs: dict[str, str | int] = {
                    "http.request.method": operation.method,
                    "http.response.status_code": response.status_code,
                }
                if request_id:
                    attrs["bk.apigw.request_id"] = request_id
                span.set_attributes(attrs)
            response.raise_for_status()
            try:
                payload = response.json()
            except ValueError:
                raise PlatformResponseFormatError(
                    "AIDev API returned invalid envelope",
                    status_code=response.status_code,
                    request_id=request_id,
                ) from None
            if not isinstance(payload, dict):
                raise PlatformResponseFormatError(
                    "AIDev API returned invalid envelope",
                    status_code=response.status_code,
                    request_id=request_id,
                )
            if payload.get("result") is False or payload.get("code", 0) not in (0, "0", "success"):
                raise PlatformAPIError(
                    "AIDev API rejected the request",
                    payload,
                    status_code=response.status_code,
                    request_id=request_id,
                )
            data = payload.get("data")
            if not isinstance(data, dict):
                raise PlatformResponseFormatError(
                    "AIDev API returned invalid data",
                    status_code=response.status_code,
                    request_id=request_id,
                )
            return data
        except httpx.HTTPStatusError as exc:
            try:
                payload = exc.response.json()
            except ValueError:
                payload = None
            request_id = sanitize_request_id(
                exc.response.headers.get("X-Bkapi-Request-Id") or exc.response.headers.get("X-Request-Id")
            )
            raise PlatformAPIError(
                f"AIDev request failed: HTTP {exc.response.status_code}",
                payload,
                status_code=exc.response.status_code,
                request_id=request_id,
            ) from None
        except httpx.TimeoutException:
            raise PlatformTransportError("AIDev request failed", is_timeout=True) from None
        except httpx.TransportError:
            raise PlatformTransportError("AIDev request failed") from None
        except (httpx.HTTPError, ValueError):
            raise PlatformError("AIDev request failed") from None

    async def get(self, path: str, params: dict) -> dict:
        return await self.get_openapi("resource/v1/" + path.lstrip("/"), params)

    async def _stream_download_bytes(self, url: str) -> bytes:
        chunks = bytearray()
        try:
            async with self.download_client.stream("GET", url) as response:
                response.raise_for_status()  # redirects are rejected, never followed
                async for chunk in response.aiter_bytes():
                    chunks.extend(chunk)
        except httpx.HTTPError:
            raise PlatformError("Skill download failed") from None
        return bytes(chunks)

    async def download_bytes(self, url: str) -> bytes:
        if origin(url) not in self.allowed_origins:
            raise PlatformError("Skill download origin is not allowed")
        return await self._stream_download_bytes(url)

    async def download_temporary_bytes(self, url: str) -> bytes:
        """从平台已鉴权接口签发的临时 HTTPS 下载地址拉取字节流，拒绝回环/链路本地与非白名单源。"""
        target_origin = origin(url, allow_http=False, allow_local=False)
        if self.settings.download_origins and target_origin not in self.allowed_origins:
            raise PlatformError("Skill download origin is not allowed")
        return await self._stream_download_bytes(url)
