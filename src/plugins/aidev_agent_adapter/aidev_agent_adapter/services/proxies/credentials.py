"""沙箱进程内共享的可热刷新凭据容器（纯内存，不落盘、不进引擎子进程）。"""

import hashlib
import hmac
import json
import os
import subprocess
from pathlib import Path
from threading import Lock


def _clean_token(value: str) -> str:
    if not isinstance(value, str) or any(ch in value for ch in "\r\n\x00"):
        return ""
    try:
        return value.strip() if len(value.encode()) <= 8192 else ""
    except UnicodeEncodeError:
        return ""


class CredentialStore:
    """线程/协程安全的内存 access_token 容器，支持按单调版本号原子热刷新。"""

    def __init__(self, access_token: str = "", *, version: int = 0) -> None:
        self._lock = Lock()
        self._token = access_token
        self._handoff = (
            os.environ.get("AIDEV_HANDOFF_ID") if os.environ.get("AIDEV_ADAPTER_SUPERVISED") == "1" else None
        )
        self._version = int(os.environ["AIDEV_CREDENTIAL_VERSION"]) if self._handoff else version

    def _persist_version(self, token, version):
        if self._handoff:
            # 子进程未能启动或被中断也不能静默回到建箱凭据。
            pending = Path("/app/adapter/.credential-pending")
            with pending.open("xb"):
                pass
            subprocess.run(
                ["/opt/supervisor/bin/python", "-I", "-B", "/app/adapter/launcher", "--refresh-stdin"],
                env={"AIDEV_HANDOFF_ID": self._handoff},
                input=json.dumps([version, hashlib.sha256(token.encode()).hexdigest()]).encode(),
                timeout=5,
                check=True,
            )
            pending.unlink()
            os.environ["AIDEV_CREDENTIAL_VERSION"] = str(version)

    def __call__(self) -> str:
        with self._lock:
            return self._token

    @property
    def token(self) -> str:
        with self._lock:
            return self._token

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def update(self, access_token: str, *, version: int | None = None, bump_version: bool = True) -> bool:
        """原子更新内存凭据；传入 version 时仅接受严格递增版本，防乱序旧帧覆盖新 token。"""
        cleaned = _clean_token(access_token)
        if not cleaned:
            return False
        with self._lock:
            if version is not None:
                if (
                    self._handoff
                    and not self._token
                    and type(version) is int
                    and version == self._version
                    and version > 1
                    and hmac.compare_digest(
                        hashlib.sha256(cleaned.encode()).hexdigest(), os.environ.get("AIDEV_CREDENTIAL_CHECKSUM", "")
                    )
                ):
                    self._token = cleaned
                    return True
                if type(version) is not int or version <= self._version:
                    return False
                self._persist_version(cleaned, version)
                self._version = version
            else:
                if self._handoff or cleaned == self._token:
                    return False
                if bump_version:
                    self._version += 1
            self._token = cleaned
            return True

    def is_current(self, token: str, version: int) -> bool:
        with self._lock:
            return (
                isinstance(token, str)
                and bool(self._token)
                and type(version) is int
                and self._version == version
                and self._token == _clean_token(token)
            )

    def apply_reload_token(self, access_token: str, *, version: int | None = None) -> str:
        """热重载场景下单调合并凭据：若已存在带版本的更新凭据，拒绝被无版本旧帧覆盖，始终返回最新有效凭据。"""
        cleaned = _clean_token(access_token)
        if cleaned:
            with self._lock:
                if version is not None:
                    if type(version) is int and version > self._version:
                        self._persist_version(cleaned, version)
                        self._version = version
                        self._token = cleaned
                elif self._version == 0 or not self._token:
                    self._token = cleaned
                return self._token
        return self.token

    def __repr__(self) -> str:
        return f"CredentialStore(version={self.version}, has_token={bool(self.token)})"
