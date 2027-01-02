"""沙箱进程内共享的可热刷新凭据容器（纯内存，不落盘、不进引擎子进程）。"""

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
        self._version = version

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

    def update(self, access_token: str, *, version: int) -> bool:
        """仅接受显式递增的业务凭据版本。"""
        cleaned = _clean_token(access_token)
        if not cleaned or type(version) is not int:
            return False
        with self._lock:
            if version <= self._version:
                return False
            self._version = version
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
        """发布通知复用现有凭据，只有携带更高版本时才替换。"""
        if version is not None:
            self.update(access_token, version=version)
        return self.token

    def __repr__(self) -> str:
        return f"CredentialStore(version={self.version}, has_token={bool(self.token)})"
