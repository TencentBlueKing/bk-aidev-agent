"""Hermes 0.23.6 ACP 单次编辑许可。仅校验提案，不替代操作系统文件隔离。"""

import re
import stat
from pathlib import Path

from acp.schema import FileEditToolCallContent, PermissionOption, ToolCallUpdate


def _safe_file(root: Path, path: str) -> bool:
    target = Path(path)
    if not root.is_absolute() or not target.is_absolute() or str(target) != path or not target.is_relative_to(root):
        return False
    parts = target.relative_to(root).parts
    if not parts or any(ord(c) < 32 or c in ",\\" for c in path):
        return False
    if any(
        p.startswith(".")
        or p.lower()
        in {
            "id_rsa",
            "id_ed25519",
            "id_ecdsa",
            "id_dsa",
            "authorized_keys",
            "credentials",
            "agents.md",
            "soul.md",
            "hermes.md",
            "secrets.json",
            "credentials.json",
        }
        or p.lower().endswith((".pem", ".key"))
        for p in parts
    ):
        return False
    try:
        if root.is_symlink() or not root.is_dir() or root.resolve(strict=True) != root:
            return False
        current = root
        for part in parts:
            current /= part
            try:
                info = current.lstat()
            except FileNotFoundError:
                return current == target
            if current == target:
                return stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            if not stat.S_ISDIR(info.st_mode):
                return False
    except (OSError, ValueError, RuntimeError):
        return False
    return False


def has_explicit_denial(options: list[PermissionOption]) -> bool:
    """只选择协议中明确的单次拒绝选项，不按标题或位置猜测。"""
    if not isinstance(options, list) or not all(isinstance(option, PermissionOption) for option in options):
        return False
    return [option.kind for option in options if option.option_id == "deny"] == ["reject_once"]


def can_edit(root: Path, call: ToolCallUpdate, options: list[PermissionOption]) -> bool:
    if not isinstance(call, ToolCallUpdate) or call.kind != "edit" or call.status != "pending":
        return False
    if (
        not re.fullmatch(r"edit-approval-[1-9][0-9]*", call.tool_call_id)
        or call.locations
        or call.raw_output is not None
    ):
        return False
    if not isinstance(options, list) or len(options) != 2 or not all(isinstance(o, PermissionOption) for o in options):
        return False
    if {(o.option_id, o.kind) for o in options} != {("allow_once", "allow_once"), ("deny", "reject_once")}:
        return False
    raw = call.raw_input
    if not isinstance(raw, dict) or set(raw) != {"tool", "arguments"} or not isinstance(raw["arguments"], dict):
        return False
    if not call.content or len(call.content) != 1 or not isinstance(call.content[0], FileEditToolCallContent):
        return False
    diff = call.content[0]
    args = raw["arguments"]
    # 多文件 V4A 只有拼接的展示路径，无法逐项核验，拒绝整个提案。
    if args.get("path") != diff.path or not _safe_file(root, diff.path):
        return False
    if raw["tool"] == "write_file":
        return set(args) == {"path", "content"} and args["content"] == diff.new_text
    if raw["tool"] != "patch" or set(args) - {"path", "old_string", "new_string", "replace_all", "mode"}:
        return False
    old, new = args.get("old_string"), args.get("new_string")
    replace_all = args.get("replace_all", False)
    return (
        args.get("mode", "replace") == "replace"
        and isinstance(old, str)
        and bool(old)
        and isinstance(new, str)
        and isinstance(replace_all, bool)
        and diff.old_text is not None
        and old in diff.old_text
        and diff.old_text.replace(old, new, -1 if replace_all else 1) == diff.new_text
    )
