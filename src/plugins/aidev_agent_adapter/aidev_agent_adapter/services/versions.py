import re
from importlib.metadata import version

PACKAGE = "aidev-agent-adapter"
CURRENT_VERSION = version(PACKAGE)
_VERSION = re.compile(
    r"(?P<major>0|[1-9][0-9]*)\.(?P<minor>0|[1-9][0-9]*)\.(?P<patch>0|[1-9][0-9]*)"
    r"(?:(?P<pre_type>a|b|rc)(?P<pre_num>0|[1-9][0-9]*))?"
)
_PRE_RANK = {"a": 0, "b": 1, "rc": 2}


def parse_version(raw: str | None) -> tuple[int, int, int, int, int] | None:
    """解析 x.y.z 及可选 a/b/rc 预发布版本号，非法值返回 None。"""
    if not isinstance(raw, str) or len(raw) > 32:
        return None
    match = _VERSION.fullmatch(raw)
    if match is None:
        return None
    pre_type = match.group("pre_type")
    pre_rank = _PRE_RANK[pre_type] if pre_type is not None else 3
    pre_num = int(match.group("pre_num")) if pre_type is not None else 0
    return (int(match.group("major")), int(match.group("minor")), int(match.group("patch")), pre_rank, pre_num)
