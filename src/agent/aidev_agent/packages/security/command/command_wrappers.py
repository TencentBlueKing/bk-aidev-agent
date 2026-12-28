# -*- coding: utf-8 -*-
"""aidev_agent.packages.security.command.command_wrappers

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

静态包装命令的 argv 语法。返回内层命令在参数中的位置，无法确定时保留包装层。
"""

from __future__ import annotations

import re
from collections.abc import Callable

# 只接受不会改变程序查找或加载方式的明确赋值。其他变量和未知选项保留包装检查。
_LOCALE = re.compile(
    r"(?:LANG|LC_ALL|LC_CTYPE|LC_MESSAGES|LC_TIME|LC_NUMERIC)=(?:C|POSIX|[a-z]{2}_[A-Z]{2})(?:\.[Uu][Tt][Ff]-?8)?"
)
_DURATION = re.compile(r"[0-9]+(?:\.[0-9]+)?[smhd]?")


def _skip_separator(args: list[str], i: int = 0) -> int:
    return i + 1 if i < len(args) and args[i] == "--" else i


def _env(args: list[str]) -> int | None:
    i = _skip_separator(args)
    while i < len(args) and "=" in args[i]:
        if not _LOCALE.fullmatch(args[i]):
            return None
        i += 1
    return i


def _nice(args: list[str]) -> int:
    # 只支持默认调整或降低优先级的 0..19。
    if args[:1] == ["-n"] and len(args) > 1 and re.fullmatch(r"1?[0-9]", args[1]):
        return _skip_separator(args, 2)
    if args and re.fullmatch(r"(?:--adjustment=|-n)1?[0-9]", args[0]):
        return _skip_separator(args, 1)
    return _skip_separator(args)


def _ionice(args: list[str]) -> int:
    # 仅识别启动新进程的普通/空闲类，排除修改已有进程的模式。
    i = 0
    if args[:1] == ["-c"] and len(args) > 1 and args[1] in {"2", "3"}:
        i = 2
    elif args and args[0] in {"-c2", "-c3"}:
        i = 1
    if i and args[i - 1].endswith("2"):
        if args[i : i + 1] == ["-n"] and i + 1 < len(args) and re.fullmatch("[0-7]", args[i + 1]):
            i += 2
        elif i < len(args) and re.fullmatch("-n[0-7]", args[i]):
            i += 1
    return _skip_separator(args, i)


def _timeout(args: list[str]) -> int | None:
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in {"--preserve-status", "--foreground", "--verbose"}:
            i += 1
        elif arg == "-k" and i + 1 < len(args) and _DURATION.fullmatch(args[i + 1]):
            i += 2
        elif arg.startswith("--kill-after=") and _DURATION.fullmatch(arg.partition("=")[2]):
            i += 1
        else:
            break
    i = _skip_separator(args, i)
    return i + 1 if i < len(args) and _DURATION.fullmatch(args[i]) else None


def _stdbuf(args: list[str]) -> int | None:
    i = 0
    while i < len(args) and args[i][:2] in {"-i", "-o", "-e"}:
        stream = args[i][:2]
        size = args[i][2:]
        if not size and i + 1 < len(args):
            i += 1
            size = args[i]
        if not re.fullmatch("[0-9]+[KMG]?|L", size) or (stream == "-i" and size == "L"):
            return None
        i += 1
    return _skip_separator(args, i) if i else None


def _sudo(args: list[str]) -> int | None:
    i = 0
    while i < len(args):
        if args[i] in {"-n", "--non-interactive"}:
            i += 1
        elif args[i] in {"-u", "--user", "-g", "--group"}:
            if i + 1 >= len(args) or not args[i + 1] or args[i + 1].startswith("-"):
                return None
            i += 2
        else:
            break
    return _skip_separator(args, i)


_WRAPPER_PARSERS: dict[str, Callable[[list[str]], int | None]] = {
    "env": _env,
    "nice": _nice,
    "ionice": _ionice,
    "timeout": _timeout,
    "stdbuf": _stdbuf,
    "command": _skip_separator,
    "exec": _skip_separator,
    "sudo": _sudo,
}

WRAPPER_NAMES = frozenset(_WRAPPER_PARSERS) | {"builtin", "xargs", "su", "eval", "source", "."}


def is_command_lookup(name: str, args: list[str]) -> bool:
    """仅识别单个静态名字的查询，不能把查询目标当成需要执行的程序。"""
    return (
        name == "command"
        and len(args) == 2
        and args[0] in {"-v", "-V"}
        and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.+-]*", args[1]) is not None
    )


def inner_command_index(name: str, args: list[str]) -> int | None:
    """只在已知语法下消费选项。名字位置仍是选项、赋值或不明确的路径时不作推断。"""
    parser = _WRAPPER_PARSERS.get(name)
    if parser is None:
        return None
    i = parser(args)
    if i is None or i >= len(args):
        return None
    target = args[i]
    if ".." in target or not re.fullmatch(r"(?:(?:/usr(?:/local)?)?/s?bin/)?[a-zA-Z0-9_.+][a-zA-Z0-9_.+-]*", target):
        return None
    return i
