"""根据字段名、父级路径及同级标签解析字段语义。路径不含数组下标。"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .utils import _normalize_field_name

# 表单中常见的两次输入、确认密码与单独的密码字段具有相同语义。
_PASSWORD_FIELDS = tuple(
    base + suffix for base in ("password", "passwd", "pwd") for suffix in ("", "1", "2", "_confirm", "_confirmation")
)
_PASSWORD_SUFFIXES = tuple(map(_normalize_field_name, _PASSWORD_FIELDS))
STRICT_FIELD_NAMES = (
    *_PASSWORD_FIELDS,
    "apikey",
    "api_key",
    "access_key",
    "download_key",
    "download_ticket",
    "access_token",
    "secret",
    "secret_key",
    "app_secret",
    "authorization",
    "private_key",
    "token",
    "credential",
    "credentials",
)

# 歧义字段后缀只提供候选，检测器结合实际取值评分。
AMBIGUOUS_SUFFIXES = ("key", "token", "secret")

# 归一化后由翻页方向和游标类型组成，不能把 token 本身或 next_access_token 当成分页字段。
_CURSOR_FIELDS = frozenset(
    direction + cursor + "token"
    for direction in ("", "next", "prev", "previous")
    for cursor in ("", "page", "paging", "pagination", "continuation", "cursor")
    if direction or cursor
)
_EXCLUDED_FIELD_NAMES = _CURSOR_FIELDS | frozenset(
    _normalize_field_name(name)
    for name in (
        "token_count",
        "token_type",
        "tokenizer",
        "max_tokens",
        "secret_name",
        "secret_id",
        "secret_arn",
        "key_id",
        "public_key",
        "authorization_url",
        # nonce / salt / IV 族：密码学意义上是公开参数（nonce 本就是 "number used once"，salt 与 IV 随密文一同存储），不是凭据。
        # 实测其值与真实 token 在熵/形状上完全同形，故检测器无法靠取值区分，只能靠字段名保留。
        "nonce",
        "salt",
        "iv",
        "initialization_vector",
        "initialisation_vector",
    )
)

# 严格字段名的归一化形式（去分隔符 + 小写）
NORMALIZED_STRICT = frozenset(map(_normalize_field_name, STRICT_FIELD_NAMES))

# 文本、序列化 JSON 和原生对象共用后缀规则，分页字段只跳过按字段名的判断。
_STRICT_SUFFIXES = tuple(NORMALIZED_STRICT)
# 与实际凭据字段同源，兼容 has_download_key、dbHasDownloadTicket 等写法。
_STATE_TARGETS = "|".join(name.replace("_", "[_-]?") for name in (*STRICT_FIELD_NAMES, "key"))
_STATE_FIELD_RE = re.compile(
    r"(?:^|[_-]|(?<=[a-z0-9])(?=[A-Z]))"
    r"(?i:(?:has|is|hide|show|force|missing|must[_-]?change|requires?|needs?|enable|disable)[_-]?"
    rf"(?:(?:access|refresh|api|auth|secret|private)[_-]?)?(?:{_STATE_TARGETS}))\Z"
)
LOGIN_FIELD_RE = re.compile(
    r"(?:(?:user|account|login)(?:[ _-]?(?:id|name))?|uid|email|phone|mobile|server|database)", re.I
)

_AUTH_OBJECTS = frozenset({"auth", "authentication", "credentials", "credential", "user", "account", "login"})
_HEADERS = frozenset({"headers", "requestheaders", "responseheaders", "httpheaders"})
_CARRIERS = frozenset(
    {"value", "values", "v", "raw", "key", "ticket", "plaintext", "ciphertext", "data", "payload", "body"}
)
# 口令字典可能以任意业务名称标识不同密码，未知字段仍按口令处理。
_PASSWORD_PROPERTIES = frozenset({"algorithm", "policy", "metadata", "user", "username", "name", "id"})
_METRIC = re.compile(
    r"id|limit|offset|historylimit|(?:min|max)age|count|rows|page(?:size|count|number)?|status|total|version|(?:min|max)?(?:size|length)|retries|expiresin|ttl"
    r"|(?:is)?(?:expired|enabled|disabled|valid|configured|required)|isset|mustchange"
    r"|rotationdays|(?:last)?(?:changed|rotated|rotation)(?:at|by)?|(?:created|updated|expires)(?:at|by)"
)
_PROPERTY_SUFFIX = re.compile(r"(?:[_-](?:at|by|count|interval|enabled)|(?<=[a-z])(?:At|By|Count|Interval|Enabled))\Z")
_ASSIGNED_DOCUMENT = re.compile(r"([a-zA-Z_][a-zA-Z_0-9-]*)\s*[:=]\s*\Z")


def is_login_field(key: str, *, pwd_field: str = "PWD") -> bool:
    # 只有同时大写的 USER / PWD 适用环境变量语义。
    if key == "USER" and pwd_field in {"PWD", "OLDPWD"}:
        return False
    return bool(LOGIN_FIELD_RE.fullmatch(key))


def is_password_field(key: str) -> bool:
    return _normalize_field_name(key).endswith(_PASSWORD_SUFFIXES)


def candidate_kind(normalized: str) -> str:
    """按字段名预筛。严格字段统一用 credential，歧义字段用归一化键名，普通字段不读取值。"""
    if normalized in _EXCLUDED_FIELD_NAMES:
        return ""
    if normalized.endswith(_STRICT_SUFFIXES):
        return "credential"
    return normalized if normalized.endswith(AMBIGUOUS_SUFFIXES) else ""


def is_credential_container(key: str) -> bool:
    return candidate_kind(_normalize_field_name(key)) == "credential"


def is_state_field(key: str) -> bool:
    return bool(_STATE_FIELD_RE.search(key))


def assigned_field(text: str, start: int, cursor: int = 0) -> str:
    """提取紧邻当前值的赋值字段，限制回看范围。"""
    label = _ASSIGNED_DOCUMENT.search(text[max(cursor, start - 128) : start])
    return label[1] if label else ""


def is_property(field: str) -> bool:
    return _normalize_field_name(field) in _PASSWORD_PROPERTIES or is_metadata(field)


def is_metadata(field: str) -> bool:
    """数值型状态和业务统计不因碰巧等于短口令而被替换。"""
    return (
        bool(_METRIC.fullmatch(_normalize_field_name(field)))
        or is_state_field(field)
        or bool(_PROPERTY_SUFFIX.search(field))
    )


def field_name(key: str, siblings: Mapping[str, Any]) -> str:
    """在进入 value 前解析键值对的标签，让数组和内层对象继承相同的字段语义。"""
    if _normalize_field_name(key) == "value":
        for label in (siblings.get("name"), siblings.get("key")):
            if isinstance(label, str) and is_credential_container(label):
                return label
    return key


def _carries_credential(parents: tuple[str, ...], name: str) -> bool:
    """只沿可承载凭据的字段回溯。工单号和行键仅在下载上下文中作为凭据。"""
    if name not in _CARRIERS:
        return False
    for ancestor in reversed(parents):
        if is_credential_container(ancestor):
            return True
        if ancestor not in _CARRIERS:
            return ancestor == "download" and name in {"ticket", "key"}
        if ancestor in {"ticket", "key"}:
            name = ancestor
    return False


def resolve_field(path: tuple[str, ...], siblings: Mapping[str, Any]) -> str:
    """沿已解析同级标签的非空路径查找受保护字段，保留原始大小写以区分 PWD 的语义。"""
    parents = tuple(map(_normalize_field_name, path[:-1]))
    parent = ""
    for index, ancestor in enumerate(parents):
        if ancestor == "xbkapiauthorization" or (ancestor == "authorization" and parent in _HEADERS):
            return path[index]
        if is_password_field(ancestor) and not is_property(path[index + 1]):
            return "password"
        parent = ancestor

    name = _normalize_field_name(path[-1])
    if name == "pwd" and (
        parent in _AUTH_OBJECTS or any(is_login_field(k, pwd_field=path[-1]) for k in siblings if isinstance(k, str))
    ):
        return "password"
    if parent == "authorization" and name in {"bearer", "basic"}:
        return "authorization"
    return "credential" if _carries_credential(parents, name) else path[-1]
