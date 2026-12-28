# -*- coding: utf-8 -*-
"""aidev_agent.packages.security.command.command_parser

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

AST 遍历器、共享预算与有限词法（**不做解析之外的字符串预处理**）。

本模块的职责边界：

- :func:`walk_nodes` 只消费**已经解析**的 bashlex 节点，用显式迭代栈（不用递归）
  遍历规范子边，填写调用方创建的 :class:`WalkResult`，按节点/深度计费；
- :class:`WalkBudget` 由调用方（``command_security``）创建并在 root 与全部子脚本文本
  之间**共享**；它不持有、也不调用 parser；
- :func:`analyze_command_invocation` 区分查询、包装命令和解释器调用。Shell 使用显式选项表
  定位静态脚本文本 / 静态文件操作数 / 动态或不支持调用——不做「跳过任意 ``-`` 开头参数」
  的猜测，也不因本机未安装某 shell 而改变 SDK 判定策略。

**本模块拥有 4 条 ``budget:<kind>`` 预算 rule_id 的命名**：私有映射
``_BUDGET_RULE_IDS`` 是唯一产出方（:func:`_budget_exceeded` 是唯一命名入口），
公开只读快照经 :func:`budget_rule_ids` 给出——映射本身不导出。

**本模块不产出任何规则**：10 条 ``syntax:*`` / ``ast:*`` 结构规则归
:mod:`command_syntax_rules` 所有，危险名录归 :mod:`command_blocklist` 所有。本模块只
提供它们所需的遍历 / 词法 / 名字解析口径（``walk_nodes`` / ``classify_word`` /
``effective_command_name`` / ``has_unmodeled_execution`` 等）。

本模块不重新解析任何已解析结构，也不把 word 拼回字符串执行；唯一的字符串切面是
``source.text[pos[0]:pos[1]]``（保留原始引号/转义，供局部语法守卫使用）。

上层 ``packages/security`` 依赖约束不变：只用标准库 / 第三方 bashlex / 本包模块。
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any

import bashlex.ast as bashast

from .command_definitions import (
    AnalysisFailure,
    CommandSource,
)
from .command_wrappers import WRAPPER_NAMES, inner_command_index, is_command_lookup

# 本模块作为数据模块不跑导入期不变量自检：跨模块完备性只能在同时看得见规则全集
# 与 ``command_definitions`` 文案登记表的聚合点 ``command_security`` 调用
# ``command_rule_validation.assert_rule_invariants`` 判定。


# ========== 异常 ==========


class UnsupportedAstError(Exception):
    """遇到未建模的 AST 结构（未知 kind / 非法子边形状）时抛出。

    仅用于「结构未建模」，不得把所有 ``ValueError`` 一律冒充 unknown kind；
    解析失败与规则实现失败各有独立的分类边界（见 ``command_security``）。
    """


class CommandBudgetExceeded(Exception):
    """预算（长度 / 节点 / 深度 / 再解析深度）超限时抛出。"""

    def __init__(self, rule_id: str, detail: str) -> None:
        super().__init__(f"{rule_id}: {detail}")
        self.rule_id = rule_id
        self.detail = detail


#: 预算阶梯的 ``kind -> rule_id`` 映射，**由 :class:`AnalysisFailure` 派生**
#: （id 的唯一真源是枚举，避免映射与枚举脱钩漂移）。
#:
#: 本模块是这 4 条 id 的**唯一产出方**（:func:`_budget_exceeded` 是唯一命名入口）。
#: ``budget:recursion`` **不在**此处：它由 ``command_security`` 在 ``RecursionError``
#: 处直接抛，不经本映射（其 id 是 ``AnalysisFailure.BUDGET_RECURSION``）。
#:
#: 键是短名（``max_nodes`` 等），值与报告中的 ``struct.rule_id`` **逐字相同**
#: （由本模块的导入期自检 + 测试共同看守）。
#:
#: **模块私有**：唯一真源在此，公开只读快照走 :func:`budget_rule_ids`。
_BUDGET_RULE_IDS: dict[str, str] = {
    AnalysisFailure.BUDGET_MAX_COMMAND_LENGTH.value.removeprefix("budget:"): (
        AnalysisFailure.BUDGET_MAX_COMMAND_LENGTH.value
    ),
    AnalysisFailure.BUDGET_MAX_NODES.value.removeprefix("budget:"): AnalysisFailure.BUDGET_MAX_NODES.value,
    AnalysisFailure.BUDGET_MAX_DEPTH.value.removeprefix("budget:"): AnalysisFailure.BUDGET_MAX_DEPTH.value,
    AnalysisFailure.BUDGET_MAX_REPARSE_DEPTH.value.removeprefix("budget:"): (
        AnalysisFailure.BUDGET_MAX_REPARSE_DEPTH.value
    ),
}


def _budget_exceeded(kind: str, detail: str) -> CommandBudgetExceeded:
    """按 ``budget:<kind>`` 形状构造预算异常（rule_id 命名唯一入口）。"""
    return CommandBudgetExceeded(_BUDGET_RULE_IDS[kind], detail)


def budget_rule_ids() -> frozenset[str]:
    """4 条预算阶梯的 ``budget:<kind>`` rule_id 集合（``budget:recursion`` 不含）。

    公开接口是**函数**而非模块级 dict：调用方只能拿到不可变快照，
    无法就地篡改 id 映射（``_is_pure_budget_rejection`` 的集合代数需要这个集合，
    但不需要、也不应获得写权限）。
    """
    return frozenset(_BUDGET_RULE_IDS.values())


#: 导入期自检（``# pragma: no cover``）：私有映射的 id 集合必须**逐字等于**
#: ``AnalysisFailure`` 的 4 个预算阶梯成员。
#:
#: 漂移后果：``_BUDGET_RULE_IDS`` 的 id 若与枚举脱钩，``CommandBudgetExceeded.rule_id``
#: 与报告 ``rule_id`` 不再相同 → 预算拒绝无法归因。把自检放在枚举旁，使「加一个预算
#: 档位却忘了同步映射」在**导入期**就 fail-loud。
if set(_BUDGET_RULE_IDS.values()) != {  # pragma: no cover - 导入期自检
    AnalysisFailure.BUDGET_MAX_COMMAND_LENGTH.value,
    AnalysisFailure.BUDGET_MAX_NODES.value,
    AnalysisFailure.BUDGET_MAX_DEPTH.value,
    AnalysisFailure.BUDGET_MAX_REPARSE_DEPTH.value,
}:
    raise AssertionError(
        "_BUDGET_RULE_IDS 的 budget id 集合与 AnalysisFailure 的 4 个预算阶梯成员不一致——"
        "预算 id 的唯一真源是 AnalysisFailure 枚举（漂移会让预算拒绝无法归因）。"
    )


# ========== 共享预算 ==========


@dataclass
class WalkBudget:
    """跨 root 与全部子脚本共享的请求级预算。

    四项上限必填（由调用方从 :class:`SecurityCommandSettings` 解析后传入，默认值
    只在模型字段处定义一处）。计数语义：

    - ``used_chars``：累计**未经 strip** 的 source 文本字符数（root + 每个脚本文本）；
    - ``used_nodes``：累计规范子边可达的真实节点数（fd 数字等非节点不计数）；
    - 每 source 的 AST 顶层根深度为 1，子边 +1；
    - ``reparse_depth``：根脚本为 0，每层包装和每段内联 Shell 子脚本各增加 1，独立于 AST 深度。

    「等于上限」允许，「超过上限」才抛 :class:`CommandBudgetExceeded`。
    """

    max_command_length: int
    max_nodes: int
    max_depth: int
    max_reparse_depth: int
    used_chars: int = 0
    used_nodes: int = 0

    def check_reparse_depth(self, reparse_depth: int) -> None:
        """包装层和脚本共享深度限制，已有参数节点不重复计费。"""
        if reparse_depth > self.max_reparse_depth:
            raise _budget_exceeded(
                "max_reparse_depth",
                f"脚本再解析深度 {reparse_depth} 超过上限 {self.max_reparse_depth}",
            )

    def before_parse(self, text: str, reparse_depth: int) -> None:
        """先查深度，再累计本次解析的脚本文本长度。"""
        self.check_reparse_depth(reparse_depth)
        self.used_chars += len(text)
        if self.used_chars > self.max_command_length:
            raise _budget_exceeded(
                "max_command_length",
                f"累计字符数 {self.used_chars} 超过上限 {self.max_command_length}",
            )

    def charge_node(self, depth: int) -> None:
        """遍历到一个真实节点：先查深度，再累计节点数。"""
        if depth > self.max_depth:
            raise _budget_exceeded("max_depth", f"结构深度 {depth} 超过上限 {self.max_depth}")
        self.used_nodes += 1
        if self.used_nodes > self.max_nodes:
            raise _budget_exceeded("max_nodes", f"节点数 {self.used_nodes} 超过上限 {self.max_nodes}")


# ========== 遍历产物 ==========


@dataclass
class CommandEntry:
    """source 内一个实际命令（有第一个 word 的 ``CommandNode``）。"""

    source_id: int
    entry_id: int
    node: Any
    name_word: Any
    argument_words: list[Any] = field(default_factory=list)
    pipeline_id: int | None = None
    pipeline_index: int = 0
    # 保留各层的原始参数，供外层限制和审计使用。所有层共享同一个 AST 节点和 entry_id。
    wrappers: tuple[CommandEntry, ...] = ()
    lookup_name: str | None = None

    @property
    def layers(self) -> tuple[CommandEntry, ...]:
        """实际命令在首位，其后保留从外到内的包装层。"""
        return (self, *self.wrappers)

    @property
    def original(self) -> CommandEntry:
        return self.wrappers[0] if self.wrappers else self


@dataclass
class SyntaxNode:
    """语法位置记录（``parameter`` 附带 quote context）。"""

    source_id: int
    node: Any
    owner_entry_id: int | None = None
    context: str = ""


@dataclass
class PipelineRecord:
    """同一执行上下文中的 pipeline（stage/pipe 有序关系）。"""

    source_id: int
    pipeline_id: int
    stages: list[Any] = field(default_factory=list)
    pipes: list[Any] = field(default_factory=list)
    stage_entries: list[list[int]] = field(default_factory=list)


@dataclass
class WalkResult:
    """一次 source 遍历的完整 inventory。"""

    source: CommandSource = field(default_factory=lambda: CommandSource(0, None, None, ""))
    entries: list[CommandEntry] = field(default_factory=list)
    syntax_nodes: list[SyntaxNode] = field(default_factory=list)
    pipelines: list[PipelineRecord] = field(default_factory=list)
    reparse_depth: int = 0  # 当前 source 继承的解析深度，不随同级命令的包装层数改变。

    @cached_property
    def invocations(self) -> tuple[tuple[CommandEntry, CommandInvocation], ...]:
        """遍历完成后按 source 解析一次，供各规则和子脚本收集共用。"""
        return tuple((entry, analyze_command_invocation(entry, source=self.source)) for entry in self.entries)


# ========== 遍历 ==========

_LIST_LIKE = ("list", "pipeline", "command", "if", "for", "while", "until", "function")
_LEAF_KINDS = ("tilde", "heredoc", "reservedword", "operator", "pipe")


def _stage_entry(stage_key: tuple[int, int] | None) -> int | None:
    """栈上的 stage identity 是 ``(pipeline_id, stage_index)``；SyntaxNode 只记录 pipeline_id。"""
    return stage_key[0] if stage_key is not None else None


def _children(node: Any) -> list[Any]:
    """按 bashlex 规范子边返回子节点（顺序即本地 API 顺序）。

    - ``function`` **只走 parts**（body 已包含在 parts 中，恰好到达一次）；
    - ``compound`` 走 ``list`` 再 ``redirects``；
    - ``word`` / ``assignment`` 走 ``parts``；
    - ``redirect`` 仅在 ``output`` 是节点时访问 output，再访问存在的 ``heredoc``；
    - ``parameter`` 无规范子边（本地 bashlex 的 ``${...}`` 分支不递归建模内部结构）。
    """
    kind = node.kind
    if kind in _LIST_LIKE:
        return list(getattr(node, "parts", ()) or ())
    if kind == "compound":
        return list(getattr(node, "list", ()) or ()) + list(getattr(node, "redirects", ()) or ())
    if kind in ("word", "assignment"):
        return list(getattr(node, "parts", ()) or ())
    if kind == "redirect":
        children: list[Any] = []
        output = getattr(node, "output", None)
        if isinstance(output, bashast.node):
            children.append(output)
        heredoc = getattr(node, "heredoc", None)
        if isinstance(heredoc, bashast.node):
            children.append(heredoc)
        return children
    if kind in ("commandsubstitution", "processsubstitution"):
        command = getattr(node, "command", None)
        return [command] if isinstance(command, bashast.node) else []
    if kind == "parameter" or kind in _LEAF_KINDS:
        return []
    raise UnsupportedAstError(f"未知 AST 节点类型: {kind!r}")


def walk_nodes(
    nodes: Iterable[Any],
    *,
    source: CommandSource,
    budget: WalkBudget,
    result: WalkResult,
) -> None:
    """遍历**已解析**的 ``nodes``，把 inventory 填入调用方创建的 ``result``。

    使用显式迭代栈（不递归），因此不会与 bashlex 的 Python 递归叠加；遍历中途抛出
    ``CommandBudgetExceeded`` / ``UnsupportedAstError`` 时，**已经收集的 inventory
    仍然保留**，调用方据此保留已归因的结果（``result.entries`` 不被清空）。

    该函数不 parse、不调 ``validate_command``、不合成 wrapper 内的 CommandNode。
    """
    stack: list[tuple[Any, int, tuple[int, int] | None]] = []
    for root in reversed(list(nodes)):
        stack.append((root, 1, None))

    next_entry_id = len(result.entries)
    next_pipeline_id = len(result.pipelines)

    # 整串各位置的引号状态一次算好（O(n)），供每个 parameter 直接查表，
    # 避免逐点从 0 重扫。
    quote_states = _quote_context_map(source.text)

    while stack:
        node, depth, stage_key = stack.pop()
        budget.charge_node(depth)
        kind = node.kind

        in_entry: int | None = None

        if kind == "command":
            entry = _build_command_entry(node, source.source_id, next_entry_id)
            if entry is not None:
                next_entry_id += 1
                if stage_key is not None:
                    entry.pipeline_id = stage_key[0]
                    entry.pipeline_index = stage_key[1]
                result.entries.append(_unwrap_entry(entry, source.text, budget, result.reparse_depth))
                in_entry = entry.entry_id
            for part in node.parts:
                result.syntax_nodes.append(SyntaxNode(source_id=source.source_id, node=part, owner_entry_id=in_entry))
        elif kind == "parameter":
            # 记录 parameter 及其**所属词**的 quote context。扫描范围由
            # ``command_syntax_rules._scan_span`` 按 context + ``_delimiter_boundaries``
            # 二分自算，此处不下传词范围。
            result.syntax_nodes.append(
                SyntaxNode(
                    source_id=source.source_id,
                    node=node,
                    owner_entry_id=stage_key[0] if stage_key is not None else None,
                    context=quote_states[node.pos[0]] if node.pos[0] < len(quote_states) else "plain",
                )
            )
        elif kind == "pipeline":
            pipeline = PipelineRecord(source_id=source.source_id, pipeline_id=next_pipeline_id)
            next_pipeline_id += 1
            stages = [part for part in node.parts if part.kind != "pipe"]
            pipeline.pipes = [part for part in node.parts if part.kind == "pipe"]
            for stage in stages:
                pipeline.stages.append(stage)
            result.pipelines.append(pipeline)
            # pipe 节点本身也要进入语法 inventory（|& 规则依赖它）。
            for part in pipeline.pipes:
                result.syntax_nodes.append(
                    SyntaxNode(source_id=source.source_id, node=part, owner_entry_id=_stage_entry(stage_key))
                )
            # 反向入栈：stage 与其自身子上下文共用同一 pipeline identity。
            # 同时为每个 stage 上的条目记录 stage 序号（不跨 source、不从展平邻接推断）。
            stage_index = 0
            for part in reversed(node.parts):
                if part.kind == "pipe":
                    continue
                stack.append((part, depth + 1, (pipeline.pipeline_id, len(pipeline.stages) - 1 - stage_index)))
                stage_index += 1
            continue
        elif kind == "compound":
            for redirect in node.redirects:
                result.syntax_nodes.append(SyntaxNode(source_id=source.source_id, node=redirect, owner_entry_id=None))
        elif kind in ("operator", "pipe"):
            # 语法位置记录：供「后台 &」「|&」等无条件节点限制使用。
            result.syntax_nodes.append(
                SyntaxNode(source_id=source.source_id, node=node, owner_entry_id=_stage_entry(stage_key))
            )
        elif kind in ("commandsubstitution", "processsubstitution"):
            # 记录**已建模**的替换节点：parameter 守卫可直接查这些位置判断
            # ``$(...)`` / ``<(...)`` 是否已由 bashlex 建模，无需对每个 parameter 重新 parse。
            result.syntax_nodes.append(
                SyntaxNode(source_id=source.source_id, node=node, owner_entry_id=_stage_entry(stage_key))
            )

        children = _children(node)
        # 反向入栈，保证 DFS 顺序与本地 API 顺序一致（稳定输出）。
        # stage 归属沿 list/compound/if/for/while/until 向下继承；进入独立
        # substitution 时重置（其内部命令不并入外层 stage）。
        child_stage = stage_key
        if kind in ("commandsubstitution", "processsubstitution"):
            child_stage = None
        for child in reversed(children):
            stack.append((child, depth + 1, child_stage))

    # 遍历完成后统一按真实节点关系计算每个 pipeline 的 stage → entry 映射：
    # 此时 entries 已全部就位，且 entry 自带 pipeline_id（创建时由继承的 stage 决定）。
    _index_all_pipelines(result)


def _build_command_entry(node: Any, source_id: int, entry_id: int) -> CommandEntry | None:
    """从 ``command`` 节点提取命令名 word 与参数 words（跳过 leading assignment/redirect）。"""
    words: list[Any] = []
    for part in node.parts:
        if getattr(part, "kind", None) == "word":
            words.append(part)
    if not words:
        return None
    return CommandEntry(
        source_id=source_id,
        entry_id=entry_id,
        node=node,
        name_word=words[0],
        argument_words=list(words[1:]),
    )


def _index_all_pipelines(result: WalkResult) -> None:
    """按真实节点关系为每个 pipeline 计算 stage → entry_id 映射。

    stage 的「可能命令集合」沿 list / group / subshell / 条件 / 循环向下继承；
    内嵌 pipeline（有独立上下文）、substitution（跨 source/替换）与函数定义体
    （不等同当前 stage 执行）不计入。stage 内部的分号不切断共同管道上下文。

    节点 → entry_id 的解析走 :func:`_entry_ids_by_node_id` 构建的 O(1) 身份映射，
    在 pipeline 循环**之前**只建一次；若在 stage 循环内逐节点线性扫描 ``result.entries``，
    复杂度会退化为 ``Σ(各 stage 节点数 × entries 数)``。
    """
    mapping = _entry_ids_by_node_id(result)
    for pipeline in result.pipelines:
        stage_ids: list[list[int]] = []
        for stage in pipeline.stages:
            ids: list[int] = []
            stack = [stage]
            while stack:
                current = stack.pop()
                kind = current.kind
                if kind == "command":
                    entry_id = mapping.get(id(current))
                    if entry_id is not None and entry_id not in ids:
                        ids.append(entry_id)
                    stack.extend(reversed(_children(current)))
                    continue
                if kind in ("commandsubstitution", "processsubstitution", "pipeline", "function"):
                    continue
                stack.extend(reversed(_children(current)))
            stage_ids.append(sorted(ids))
        pipeline.stage_entries = stage_ids


def _entry_ids_by_node_id(result: WalkResult) -> dict[int, int]:
    """``id(node) -> entry_id`` 身份索引：构建 O(n)，查表 O(1)。

    用 ``id()`` 而非节点对象作 key：bashlex 的 ``node`` 自定义了按 ``__dict__``
    比较的 ``__eq__``/``__hash__``，故 ``{node: ...}`` 会合并内容相同的节点，
    破坏身份语义（等值节点会被静默合并成一条，见 :func:`_index_all_pipelines` 的查表口径）。

    GC 安全性：本映射在调用方内构建并只在该调用方内消费，期间 ``result.entries``
    持有全部 ``entry.node`` 的强引用，无 key 节点可能在映射存续期内被回收。
    """
    return {id(entry.node): entry.entry_id for entry in result.entries}


# ========== 有限词法（静态 / 动态判定与局部守卫）==========


def _quote_context(text: str, index: int) -> str:
    """从 ``text`` 起点扫描到 ``index``，返回进入该位置时的有限词法状态。

    状态取值：``plain``（未引用）/ ``single``（单引号）/ ``double``（双引号）。
    未引用区反斜杠保护下一字符；双引号内反斜杠只保护 shell 规定的一组字符
    （``$ `` ` `` `` `` ` ``、``"``、``\\`` 及换行），其余字符的原样反斜杠不是转义。
    """
    # 单点查询复用整串预计算（线性一次）。
    return _quote_context_map(text)[index]


def _quote_context_map(text: str) -> list[str]:
    """返回 ``text`` 中**每个下标处**进入时的有限词法状态（单次左到右扫描）。

    ``result[index]`` 即 ``_quote_context(text, index)``（``index == len(text)`` 合法）。
    """
    n = len(text)
    states: list[str] = [""] * (n + 1)
    state = "plain"
    i = 0
    while i < n:
        # 当前位置（进入 i 之前）的状态；反斜杠跳步时，被跳过的下一位置沿用同状态。
        states[i] = state
        char = text[i]
        if state == "plain":
            if char == "\\":
                states[i + 1] = state
                i += 2
                continue
            if char == "'":
                state = "single"
            elif char == '"':
                state = "double"
        elif state == "single":
            if char == "'":
                state = "plain"
        elif state == "double":
            if char == "\\":
                nxt = text[i + 1] if i + 1 < n else ""
                if nxt in ("$", "`", '"', "\\", "\n"):
                    states[i + 1] = state
                    i += 2
                    continue
            elif char == '"':
                state = "plain"
        i += 1
    states[n] = state
    return states


@dataclass(frozen=True)
class Structure:
    """一段原文的静态性判定结果。"""

    kind: str
    """``static`` / ``dynamic`` / ``unsupported``。"""

    text: str
    """静态字面值（``static`` 时有效），或动态/不支持的原始片段。"""

    reason: str = ""


_BARE_WORD_RE = re.compile(r"[A-Za-z0-9_.\-+/:=@,%^]+")


def _word_source(source_text: str, word: Any) -> str:
    """取 word 在当前 source 内的原文片段（含引号/转义）。"""
    pos = getattr(word, "pos", None)
    if pos is None:
        return ""
    return source_text[pos[0] : pos[1]]


def classify_word(word: Any, source_text: str) -> Structure:
    """判定一个 word 在**执行位置**是否是静态可确定的字面值。

    静态判据（三条之一，且不含任何展开子节点）：

    1. 原文切片完全落在单引号内（``'...'``）；
    2. 原文切片由双引号包裹且内部无展开/转义（``"..."``）；
    3. 原文切片是**裸字面**：不含引号、反斜杠、``$``、反引号、glob 元字符
       （``*`` / ``?`` / ``[`` ) 与花括号扩展（``{``）。

    其余（ANSI-C / locale 引号、未引用 glob、反斜杠转义、参数/替换）一律
    :class:`Structure` ``dynamic``——即执行内容不确定，由策略决定 block 还是 review。
    """
    raw = _word_source(source_text, word)
    if not raw:
        return Structure("dynamic", raw, "无法定位命令名原文")
    if getattr(word, "parts", None):
        return Structure("dynamic", raw, "命令名含展开（参数/替换）")

    quoted = _quoted_literal(raw)
    if quoted is not None:
        return Structure("static", quoted)
    if _BARE_WORD_RE.fullmatch(raw):
        return Structure("static", raw)
    return Structure("dynamic", raw, "命令名不是静态可确定的字面值")


def _quoted_literal(raw: str) -> str | None:
    """整段被单/双引号包裹且内部无展开时返回去引号字面值，否则 ``None``。"""
    if len(raw) >= 2 and raw[0] == "'" and raw[-1] == "'" and "'" not in raw[1:-1]:
        return raw[1:-1]
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        inner = raw[1:-1]
        if any(ch in inner for ch in ("$", "`", "\\", '"')):
            return None
        return inner
    return None


def has_unmodeled_execution(source_text: str, start: int, end: int) -> tuple[bool, int]:
    """在 ``[start, end)`` 的未引用/双引号区间中查找未建模的执行开启符。

    返回 ``(是否命中, 命中位置)``。识别的开启符：``$(``（非单纯算术 ``$((``）、
    活动反引号、未引用的 ``<(`` / ``>(``。单引号区段内全部忽略（字面文本），
    未引用区的反斜杠保护下一字符，双引号内反斜杠只保护 shell 规定字符——
    双引号**不**抑制 ``$(`` 与反引号。

    调用方负责确认该位置是否已有同 source、同词上下文且开启位置精确相同的真实
    substitution 节点；本函数只做有限词法扫描。
    """
    state = _quote_context(source_text, start)
    i = start
    while i < end:
        char = source_text[i]
        if state == "plain":
            if char == "\\":
                i += 2
                continue
            if char == "'":
                state = "single"
            elif char == '"':
                state = "double"
            elif char == "$" and i + 1 < end and source_text[i + 1] == "(":
                if i + 2 < end and source_text[i + 2] == "(":
                    i += 3
                    continue  # 算术展开：本阶段不解析，但不属「未建模命令执行」
                return True, i
            elif char == "`" or char in "<>" and i + 1 < end and source_text[i + 1] == "(":
                return True, i
        elif state == "single":
            if char == "'":
                state = "plain"
        elif state == "double":
            if char == "\\":
                nxt = source_text[i + 1] if i + 1 < end else ""
                if nxt in ("$", "`", '"', "\\", "\n"):
                    i += 2
                    continue
            elif char == '"':
                state = "plain"
            elif char == "$" and i + 1 < end and source_text[i + 1] == "(":
                if i + 2 < end and source_text[i + 2] == "(":
                    i += 3
                    continue
                return True, i
            elif char == "`":
                return True, i
        i += 1
    return False, -1


# ========== 命令名规范化 / 脚本路径 ==========


def _normalize_command_name(raw_name: str) -> str:
    """规范化命令名：提取 basename、拒绝路径遍历、处理特殊形式。"""
    name = raw_name.strip()

    if not name:
        raise ValueError("空命令名")

    if ".." in name:
        raise ValueError(f"命令名包含路径遍历: {raw_name}")

    if name.startswith("/"):
        normalized = os.path.normpath(name)
        if ".." in normalized:
            raise ValueError(f"命令路径包含遍历: {raw_name}")
        return os.path.basename(normalized)

    if name.startswith(("./", "../")) or ("/" in name and not name.startswith("-")):
        normalized = os.path.normpath(name)
        if ".." in normalized:
            raise ValueError(f"命令路径包含遍历: {raw_name}")
        return os.path.basename(normalized)

    return name


# ========== 命令名与参数解析 ==========


def _unwrap_entry(entry: CommandEntry, source_text: str, budget: WalkBudget, reparse_depth: int) -> CommandEntry:
    """按 argv 逐层定位实际命令，保留原始 word、管道和来源。无法继续时停在未解析的包装层。"""
    name = effective_command_name(entry, source_text)
    if name not in WRAPPER_NAMES or any(part.kind == "assignment" for part in entry.node.parts):
        return entry
    values = [classify_word(word, source_text) for word in entry.argument_words]
    if any(value.kind != "static" for value in values):
        return entry
    args = [value.text for value in values]
    wrappers = []
    while name in WRAPPER_NAMES:
        raw = classify_word(entry.name_word, source_text).text
        if name in {"exec", "command"}:
            # Shell 内建只在当前 shell 可见，不把外部程序的同名参数当成内建。
            if raw != name or wrappers:
                break
            if is_command_lookup(name, args):
                return replace(entry, lookup_name=args[1])
        elif raw not in {name, f"/bin/{name}", f"/usr/bin/{name}"}:
            break
        i = inner_command_index(name, args)
        if i is None:
            break
        budget.check_reparse_depth(reparse_depth + len(wrappers) + 1)
        wrappers.append(entry)
        words = entry.argument_words
        entry = replace(entry, name_word=words[i], argument_words=words[i + 1 :])
        args = args[i + 1 :]
        name = effective_command_name(entry, source_text)
    return replace(entry, wrappers=tuple(wrappers)) if wrappers else entry


def effective_command_name(entry: CommandEntry, source_text: str) -> str | None:
    """对当前层的静态命令名做统一归一化。包装层在遍历时已解析。"""
    name = classify_word(entry.name_word, source_text)
    if name.kind != "static":
        return None
    try:
        return _normalize_command_name(name.text)
    except ValueError:
        return None


def _literal_args(entry: CommandEntry, source_text: str) -> list[str]:
    """取当前层的静态字面参数，动态参数不参与字面谓词。"""
    return [
        value.text
        for value in (classify_word(word, source_text) for word in entry.argument_words)
        if value.kind == "static"
    ]


def effective_command_args(entry: CommandEntry, source_text: str) -> list[str]:
    """与 effective_command_name 对应的参数，不混入其他包装层的选项。"""
    return _literal_args(entry, source_text)


def _check_script_path_allowed(script_path: str, allowed_dirs: list[str]) -> tuple[bool, str]:
    """检查脚本路径是否在允许的目录内（精确命中或子目录命中）。"""
    if not script_path:
        return False, "未指定脚本路径"

    normalized = os.path.normpath(script_path)

    if ".." in normalized:
        return False, f"脚本路径包含目录遍历: {script_path}"

    for allowed_dir in allowed_dirs:
        allowed_normalized = os.path.normpath(allowed_dir)
        if normalized == allowed_normalized:
            return True, ""
        if normalized.startswith(allowed_normalized + os.sep):
            return True, ""

    return False, f"脚本路径不在允许的目录内（允许: {', '.join(allowed_dirs)}）"


# ========== 命令调用分析 ==========

SHELL_NAMES: tuple[str, ...] = ("bash", "sh", "zsh")


@dataclass(frozen=True)
class CommandInvocation:
    """命令调用形态的静态分析结果。

    ``kind`` 取值：

    - ``none``：没有需要额外处理的调用形态；
    - ``script``：定位到静态脚本文本（**由 validate 排队 parse，adapter 不 parse**）；
    - ``script_path``：定位到静态脚本文件操作数（走脚本目录政策）；
    - ``stdin``：shell 无操作数且未用 ``-c``（读标准输入执行，执行源不在本阶段范围）；
    - ``dynamic``：Shell 脚本或选项值含未知展开；
    - ``wrapper``：包装命令的内层调用未建模；
    - ``interpreter_code``：解释器内联代码、标准输入或无法静态确定的参数；
    - ``unsupported``：调用形态未建模（如紧连 ``-cCONTENT``、缺脚本、缺选项值）。
    """

    kind: str
    text: str = ""
    target: str = ""
    detail: str = ""
    script_span: tuple[int, int] | None = None


_PYTHON_NAME = re.compile(r"python(?:[23](?:\.\d+)*)?")
_PYTHON_CODE_FLAGS = frozenset({"-c"})
_PYTHON_VALUE_OPTIONS = frozenset({"-X", "-W", "--check-hash-based-pycs"})
_INTERPRETER_QUERY_OPTIONS = frozenset({"--version", "--help", "-V"})
_INTERPRETER_CODE_FLAGS: dict[str, frozenset[str]] = {
    "perl": frozenset({"-e", "-E"}),
    "ruby": frozenset({"-e"}),
    "node": frozenset({"-e", "-p", "--eval", "--print"}),
    "php": frozenset({"-r"}),
    "lua": frozenset({"-e"}),
    "tclsh": frozenset({"-c"}),
    "osascript": frozenset({"-e"}),
}


def analyze_command_invocation(entry: CommandEntry, *, source: CommandSource) -> CommandInvocation:
    """分类当前层调用。动态命令名由命令规则处理，名称查询不会执行查询目标。"""
    name = effective_command_name(entry, source.text)
    if not name or entry.lookup_name is not None:
        return CommandInvocation("none")
    if name in WRAPPER_NAMES:
        return CommandInvocation("wrapper")
    if name in SHELL_NAMES:
        return _analyze_shell_invocation(name, entry.argument_words, source.text)
    if _PYTHON_NAME.fullmatch(name):
        return _analyze_python_invocation(entry.argument_words, source.text)
    flags = _INTERPRETER_CODE_FLAGS.get(name)
    if flags:
        return _analyze_interpreter_options(entry.argument_words, source.text, code_flags=flags)
    return CommandInvocation("none")


# 保留模块原有入口，已有调用方不需要同步改名。
ShellInvocation = CommandInvocation
analyze_shell_invocation = analyze_command_invocation


def _analyze_python_invocation(words: list[Any], source_text: str) -> CommandInvocation:
    """Python 的带值选项会消耗下一个参数，之后才可能出现脚本或内联代码。"""
    return _analyze_interpreter_options(
        words, source_text, code_flags=_PYTHON_CODE_FLAGS, value_options=_PYTHON_VALUE_OPTIONS
    )


def _analyze_interpreter_options(
    words: list[Any],
    source_text: str,
    *,
    code_flags: frozenset[str],
    value_options: frozenset[str] = frozenset(),
) -> CommandInvocation:
    """只检查解释器选项，首个脚本操作数之后的参数归脚本自身。"""
    skip_value = False
    for word in words:
        value = classify_word(word, source_text)
        if value.kind != "static":
            return CommandInvocation("interpreter_code")
        if skip_value:
            skip_value = False
            continue
        arg = value.text
        if arg == "-" or not arg:
            return CommandInvocation("interpreter_code")
        if arg == "--":
            return CommandInvocation("interpreter_code" if word is words[-1] else "none")
        if not arg.startswith("-") or arg in _INTERPRETER_QUERY_OPTIONS:
            return CommandInvocation("none")
        if arg in value_options:
            skip_value = True
            continue
        if arg.startswith("--"):
            if arg.partition("=")[0] in code_flags:
                return CommandInvocation("interpreter_code")
        elif any("-" + char in code_flags for char in arg[1:]):
            return CommandInvocation("interpreter_code")
    # 未找到脚本操作数，解释器可能从标准输入读取代码。
    return CommandInvocation("interpreter_code")


# 每个 shell 的显式选项表（不猜测「跳过任意 - 开头参数」）
_SHELL_OPTIONS: dict[str, dict[str, Any]] = {
    "bash": {
        "c_flag": True,
        "no_value": frozenset({"-l", "-x", "-e", "--noprofile", "--norc", "--login", "--verbose", "--errexit"}),
        "short_cluster": frozenset("clxe"),
        "value_options": frozenset({"-o", "-O", "--options"}),
        "c_before_dashdash_ok": False,
    },
    "sh": {
        "c_flag": True,
        "no_value": frozenset({"-e", "-x"}),
        "short_cluster": None,
        "value_options": frozenset({"-o", "-O", "--options"}),
        "c_before_dashdash_ok": False,
    },
    "zsh": {
        "c_flag": True,
        "no_value": frozenset({"-e", "-x"}),
        "short_cluster": None,
        "value_options": frozenset({"-o", "-O", "--options"}),
        "c_before_dashdash_ok": True,
    },
}


def _analyze_shell_invocation(name: str, words: list[Any], source_text: str) -> CommandInvocation:
    """解析 shell 调用 argv，定位静态脚本文本 / 静态文件操作数 / 动态或不支持形态。

    - 带值选项（``-o`` / ``-O`` / ``--options``）精确消耗其后一个 word；
    - ``-c`` 之后的 ``--`` 按已核验语义跳过（bash / sh）；zsh 的该额外形状标记 unsupported；
    - ``--`` 出现在 ``-c`` 之前时终止选项，后续 ``-c`` 视为文件操作数；
    - 已识别 ``-c`` 但缺少脚本 / 选项缺值 → ``unsupported``；
    - 静态判定用与执行位置相同的有限词法（未引用/引号/转义），**不做**去引号字符串重 parse。
    """
    spec = _SHELL_OPTIONS[name]
    index = 0
    c_seen = False
    options_terminated = False

    while index < len(words):
        word = words[index]
        raw = _word_source(source_text, word)
        literal = classify_word(word, source_text)
        if literal.kind == "static":
            raw = literal.text

        if not options_terminated and raw == "--":
            options_terminated = True
            index += 1
            continue

        if options_terminated:
            # ``--`` 之后：第一个静态 word 是文件操作数（`-c` 不再是选项）。
            if literal.kind == "static":
                return CommandInvocation("script_path", text=literal.text, target=literal.text)
            return CommandInvocation("dynamic", text=raw, detail="脚本操作数包含未知展开")

        if raw == "-c":
            c_seen = True
            index += 1
            if index < len(words) and classify_word(words[index], source_text).text == "--":
                if name == "zsh":
                    return CommandInvocation("unsupported", detail="zsh 的 `-c --` 形态未建模，无法确定脚本位置")
                index += 1
            if index >= len(words):
                return CommandInvocation("unsupported", detail="-c 缺少要执行的命令内容")
            script_word = words[index]
            script = classify_word(script_word, source_text)
            if script.kind != "static":
                return CommandInvocation(
                    "dynamic", text=_word_source(source_text, script_word), detail="脚本文本包含未知展开"
                )
            return CommandInvocation("script", text=script.text, target=script.text, script_span=words[index].pos)

        if raw in spec["value_options"]:
            if index + 1 >= len(words):
                return CommandInvocation("unsupported", detail=f"选项 {raw} 缺少取值")
            value = classify_word(words[index + 1], source_text)
            if value.kind != "static":
                return CommandInvocation("dynamic", text=raw, detail=f"选项 {raw} 的取值包含未知展开")
            index += 2
            continue

        if raw in spec["no_value"]:
            index += 1
            continue

        cluster = spec["short_cluster"]
        if cluster is not None and _is_short_cluster(raw, cluster):
            # 组合短选项（如 -lc/-xec）：含 c 时下一个 word 是脚本。
            if "c" in raw:
                c_seen = True
                index += 1
                if index >= len(words):
                    return CommandInvocation("unsupported", detail=f"选项 {raw} 中的 -c 缺少要执行的命令内容")
                script = classify_word(words[index], source_text)
                if script.kind != "static":
                    return CommandInvocation(
                        "dynamic", text=_word_source(source_text, words[index]), detail="脚本文本包含未知展开"
                    )
                return CommandInvocation("script", text=script.text, target=script.text, script_span=words[index].pos)
            index += 1
            continue

        if raw.startswith("-"):
            return CommandInvocation("unsupported", detail=f"选项 {raw} 未建模")

        if literal.kind == "static":
            return CommandInvocation("script_path", text=literal.text, target=literal.text)
        return CommandInvocation("dynamic", text=raw, detail="脚本操作数包含未知展开")

    if c_seen:
        return CommandInvocation("unsupported", detail="-c 缺少要执行的命令内容")
    # 输入流的来源不可静态证明，交由动态执行策略处置。
    return CommandInvocation("stdin")


def _is_short_cluster(raw: str, alphabet: frozenset[str]) -> bool:
    """判断是否为「由已知字母组成且含 ``c`` 的短选项簇」（如 ``-lc`` / ``-xec``）。"""
    if len(raw) < 3 or not raw.startswith("-") or raw.startswith("--"):
        return False
    letters = raw[1:]
    return all(letter in alphabet for letter in letters)
