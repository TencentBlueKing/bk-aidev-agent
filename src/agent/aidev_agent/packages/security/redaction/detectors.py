# -*- coding: utf-8 -*-
"""aidev_agent.packages.security.redaction.detectors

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

**分层（``260915-0dr`` 合并 → 后续抽取至 ``redaction/utils.py``）**：

1. **PEM 原语 + 共享统计工具** 已抽取至 ``redaction/utils.py``（原 ``pem.py`` 与
   ``entropy.py`` 两层）：``normalize_label`` / ``classify_pem_label`` / ``PemBlock`` /
   ``iter_pem_blocks`` / ``shannon_entropy`` / ``char_class_count`` / ``classify_alphabet`` /
   形状判据 / ``is_pem_non_secret_span`` / ``is_base64_container_span`` 等。
2. **detector 类**（本模块）：依赖上述两层，经本模块顶部 import 消费。

**共享原语经本模块按名 re-export**（见顶部 import 与 ``__all__``），
故 ``from ...redaction.detectors import is_pem_non_secret_span`` 等既有导入面保持不变，
且与 ``utils`` 中是**同一对象**（``is`` 成立）—— 不存在实现副本。

``classify_pem_label`` 仍是 label 分类的**唯一**判据 —— ``PemDetector``（产 finding 侧，本模块）
与 ``is_pem_non_secret_span``（熵侧排除，``utils.py``）都只经它决定「要不要保留」。
二者共用同一实现是**结构性**保证：在任一侧重写一份 PEM 谓词会重现
**缺陷 7/8 的 fail-open 明文泄露漂移**（两份 PEM 分类实现分叉，CI 全绿也发现不了）。
该同一性由 ``tests/packages/security/test_detectors.py::TestMergedModuleIntegrity``
**常驻接管**（CI 每次运行；经 11 组植入实证判别力）。

字段语义集中在 fields，文本与结构化字段共用同一套值判据。PEM 和熵扫描共用的区间判据位于 utils。

**detector 类的定义顺序是硬约束**（``from __future__ import annotations`` 只延迟注解，
不延迟类体内的表达式求值）：
- ``DetectorRule`` 必须在 ``VendorTokenDetector`` 之前 ——
  后者的 ``_VENDOR_RULES`` 在**类体内立即调用** ``DetectorRule(...)``。
- ``RegisteredValue`` 必须在 ``RegisteredSecretDetector`` 之前
  （字段类型 + ``from_values`` 内 ``isinstance`` 检查）。

**共享原语（pem → entropy）与 detector 的定义顺序不再是同文件基线** ——
前两层已迁至 ``utils.py``；本模块与 ``utils`` 的跨模块引用全部位于函数体 / 方法体内
（延迟绑定），故任何排列都能 import 并正确运行。
固定此顺序只为可读性与便于逐行核对搬运完整性。

**依赖方向**：``packages.security`` 约定 —— 仅标准库 / pydantic / langchain_core /
``pydantic_models`` / 本包内模块；**禁止** ``core`` / ``services`` / ``api``。

**预筛选所有权（T-vq0，缺陷 3 根因防线）**：``could_match``
仍是 ``Detector`` 协议的一部分，但**调用方不再负责调用它** ——
每个 ``scan`` 的实现必须在自身开头调用一次自家的 ``could_match``
并在为 False 时立即返回 ``[]``。
``redaction.operations`` **不再显式调用** ``detector.could_match()``
（避免同一预筛选跑两遍，也让「新 detector 忘记接入预筛选」不可能因调用方遗漏而复现）。

结构化字段由 operations._Scan._detect_field 按本次配置处理。各检测器实例不保存配置。
文本检测器由 :func:`redaction.operations._detectors_for_scan` 按开关组装。
「扫什么」是本模块 detector 的职责，「这轮要不要跑」是组装方的决策 ——
把门控放在 detector 里会让同一份配置同时拥有「构造时忽略」与「运行期早退」
两条语义不同的路径，且关闭项仍会被构造、仍会出现在 ``_detectors_for_scan``
的返回列表里（列表长度与检测集合不再对应）。

公开接口：``Detector`` + 11 个 detector（见 ``__all__``），另含自 ``utils`` re-export 的
共享原语名。``DetectorRule`` / ``RegisteredValue`` 按名可导入
（它们是原**子模块**公开面），但**不进** ``__all__``。

**其余安全理由（逐条随实现保留）**：缺陷 1（query string 值吞掉 ``&``）/
缺陷 2（变量引用误判致真实 secret 漏报）/ 缺陷 3（``_KEY_VALUE_RE`` O(n²) 与预筛选缺失）/
缺陷 4（PEM 非秘密块被裸熵二次遮掉）/ 缺陷 5（``\\b`` 锚点丢弃数字前缀键）/
缺陷 D9（DSN / cookie / PEM 的结构保真）/ 缺陷 D10（短 ``Bearer`` 与 ``Basic`` 凭据漏检）/
T-06-10 ~ T-06-24 系列（ReDoS 有界量词、JWT 整体替换、变量引用例外等）/
T-06-12（ReDoS 防护）/ T-06-13（绝不重新序列化 URL）/ T-06-14（负例排除三层防线）/
T-06-15（JWT 三段 + 五段）/ T-06-17（源码模板例外）/ T-06-21（候选有界量词）/
T-06-22（裸熵独立 rule_id 便于校准）/ T-06-23（裸熵最低优先级不覆盖结构化证据）/
T-06-24（不读环境变量，阈值经构造参数注入；开关由组装方决定 —— detector 无 ``enabled``）/ T-urf-02（已知值显式注入，无模块级态）/
T-urf-03（partial 掩码阈值由 settings 派生）/ D-08（``data:`` / ``;base64,`` 容器硬排除）。
各条理由的完整正文见对应实现处的 docstring 与注释。
"""

from __future__ import annotations

import re
from collections import Counter, deque
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import ClassVar, Protocol
from urllib.parse import unquote

from aidev_agent.packages.security.redaction import fields
from aidev_agent.packages.security.redaction.findings import Finding

# 共享原语（PEM 解析 / 分类 + 统计工具）已抽取至 ``redaction/utils.py``。
# 此处按名 re-export，保持 ``from ...redaction.detectors import is_pem_non_secret_span``
# 等既有导入面不变（它们是原 pem/entropy 子模块的公开名，见下方 ``_SHARED_REEXPORTS``）。
from aidev_agent.packages.security.redaction.utils import (
    PemBlock,
    _normalize_field_name,
    char_class_count,
    classify_alphabet,
    classify_pem_label,
    is_base64_container_span,
    is_fixed_hex,
    is_monotonic_sequence,
    is_non_secret_field_value,
    is_pem_non_secret_span,
    is_placeholder_value,
    is_public_key_span,
    is_repetition,
    is_substantive_pem_body,
    is_uuid_like,
    iter_entropy_exempt_ranges,
    iter_pem_blocks,
    iter_unterminated_secret_pem_spans,
    normalize_label,
    shannon_entropy,
)
from aidev_agent.packages.security.redaction.utils import (
    is_credential_placeholder as _is_credential_placeholder,
)

# 显式 re-export 声明：上列名字中部分仅用于对外导入面（本模块自身不引用）。
# 通过 ``__all__`` 声明转出，既保持既有导入面（原 pem/entropy 子模块的公开名），
# 也锁定转出集合不被静默收窄。
__all__ = [
    # detector 协议
    "Detector",
    # 结构化协议 detector（按证据强度降序：pem 95 > headers/dsn 90 > jwt 88 > cookie/url 85）
    "PemDetector",
    "HeadersDetector",
    "DsnDetector",
    "DsnJdbcDetector",
    "JwtDetector",
    "CookieDetector",
    "UrlDetector",
    # 已注册值与厂商前缀
    "RegisteredSecretDetector",
    "VendorTokenDetector",
    # 上下文推断（严格字段 + 歧义字段评分）
    "AssignmentDetector",
    # 裸高熵兜底（最低优先级）
    "EntropyDetector",
    # 共享原语 re-export（实现已抽取至 ``redaction/utils.py``）
    "PemBlock",
    "char_class_count",
    "classify_alphabet",
    "classify_pem_label",
    "is_base64_container_span",
    "is_fixed_hex",
    "is_monotonic_sequence",
    "is_non_secret_field_value",
    "is_pem_non_secret_span",
    "is_placeholder_value",
    "is_public_key_span",
    "is_repetition",
    "is_substantive_pem_body",
    "is_uuid_like",
    "iter_pem_blocks",
    "iter_unterminated_secret_pem_spans",
    "normalize_label",
    "shannon_entropy",
]

# ===== 检测器（原 detectors.py 内容，260915-0dr 合并后紧随三层定义）=====


class Detector(Protocol):
    """检测器协议：廉价预筛选 + 原文 span 扫描。

    协议**不含**门控面：detector 不持有 ``enabled`` 一类的开关状态，
    是否参与本轮扫描由组装方（``operations._detectors_for_scan``）决定 —— 见模块头。
    """

    rule_id: str

    def could_match(self, text: str) -> bool:
        """廉价预筛选：文本是否可能命中（避免昂贵扫描）。

        实现约定：``scan`` 必须在自身开头调用本方法一次，为 False 时直接返回 ``[]``。
        """
        ...

    def scan(self, text: str) -> list[Finding]:
        """在原始文本上扫描，产出命中列表。"""
        ...


@dataclass(frozen=True)
class DetectorRule:
    """单条检测规则（正则 + 类型标签 + 优先级 + 前缀字面量）。

    Args:
        rule_id: 规则标识（如 ``vendor.openai``）。
        kind: 凭据类型标签（用于 typed sentinel）。
        regex: 编译后的正则。
        priority: 优先级（区间重叠合并时保留最高者）。
        hints: 该规则的前缀字面量（廉价预筛选用）。与 ``regex`` **同处一条规则**，
            修改正则时不会遗漏 —— 任何非空 ``hints`` 都必须能在自身 ``regex``
            的匹配结果中作为前缀出现。
    """

    rule_id: str
    kind: str
    regex: re.Pattern[str]
    priority: int
    hints: tuple[str, ...] = ()


class AssignmentDetector:
    """key=value 赋值检测器（严格字段 + 歧义字段评分）。

    路径 A —— 严格字段
        `_STRICT_FIELD_NAMES`：命中即脱敏，不走评分。
        命中 span 只覆盖值本体（不含 key 与分隔符、不含引号），替换后 password= 前缀保真
        同时让「同一值被 vendor detector 也命中」时的 span 合并自然正确。

    路径 B —— 歧义字段
        字段名归一化后以 key / token / secret 结尾：走**上下文评分**，score >= 4 触发。

    1. 严格字段豁免变量引用：严格字段本无评分流程
       password=$DB_PASSWORD / ${DB_PASSWORD} / os.getenv(...) 不被替换：源码配置模板不可被当作真实 secret 破坏
       故在严格路径命中后追加一次变量引用短路
       同理豁免被 `{` 边界截断的 f-string 前缀（password=f"{x}" → 值 `f`），见 :meth:`is_field_exempt`
    2. 优先使用形状判据而非熵：
       排除项的判据是纯 hex + 特定长度这一**形状**，不是熵
       实测 16 位 hex 在本仓库样本上熵可达 4.000 > 无门限 4.2 判据时的残余。
       但形状豁免是**召回取舍**而非单纯过滤，且**仅作用于歧义路径**（:meth:`_match_value` 的 -4）：
       那里字段名证据弱，GPG key ID / fingerprint 是主要误报面；
       严格要求字段路径（password / secret / api_key 等）以字段名高置信度为据，不做形状豁免 ——
       否则 password=01234567 这类低熵真值会被整体漏掉（实测 APP_PASSWORD=0123456789abcdef 原样泄露）。
       代价是 strict 路径下 password=<16 位纯 hex> 这类低熵真值也会被脱敏，误伤方向安全。

    评分：
    +2 长度>=24 / +2 熵达阈值 / +1 字符类别>=3 / +2 字段名以 key|token|secret 结尾；
    -4 UUID-ULID-KSUID-常见 digest-trace ID 形状 / -4 纯 hex 且长度 8/16/32/40（仅歧义路径）
    -3 变量引用（$TOKEN / ${TOKEN} / os.getenv(...) / process.env.X）

    性能：
        _KEY_VALUE_RE 的 key 前缀锚定为 (?<![A-Za-z0-9_-])[0-9]* —— 见该正则上方的因果说明，
        数字前缀由**捕获组之外**的 [0-9]* 消费，故 1password= 这类数字前缀键仍命中且线性。
        取真实 token 边界（禁止字母 / 数字 / 下划线 / 连字符）而非仅禁止字母，才能让
        「数字-字母交替」串（1a1a1a...）不在每个字母位重启贪心扫描。
        不用 \\b：\\b 在「数字后接字母」处无边界（1 与 p 同为 \\w）会静默丢弃 1password= / 9api_key= / 2secret=。
        该 detector 的 scan 入口另跑自家 could_match 预筛选，但**不能**依赖它掩盖正则自身的退化 ——
        任何含 = / : 的长文本都会通过预筛选并进入本正则。
    """

    rule_id: str = ""

    # 赋值检测优先级（低于 vendor 的 80、registered 的 100）：vendor 是厂商格式强证据，assignment 是上下文推断
    _ASSIGNMENT_PRIORITY: ClassVar[int] = 70

    # 歧义字段触发阈值（DESIGN §3.5 / CONTEXT D-04）
    _SCORE_THRESHOLD: ClassVar[int] = 4

    # 只读取有限后文，判定变量结束符和源码取值表达式。
    _VAR_REF_CONTEXT: ClassVar[int] = 64

    # 保留既有类访问方式。字段常量与判断函数均直接引用同一份定义。
    _STRICT_FIELD_NAMES = fields.STRICT_FIELD_NAMES
    _NORMALIZED_STRICT = fields.NORMALIZED_STRICT
    _AMBIGUOUS_SUFFIXES = fields.AMBIGUOUS_SUFFIXES
    is_login_field = staticmethod(fields.is_login_field)
    is_password_field = staticmethod(fields.is_password_field)
    is_credential_container = staticmethod(fields.is_credential_container)
    is_state_field = staticmethod(fields.is_state_field)

    _STATE_VALUES: ClassVar[frozenset[str]] = frozenset({"true", "false", "0", "1", "null"})
    # 限定普通目录的完整形状。单个 / 前缀也常见于密码，不能据此直接放行。
    _DIRECTORY_RE: ClassVar[re.Pattern] = re.compile(r"(?:/|[A-Za-z]:[\\/]|\\\\|(?:~|\.\.?)(?:[\\/]|\Z))[\w .\\/-]*")
    _LOGIN_CONTEXT_RE: ClassVar[re.Pattern] = re.compile(rf"(?:^|[\s,])({fields.LOGIN_FIELD_RE.pattern})\s*[:=]", re.I)
    _VARIABLE_RE: ClassVar[re.Pattern] = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*\})")

    # 先读同一行的键和分隔符，再按需读值。普通字段不吞掉嵌在值中的赋值。
    _KEY_PREFIX_RE: ClassVar[re.Pattern] = re.compile(
        r"""(?i)(?<![A-Za-z0-9_-])[0-9]*([A-Za-z_][A-Za-z0-9_-]*)(?:[ \t]*["'])?[ \t]*(?::=|[=:])[ \t]*["']?"""
    )
    _KEY_VALUE_RE: ClassVar[re.Pattern] = re.compile(
        _KEY_PREFIX_RE.pattern + r"""([^"'\s,;{}&#$]*\$[^"'\s,;&#]*|[^"'\s,;{}&#]+|(?=[&#])|(?<=["'])(?=[^\r\n"']))"""
    )
    # 裸值可能含多个 # 和 &。只在识别出下一对表单字段时切分 &。
    _LITERAL_TAIL_RE: ClassVar[re.Pattern] = re.compile(
        r"""(?=[#&][^"'\s,;])(?:[^"'\s,;&]|&(?![A-Za-z0-9_.%+\-]{1,64}=))+"""
    )
    _QUOTED_VALUE_RE: ClassVar[re.Pattern] = re.compile(
        r"""(?<=")(?:\\[^\r\n]|[^"\\\r\n])+(?=")|(?<=')(?:\\[^\r\n]|[^'\\\r\n])+(?=')"""
    )

    # f-string 截断形态：`password=f"{x}"` / `password=f'{x}'` / `password=f{x}` 的值被 `{`
    # （或 `{` 前的引号）截断成单个 `f` / `F`，值结束后的顺延片段以可选引号 + `{` 起始。
    # 这类 `f` 是 Python f-string 前缀而非凭据，必须豁免 —— 否则会被 strict 路径当作真实 secret 脱敏。
    # 注意：只豁免**恰好一个 f/F** 的值。通用形态 `^[A-Za-z_]+["']?\{` 会误伤
    # `password=abc{def}`（值 `abc` 是真实短凭据，`{` 只是字面量），故不用。
    _FSTRING_PREFIX_RE: ClassVar[re.Pattern] = re.compile(r"^[fF]['\"]?\Z")

    _ENV_LOOKUP_RE: ClassVar[re.Pattern] = re.compile(r"os\.getenv\s*\(|os\.environ\s*\[|process\.env\.")

    # 廉价预筛选：文本中须出现赋值分隔符（`=` / `:` 是 assignment 的必要子串）
    _HINT_RE: ClassVar[re.Pattern] = re.compile(r"[:=]")

    # header scheme 名：作为「authorization」字段的值时说明这是 header 结构，
    # 应由 headers detector 处理而非 assignment（否则会把 header 名替换掉）
    _HEADER_SCHEMES: ClassVar[frozenset[str]] = frozenset({"basic", "bearer", "digest", "negotiate"})

    @staticmethod
    def _split_var_ref(value: str, context: str = "") -> str:
        """源码调用可能在参数引号前截断，拼接有限后文补齐判断。"""
        return value + context

    @classmethod
    def _is_variable_reference(cls, value: str, context: str = "") -> bool:
        if value.startswith("$"):
            # 调用方已剥去成对的外层引号。花括号引用后只允许普通空格或行末。
            return bool(cls._VARIABLE_RE.fullmatch(value)) and (
                not value.startswith("${") or not context or context[0] in " \r\n"
            )
        return bool(cls._ENV_LOOKUP_RE.match(cls._split_var_ref(value, context)))

    @classmethod
    def field_kind(cls, key: str, value: str, *, context: str = "", quoted: bool = False, prefix: str = "") -> str:
        """结构化字段与赋值文本共享相同的预筛和内容判据。"""
        kind = fields.candidate_kind(_normalize_field_name(key))
        return cls._match_value(kind, key, value, context=context, quoted=quoted, prefix=prefix)

    @classmethod
    def _match_value(cls, kind: str, key: str, value: str, *, context: str, quoted: bool, prefix: str) -> str:
        if not kind or cls.is_field_exempt(key, value, context=context, quoted=quoted, prefix=prefix):
            return ""
        if kind == "credential":
            return kind

        # 歧义字段已在预筛时确认后缀，字段名证据固定为 2 分。
        score = 2
        score += 2 * (len(value) >= 24)
        score += 2 * (shannon_entropy(value) >= 4.2)
        score += int(char_class_count(value) >= 3)
        if is_uuid_like(value) or is_fixed_hex(value):
            score -= 4
        if cls._is_variable_reference(value, context):
            score -= 3
        return kind if score >= cls._SCORE_THRESHOLD else ""

    @classmethod
    def is_field_exempt(
        cls, key: str, value: str, *, context: str = "", quoted: bool = False, prefix: str = ""
    ) -> bool:
        """仅豁免与字段语义、值形态均吻合的情况。"""
        if prefix.endswith(("?", "&")) and value.startswith("%24"):
            # query 中的引用可能经过 URL 编码。只解码变量判定，不改变替换位置。
            return cls._is_variable_reference(unquote(value), context)
        if key in {"pwd", "PWD", "oldpwd", "OLDPWD"} and cls._DIRECTORY_RE.fullmatch(value):
            # 连接串中的 PWD 即使看似路径也属于凭据。
            if prefix.rstrip().endswith(";") or context.lstrip().startswith(";"):
                return False
            if any(
                cls.is_login_field(match[1], pwd_field=key)
                for segment in (prefix.rpartition("\n")[2], context.partition("\n")[0])
                for match in cls._LOGIN_CONTEXT_RE.finditer(segment)
            ):
                return False
            # 小写 pwd 缺少环境变量语义，/xxx 既可能是密码，也可能是单层目录。
            return key.isupper() or value == "/" or not value.startswith("/") or "/" in value[1:]
        if value.lower() in cls._STATE_VALUES and cls.is_state_field(key):
            return True
        if value.startswith("$"):
            return cls._is_variable_reference(value, context)
        if quoted:
            # 结构化字符串不能单凭常见示例词或 YAML 标签豁免。
            if value.lower() in {"null", "none", "nil", "undefined", "empty"}:
                return False
        else:
            if re.fullmatch(r"[A-Za-z_]\w*\(\)", value) and _normalize_field_name(key) == "getpassword":
                return True
            if cls._is_variable_reference(value, context):
                return True
            if cls._FSTRING_PREFIX_RE.match(value) and context.startswith(("{", "'{", '"{')):
                return True
        return _is_credential_placeholder(value)

    @classmethod
    def field_finding(cls, key: str, start: int, end: int, kind: str = "credential") -> Finding:
        return Finding(
            start=start,
            end=end,
            rule_id=f"assignment.{_normalize_field_name(key)}",
            kind=kind,
            confidence="medium",
            priority=cls._ASSIGNMENT_PRIORITY,
        )

    def could_match(self, text: str) -> bool:
        """廉价预筛选：文本含赋值分隔符 ``=`` 或 ``:`` 即可能命中。"""
        return isinstance(text, str) and self._HINT_RE.search(text) is not None

    def scan(self, text: str) -> list[Finding]:
        if not self.could_match(text):
            return []

        findings: list[Finding] = []
        consumed = 0
        query_spans = None
        for candidate in self._KEY_PREFIX_RE.finditer(text):
            if candidate.start() < consumed:
                continue
            key = candidate.group(1)
            normalized = _normalize_field_name(key)
            kind = fields.candidate_kind(normalized)
            if not kind:
                continue
            match = self._KEY_VALUE_RE.match(text, candidate.start())
            if not match:
                continue
            value = match.group(2)
            start, end = match.span(2)
            prefix = text[max(0, match.start() - self._VAR_REF_CONTEXT) : match.start()]
            quoted = self._QUOTED_VALUE_RE.match(text, start)
            if quoted:
                value = quoted.group()
                end = quoted.end()
            elif value in {"!vault", "!secret"} and text[match.end(1) : start].strip() == ":":
                continue
            elif not prefix.endswith(("?", "&", ";")):
                if tail := self._LITERAL_TAIL_RE.match(text, end):
                    value = text[start : tail.end()]
                    end = tail.end()
            if not value:
                continue
            offset = end + int(quoted is not None)
            kind = self._match_value(
                kind,
                key,
                value,
                context=text[offset : offset + self._VAR_REF_CONTEXT],
                quoted=quoted is not None,
                prefix=prefix,
            )
            if not kind:
                continue
            if normalized.endswith("authorization") and value.lower() in self._HEADER_SCHEMES:
                continue
            consumed = offset
            # 标准查询参数交由 URL 开关控制。只跳过完全重合的值，嵌套赋值和应用专有字段仍需检测。
            if prefix.endswith(("?", "&")):
                if query_spans is None:
                    query_spans = {(hit.start, hit.end) for hit in UrlDetector()._scan_url_query(text)}
                if (start, end) in query_spans:
                    continue
            findings.append(self.field_finding(key, start, end, kind))
        return findings


class CookieDetector:
    """Cookie / Set-Cookie 敏感名检测器（只替换敏感 cookie 的值）

    匹配 Cookie: / Set-Cookie: 头（大小写不敏感），按 `;` 切 pair，只对 cookie 名归一化后落在敏感集内的 pair 替换其值
    属性 pair（Secure / HttpOnly / SameSite / Path / Domain / Max-Age / Expires）一律不替换且保真。

    关键：按 `;` 切分而非按 `,`**:
        Set-Cookie 的 `Expires=Wed, 21 Oct 2026 07:28:00 GMT` 里含逗号
        若按 `,` 切会把它拆成两个半截 pair，破坏解析, 故 `Expires` 必须作为完整的一个属性 pair 处理。

    finding span 只覆盖 cookie 值本体（不含名、不含 `=`），替换后 ``session=[REDACTED:cookie]`` 保留 cookie 名。

    `kind` = `cookie`，`confidence="high"`，`priority=85`
    """

    rule_id: str = "cookie"

    # cookie 证据强度与 url 同级（85）：结构化但弱于 header/dsn 的完整协议形态
    _COOKIE_PRIORITY: ClassVar[int] = 85

    CONTAINER_NAMES = frozenset({"cookie", "cookies", "setcookie"})

    # 敏感 cookie 名（归一化后匹配）
    _SENSITIVE_NAMES: ClassVar[frozenset[str]] = frozenset(
        _normalize_field_name(name)
        for name in (
            "session",
            "sessionid",
            "session_id",
            "sid",
            "auth",
            "auth_token",
            "authtoken",
            "token",
            "access_token",
            "jwt",
            "csrf",
            "csrftoken",
            "xsrf",
            "xsrf_token",
        )
    )

    # 匹配 `Cookie:` / `Set-Cookie:` 到行尾（按 `;` 切分在代码中进行，
    # 避免 `Expires` 的逗号破坏解析）。
    #
    # 头名前缀边界为「行首 或 非标识符字符」：必须排除「字母 / 数字 / 下划线 / 连字符」，
    # 使 `mycookie` / `sessionCookie` 这类更长标识符不被误判为头名（负例），
    # 同时让序列化形态的定界符（引号 `"` `'`、方括号 `[`、花括号 `{`、尖括号 `<`、
    # 括号 `(`、等号 `=`、冒号 `:`、逗号 `,`、竖线 `|`）都能作为合法前缀 ——
    # 原先的 `(?:^|[\s;])` 只认空白与分号，导致 `"Cookie: ...` / `[Cookie: ...` /
    # `foo=Cookie: ...` 等形态静默漏报（安全缺陷）。
    # 注意：value 组仍为 `[^\r\n]+`（取到行尾），`Expires=Wed, 21 Oct ...` 依赖它不被逗号截断。
    _COOKIE_HEADER_RE: ClassVar[re.Pattern] = re.compile(
        r"(?i)(?:^|[^\w-])\s*Set-Cookie\s*:\s*([^\r\n]+)|(?:^|[^\w-])\s*Cookie\s*:\s*([^\r\n]+)"
    )

    # 单个 pair：`name=value`，**行首锚定**，值在「空白 / 分号 / 尾随定界符」处终止。
    #
    # 与旧的 `^\s*(name)\s*=\s*(value)\s*$`（要求整段恰好是一个 pair）的关键差别：
    # 旧式遇到尾随文本就整段不匹配，导致真实文本里的合法 cookie 被静默漏报：
    #   `Cookie: session=abc123 Cookie: token=xyz`   （同行第二个头）
    #   `Cookie: session=abc123\tCookie: token=xyz`  （制表符分隔）
    #   `Cookie: sid=abc123, token=xyz`              （逗号分隔）
    #   `curl -H Cookie: session=abc123 https://x`   （payload 之后的尾随文本）
    # 新式只要求 **段首** 是 `name=value`，值读到哪里由终止规则决定。
    #
    # 终止规则（RFC 6265 §4.1.1：cookie-value 不得含空白、双引号、逗号、分号）：
    # - 空白 / 分号 → 终止（故 `session=abc 123` 只取 `abc`）
    # - 逗号与 `"` `'` `` ` `` `>` `)` `]` `}` → 终止（尾随定界符不属于值）
    # - 引号包裹的值（`"v"` / `'v'`）按对解析，**span 只覆盖内层 v**，引号保真
    #
    # 注意 value 组用命名组：在 `(?:...|...)` 内 `\1` 会指回外层捕获组（name），
    # 并非引号本身 —— 必须用 `(?P=q)` 命名反向引用，否则引号分支永不匹配。
    _PAIR_RE: ClassVar[re.Pattern] = re.compile(
        r"""^\s*(?P<name>[^=;\s]+)\s*=\s*
            (?:
                (?P<q>["'])(?P<qv>[^;\s]*)(?P=q)      # 引号包裹：span 只取内层
              | (?P<bv>[^;\s"'`,>)\]}]+)              # 裸值：遇空白/分号/尾随定界符终止
            )""",
        re.VERBOSE,
    )

    @classmethod
    def is_sensitive_name(cls, name: object) -> bool:
        """同级标签可能缺失或为非字符串，只有字符串能作为 Cookie 名。"""
        return isinstance(name, str) and _normalize_field_name(name) in cls._SENSITIVE_NAMES

    @classmethod
    def field_finding(cls, start: int, end: int, *, rule_id: str = "cookie.pair") -> Finding:
        """结构化 Cookie 与文本头共用命中类型和优先级，保留各自的规则标识。"""
        return Finding(start, end, rule_id, "cookie", "high", cls._COOKIE_PRIORITY)

    def could_match(self, text: str) -> bool:
        """廉价预筛选：文本含 ``cookie``（大小写不敏感）。"""
        if not isinstance(text, str) or not text:
            return False
        return "cookie" in text.lower()

    def scan(self, text: str) -> list[Finding]:
        if not self.could_match(text):
            return []

        findings: list[Finding] = []
        for header in self._COOKIE_HEADER_RE.finditer(text):
            payload = header.group(1) if header.group(1) is not None else header.group(2)
            if not payload:
                continue
            base = header.start(1) if header.group(1) is not None else header.start(2)
            findings.extend(self._scan_pairs(payload, base))

        return findings

    def scan_header_value(self, value: str) -> list[Finding]:
        """JSON 结构已经提供 Cookie 头名，直接在原值中定位敏感区间。"""
        return self._scan_pairs(value, 0)

    def _scan_pairs(self, payload: str, base: int) -> list[Finding]:
        """按 ``;`` 切 pair，只对敏感 cookie 名的值产出 finding。

        Args:
            payload: header 值部分（``Cookie:`` 之后的整段）。
            base: ``payload`` 在原文本中的起始偏移。
        """
        findings: list[Finding] = []
        # 记录每个 pair 在 payload 内的偏移，用于精确 span
        offset = 0
        for segment in payload.split(";"):
            segment_start = offset
            offset += len(segment) + 1  # +1 为分号

            pair = self._PAIR_RE.match(segment)
            if pair is None:
                continue
            name = pair.group("name")
            # 引号包裹取内层（qv），裸值取 bv；两者恰好一个非 None
            quoted_value = pair.group("qv")
            value = quoted_value if quoted_value is not None else pair.group("bv")
            if not value:
                continue
            if not self.is_sensitive_name(name):
                continue

            # span 只覆盖值本体：引号包裹时跳过开引号（qv 的起点），引号保真。
            value_group = "qv" if quoted_value is not None else "bv"
            # 裸 Cookie 的右方括号是终止符，二次扫描时须识别完整的已有掩码。
            if value.startswith("[REDACTED") and is_placeholder_value(segment[pair.start(value_group) :].strip()):
                continue
            value_start = base + segment_start + pair.start(value_group)
            findings.append(self.field_finding(value_start, value_start + len(value), rule_id=self.rule_id))
        return findings


class DsnDetector:
    """DSN 连接串 password 检测器（只替换密码段，连接串结构保真）。

    DSN 连接串检测器（解 T-06-11 / 缺陷 D9）。

    覆盖 ``scheme://[user[:password]@]host[:port][/db]`` 形态：
    ``postgresql`` / ``postgres`` / ``mysql`` / ``mariadb`` / ``mongodb`` / ``mongodb+srv`` /
    ``redis`` / ``rediss`` / ``amqp`` / ``amqps``。``redis://:pw@host/0`` 这种**无 user**
    的形态（userinfo 直接以冒号开头）也覆盖。

    finding span **只覆盖 password 段** —— scheme / user / host / port / db 全部保真，
    故替换后连接串仍可用（预签名 / 运维命令场景不被破坏）。

    **源码模板例外（T-06-17）**：password 为 ``${VAR}`` / ``$VAR`` / ``{var}`` 形状时不命中，
    避免把配置模板当成真实 secret 破坏。

    **JDBC 属性串不在本 detector**：``jdbc:sqlserver://h;Password=x`` 这类形态
    既无 ``user:pass@`` userinfo 也无受支持 scheme，由 :class:`DsnJdbcDetector` 单独覆盖
    （须``jdbc:`` 前缀作为上下文，T-06-17 的同类要求）。

    **ReDoS 防护（T-06-12）**：正则从**强制** ``://`` 边界起匹配，
    password 段用**有界**量词（``[^@\\s/]{1,512}``），
    **禁止**惰性通配（lazy wildcard）与无界回溯 ——
    ref.md §4.6 记录过 320KB 连续字母数字输入下 55 秒的真实事故。

    ``kind`` = ``dsn_password``，``confidence="high"``，``priority=90``。
    """

    rule_id: str = "dsn"

    # DSN 结构证据强于厂商前缀（vendor=80）
    _DSN_PRIORITY: ClassVar[int] = 90

    # 支持的 scheme（强制出现在 `://` 之前）
    _SCHEMES: ClassVar[tuple[str, ...]] = (
        "postgresql",
        "postgres",
        "mysql",
        "mariadb",
        "mongodb+srv",
        "mongodb",
        "rediss",
        "redis",
        "amqps",
        "amqp",
    )

    # userinfo 形态：`user:password@` 或 `:password@`（无 user）。password 用有界量词（T-06-12）。
    # 注意：scheme 用 `re.escape` 保证 `mongodb+srv` 的 `+` 是字面量而非量词。
    _DSN_RE: ClassVar[re.Pattern] = re.compile(
        r"(?i)(?<!\w)(" + "|".join(re.escape(s) for s in _SCHEMES) + r")://([^:@/\s]{0,128}):([^@\s/]{1,512})@",
    )

    # 变量引用形状：`${VAR}` / `$VAR` / `{var}`（源码模板例外）
    _VAR_REF_RE: ClassVar[re.Pattern] = re.compile(r"^(?:\$[A-Za-z_][A-Za-z0-9_]*|\$?\{[A-Za-z_][A-Za-z0-9_]*\})\Z")

    # 廉价预筛选：含 `://` 且含某个 scheme 字面量
    _HINT_RE: ClassVar[re.Pattern] = re.compile(r"://", re.IGNORECASE)

    # 已删除 `_JDBC_PASSWORD_RE` / `_JDBC_HINT_RE`（原 `(?i)\bPassword\s*=\s*([^\s;\"']{1,512})`）：
    # 该正则**不含任何 JDBC 上下文**（无 `jdbc:`、无分号属性串要求），
    # 实际等价于「`Password=` 后跟任意非空白」—— 与普通配置赋值完全同形，
    # 因而把 `password=null` / `********` / `<REDACTED>` / `!vault` 等占位符
    # 一并当密码脱敏（S106/S107/S109/S111）。且其 priority=90 高于 assignment 的 70，
    # 会**抢答**并把 kind 标成 `dsn_password`，让「DSN 检测在工作」成为假象。
    #
    # 删除依据（2026-09-15 实测）：全集 128 条中，本正则命中的 4 条正例
    # （S090/S092/S095/S128）**全部**是裸 `password=`，已被 ``AssignmentDetector``
    # 的 strict 路径覆盖 —— 删除后正例零损失；负例中 4 条输出变化（kind 回归
    # `credential`、S106 恢复原样）。真 JDBC 连接串（`jdbc:mysql://...`）仍由
    # 上方 ``_DSN_RE`` 按 scheme 覆盖。

    @staticmethod
    def _is_variable_reference(value: str) -> bool:
        """判断 DSN password 是否为源码变量引用（配置模板例外，T-06-17）。"""
        return bool(DsnDetector._VAR_REF_RE.match(value))

    def could_match(self, text: str) -> bool:
        """廉价预筛选：含 ``://`` 与某个 scheme 字面量。

        `password=` 不再参与预筛选 —— 它属于 ``AssignmentDetector`` 的职责，
        本 detector 只认带 scheme 的 DSN 形态。
        """
        if not isinstance(text, str) or not text:
            return False
        lowered = text.lower()
        return bool(self._HINT_RE.search(text) and any(scheme in lowered for scheme in self._SCHEMES))

    def scan(self, text: str) -> list[Finding]:
        # 预筛选所有权在本方法（T-vq0）：调用方无需（也不再）先行 could_match 判定，
        # 保证「新 detector 忘记接入预筛选」这一缺陷 3 的根因不再复现。
        if not self.could_match(text):
            return []

        findings: list[Finding] = []

        for match in self._DSN_RE.finditer(text):
            password = match.group(3)
            if not password or self._is_variable_reference(password) or _is_credential_placeholder(password):
                continue
            findings.append(
                Finding(
                    start=match.start(3),
                    end=match.end(3),
                    rule_id=self.rule_id,
                    kind="dsn_password",
                    confidence="high",
                    priority=self._DSN_PRIORITY,
                )
            )

        return findings


class DsnJdbcDetector(DsnDetector):
    """JDBC 连续属性串的 password 检测器，共用 DSN 的引用豁免与优先级。

    从大小写不敏感的 ``jdbc:`` 起点，先读取连接地址，再逐段读取 ``;key=value``。
    属性名允许 ``User Id`` 等水平空格；正文、引号、换行或非属性内容结束当前串，
    不会把同一行中无关的 ``Password=`` 误认成 JDBC 属性。

    值仍为单 token，密码 span 最多 512 字符，不解析引号或大括号的转义语法。
    ``${VAR}`` / ``$VAR`` / ``{var}`` 和占位符不命中（T-06-17）。
    游标始终前移，不为每个密码回扫或复制 JDBC 前缀（T-06-12）。
    """

    rule_id: str = "dsn.jdbc"

    _HINT_RE: ClassVar[re.Pattern] = re.compile(r"(?i)(?<!\w)jdbc:")
    _BASE_RE: ClassVar[re.Pattern] = re.compile(r"[^\s;\"']+")
    # 只在游标处读取分号属性；空属性也消费分号，避免停滞。
    _ATTR_RE: ClassVar[re.Pattern] = re.compile(r"[ \t]*;[ \t]*(?:([A-Za-z_][A-Za-z0-9_. \t-]*)=[ \t]*([^\s;\"']*))?")

    def could_match(self, text: str) -> bool:
        """廉价预筛选：文本含独立的 ``jdbc:`` 起点。"""
        if not isinstance(text, str) or not text:
            return False
        return bool(self._HINT_RE.search(text))

    def scan(self, text: str) -> list[Finding]:
        if not self.could_match(text):
            return []

        findings: list[Finding] = []
        cursor = 0
        while marker := self._HINT_RE.search(text, cursor):
            cursor = marker.end()
            base = self._BASE_RE.match(text, cursor)
            if base is None:
                continue
            cursor = base.end()
            while attr := self._ATTR_RE.match(text, cursor):
                cursor = attr.end()
                key = attr.group(1)
                if key is None or key.strip().lower() != "password":
                    continue
                start = attr.start(2)
                end = min(attr.end(2), start + 512)
                password = text[start:end]
                if not password or self._is_variable_reference(password) or _is_credential_placeholder(password):
                    continue
                findings.append(
                    Finding(
                        start=start,
                        end=end,
                        rule_id=self.rule_id,
                        kind="dsn_password",
                        confidence="high",
                        priority=self._DSN_PRIORITY,
                    )
                )
        return findings


@dataclass(frozen=True)
class EntropyDetector:
    """裸高熵兜底（最低优先级，仅在无结构化证据时启用）。

    Args:
        min_length: 候选最小长度（默认 32，来自 SecurityRedactionSettings）。
        alnum_threshold: alnum/Base64URL 阈值（默认 4.2）。
        base64_threshold: 标准 Base64 阈值（固定 4.5）。
    """

    # --- 类常量（ClassVar 强制：frozen dataclass 中「有注解无 ClassVar」会静默变成字段）
    # ---裸熵是最后兜底 —— 全 detector 最低优先级（registered 100 > pem 95 > ... > assignment 70）
    _ENTROPY_PRIORITY: ClassVar[int] = 50

    # 默认参数（与 SecurityRedactionSettings 默认值对齐；调用方可覆盖）
    _DEFAULT_MIN_LENGTH: ClassVar[int] = 32
    _DEFAULT_ALNUM_THRESHOLD: ClassVar[float] = 4.2
    # 标准 Base64 字符集更大（64 符号 vs 62），同长度下熵更高，故阈值更高（DESIGN D-09）
    _DEFAULT_BASE64_THRESHOLD: ClassVar[float] = 4.5

    # 候选提取：连续 base64/alnum/symbol 字符段，长度有界（T-06-21：无嵌套量词 / 无无界 * +）。
    # ``=`` 仅允许作为**尾部 padding**（base64 语义）—— 不允许出现在中部，
    # 否则``GPG_KEY=<value>`` 里的字段名会被 `=` 粘进候选，导致整个段落进 "other" 字符集而漏报。
    #
    # **扩展字符集（口令符号）**：原字符集仅 ``[A-Za-z0-9+/_-]``，导致含常见口令符号的
    # 真实口令被**切碎**成多个 < min_length 的片段 —— 每个片段都过不了长度判据，
    # 于是整条口令零命中（S054/S065 类）。密码学意义上「高熵」并不要求取值落在 base64 字母表内，
    # 把符号排除在外只是漏报来源，不是精度来源。
    #
    # 加入的是**口令常见且不与结构化文本冲突**的符号（``!$%^&*()?~``` 等）；
    # 仍为**单一字符类**（无嵌套量词），O(n) 线性性质不变。
    #
    # 两条边界（各由一次回归钉住，勿再放宽）：
    #
    # 1. **必须白名单，不能用 ``[^\s…]`` 取反**（S124 回归）：取反会把 CJK 散文整段吞成候选
    #    —— 中文句子无空白、长度 > 32、字符类达标，于是「用户名林知遥，手机…」被判为
    #    bare_secret 整段替换。秘密值是 ASCII 编码产物，白名单天然把非 ASCII 排除在外，
    #    既修召回也不伤中文正文。
    # 2. **不得纳入 ``:`` ``/`` ``@`` ``#`` 等 URL/结构字符**（DSN 保真回归）：
    #    一旦纳入，``postgresql://app:S3cr3tPw@db.internal:5432/prod`` 会被熵检测器
    #    整串吞下，其 span 覆盖并**吞掉** ``dsn`` detector 的细粒度命中
    #    （合并后只留一个粗粒度 cluster），URL 的 host / port / dbname 全部丢失。
    #    结构性字符必须留给协议 detector 处理，熵兜底只认「值本体」。
    #    ``@`` 会把 ``password@host`` 粘成候选；命中后的 union 还可能使短密码的
    #    掩码区间达到 partial_min_len，触发 PARTIAL 而暴露本应整体遮蔽的密码前缀。
    #
    # 尾部 ``=`` 仍只允许 padding（base64 语义）；中部 ``=`` 是分隔符，故不进字符类。
    # 引号 / 逗号 / 分号 / 花括号 / 尖括号 / 竖线 / 反斜杠 / 空白同样是结构分隔符，
    # 计入会让候选跨越多个无关 token，把「值」与「邻近文本」粘成假候选。
    _CANDIDATE_RE: ClassVar[re.Pattern] = re.compile(
        r"""[A-Za-z0-9!$%^&*()_+\-\[\]?.~`]{32,4096}={0,2}""",
    )

    # 命中元数据
    _KIND: ClassVar[str] = "bare_secret"
    _CONFIDENCE: ClassVar[str] = "heuristic"
    # base64url 归入 base64 族（同一 rule_id 命名空间）
    _ALPHABET_BASE64_FAMILY: ClassVar[str] = "base64"

    # --- 以下 4 组私有常量自持（T-vq0）：原定义在 ``redaction.entropy``（该模块已于``260915-0dr`` 并入本文件），
    # 随本类独有的 4 个判据一并移入（值逐字复制）。
    # 共享统计 helper 的常量（_HEX_EXCLUDE_LENGTHS / _UUID_RE / _ULID_RE / _KSUID_RE）
    # 仍留在本文件上方的「共享统计工具」段。字符集分类标签（classify_alphabet 返回值）
    _ALPHABET_ALNUM: ClassVar[str] = "alnum"
    _ALPHABET_BASE64: ClassVar[str] = "base64"
    _ALPHABET_BASE64URL: ClassVar[str] = "base64url"
    # 口令符号族：候选含 base64 / base64url 字母表之外的符号（``!$%^&*`` 等）。
    # 归入 alnum 熵阈值（4.2）—— 其字母表大于 alnum 但小于标准 base64，
    # 且实测同长度下熵介于两者之间（S054 口令 ent=4.6757），4.2 判据即可覆盖。
    _ALPHABET_PASSWORD: ClassVar[str] = "password"
    _ALPHABET_OTHER: ClassVar[str] = "other"

    # 字符集成员判定
    _ALNUM_RE: ClassVar[re.Pattern] = re.compile(r"^[A-Za-z0-9]+$")
    # 标准 Base64：含 + / 或 padding =，其余为 base64 字符
    _BASE64_RE: ClassVar[re.Pattern] = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")
    # Base64URL：含 - 或 _，其余为 base64url 字符
    _BASE64URL_CHARS_RE: ClassVar[re.Pattern] = re.compile(r"^[A-Za-z0-9_-]+$")
    # 口令符号族：至少含一个 alnum，且余下字符全部落在候选字母表内。
    # 要求含 alnum 是为了排除纯符号串（``!!!!…`` / ``-----`` 分隔线）——
    # 那不是口令，且其熵/字符类判据本就可疑。
    # 字母表与 :data:`_CANDIDATE_RE` 保持一致（同一次放宽的两个消费点，不可漂移）。
    _PASSWORD_CHARS_RE: ClassVar[re.Pattern] = re.compile(
        r"""^(?=.*[A-Za-z0-9])[A-Za-z0-9!$%^&*()_+\-\[\]?.~`]+$""",
    )

    # base64 容器前缀（D-08 硬排除）：命中区间落在这些前缀之后则跳过
    _BASE64_CONTAINERS: ClassVar[tuple[str, ...]] = ("data:", ";base64,")
    # 容器前缀与命中区间之间若出现「空白 / 引号」，
    # 说明命中是独立 token 而非载荷（data URI 的 MIME 段 `text/plain;base64,` 里的 `;` `/` `,` 是 URI 语法，不算分隔）
    _CONTAINER_GAP_RE: ClassVar[re.Pattern] = re.compile(r"[\s\"'`]")

    # 重复串判据：去重后字符数不超过此值即视为重复
    _REPETITION_UNIQUE_MAX: ClassVar[int] = 2

    min_length: int = _DEFAULT_MIN_LENGTH
    alnum_threshold: float = _DEFAULT_ALNUM_THRESHOLD
    base64_threshold: float = _DEFAULT_BASE64_THRESHOLD
    rule_id: str = "entropy"

    @staticmethod
    def _classify_alphabet(value: str) -> str:
        """判断候选值的字符集归属。

        Args:
            value: 待分类字符串。

        Returns:
            ``"alnum"``（仅 ``[A-Za-z0-9]``）/ ``"base64"``（含 ``+`` ``/`` 或 padding ``=``）/
            ``"base64url"``（含 ``-`` 或 ``_``）/ ``"password"``（含上述字母表之外的符号，
            但至少含一个 alnum）/ ``"other"``（不符合上述任一，如纯符号 / 空串）。
        """
        if not value:
            return EntropyDetector._ALPHABET_OTHER
        if EntropyDetector._ALNUM_RE.match(value):
            return EntropyDetector._ALPHABET_ALNUM
        if EntropyDetector._BASE64_RE.match(value) and ("+" in value or "/" in value or "=" in value):
            return EntropyDetector._ALPHABET_BASE64
        if EntropyDetector._BASE64URL_CHARS_RE.match(value) and ("-" in value or "_" in value):
            return EntropyDetector._ALPHABET_BASE64URL
        if EntropyDetector._PASSWORD_CHARS_RE.match(value):
            return EntropyDetector._ALPHABET_PASSWORD
        return EntropyDetector._ALPHABET_OTHER

    @staticmethod
    def _is_monotonic_sequence(value: str) -> bool:
        """判断是否为连续递增 / 递减序列（``abcdefg…`` / ``123456…`` / 反向）。

        判据：对相邻字符差值取 ``Counter``，若单一差值占绝对多数（``>= len-2`` 次）
        即判为序列。长度 < 4 无意义，直接返回 False。

        Args:
            value: 待判断字符串。

        Returns:
            True 表示形如连续序列。
        """
        if len(value) < 4:
            return False
        steps = Counter(ord(b) - ord(a) for a, b in zip(value, value[1:]))
        return steps.most_common(1)[0][1] >= len(value) - 2

    @staticmethod
    def _is_repetition(value: str) -> bool:
        """判断是否为重复串（同一字符反复，或去重后字符极少）。

        Args:
            value: 待判断字符串。

        Returns:
            True 表示去重后字符数 <= 2（如 ``aaaa…`` / ``ababab…``）。
        """
        if len(value) < 4:
            return False
        return len(set(value)) <= EntropyDetector._REPETITION_UNIQUE_MAX

    @staticmethod
    def _is_base64_container_span(text: str, start: int, end: int) -> bool:
        return is_base64_container_span(text, start, end)

    def could_match(self, text: str) -> bool:
        """廉价预筛选：文本含长度 >= min_length 的 alnum/base64 段。"""
        if not isinstance(text, str):
            return False
        return bool(self._CANDIDATE_RE.search(text))

    def scan(self, text: str) -> list[Finding]:
        # 预筛选所有权在本方法（T-vq0）：调用方无需（也不再）先行 could_match 判定，
        # 保证「新 detector 忘记接入预筛选」这一缺陷 3 的根因不再复现。
        if not self.could_match(text):
            return []

        findings: list[Finding] = []
        # 同一拼写的 PEM 块不相交。候选按偏移递增，只需检查各队列中第一个尚未结束的块。
        spans = []
        if "BEGIN " in text:
            for dash in (5, 4):
                blocks = iter_pem_blocks(text, dash=dash)
                # 实质私钥不享受公钥豁免。整块只检查一次，避免每行重新读取长正文。
                spans.append(
                    deque(
                        b
                        for b in blocks
                        if classify_pem_label(b.label) != "secret" or not is_substantive_pem_body(text, b)
                    )
                )
        ranges = iter_entropy_exempt_ranges(text)
        current = next(ranges, None)
        for match in self._CANDIDATE_RE.finditer(text):
            while current and current[1] < match.start():
                current = next(ranges, None)
            if current and current[0] <= match.start():
                continue
            candidate = match.group(0)
            # 占位符短路：与 assignment 共用同一判据（单条定义，两处消费）。
            # 例：`changeme`×多字符 / `IMPORTANT_PLACEHOLDER` 这类长串字符类与熵都可能达标；
            # 值本身是「未填」标记时不该被当秘密（也保证二次脱敏幂等）。
            if is_placeholder_value(candidate):
                continue
            for queue in spans:
                while queue and queue[0].end <= match.start():
                    queue.popleft()
            alphabet = self._classify_if_secret(candidate, text, match.start(), blocks=[q[0] for q in spans if q])
            if alphabet is None:
                continue
            rule_family = self._ALPHABET_BASE64_FAMILY if alphabet == self._ALPHABET_BASE64_FAMILY else alphabet
            findings.append(
                Finding(
                    start=match.start(),
                    end=match.end(),
                    rule_id=f"entropy.bare_{rule_family}",
                    kind=self._KIND,
                    confidence=self._CONFIDENCE,
                    priority=self._ENTROPY_PRIORITY,
                )
            )
        return findings

    def _classify_if_secret(
        self, candidate: str, text: str, start: int, *, blocks: list[PemBlock] | None = None
    ) -> str | None:
        """判据（短路顺序即判据顺序）；命中返回 alphabet，否则返回 None。"""
        # 1. 长度
        if len(candidate) < self.min_length:
            return None
        # 2. 字符集：候选正则已限定「非空白 + 非结构分隔符」，故此处恒为已知字母表之一。
        #    ``"other"`` 分支保留为防御（正则与分类表若日后失配，宁可漏报不误报）。
        alphabet = self._classify_alphabet(candidate)
        if alphabet == self._ALPHABET_OTHER:
            return None
        # 3. 形状排除（形状判据，不依赖熵）
        if (
            is_uuid_like(candidate)
            or is_fixed_hex(candidate)
            or self._is_monotonic_sequence(candidate)
            or self._is_repetition(candidate)
        ):
            return None
        # 4. 字符类别
        # **已知限制（2026-09-17）**：纯 base64 行常只有 2 个字符类别（大写 + 小写，
        # ``+`` / ``/`` / ``=`` 未必出现），会被此判据拦下且**早于**熵阈值 —— 故裸熵
        # 对这类 body **不构成有效兜底**。PEM 语境下由 ``PemDetector`` 的未闭合私钥
        # 兜底负责（``iter_unterminated_secret_pem_spans``）；非 PEM 语境若出现纯
        # base64 秘密，本判据仍是漏报面（本次有意不动，避免全局召回/精度回归）。
        if char_class_count(candidate) < 3:
            return None
        # 5. 熵阈值（标准 Base64 更高）
        threshold = self.base64_threshold if alphabet == self._ALPHABET_BASE64_FAMILY else self.alnum_threshold
        if shannon_entropy(candidate) < threshold:
            return None
        # PEM 块和公开参数的排除规则。
        if is_pem_non_secret_span(text, start, start + len(candidate), blocks=blocks):
            return None
        if is_non_secret_field_value(text, start):
            return None
        return alphabet


class HeadersDetector:
    """敏感 header 值检测器（覆盖 Basic 凭据，Bearer 不设最小长度）。

    敏感 header 检测器（解 T-06-10 / 缺陷 D10）。

    **关键差异（对比旧 ``redact.py:45``）**：
    1. **不设最小长度** —— ``Bearer`` 规则不再要求至少 20 个字符（RFC 6750 允许短 token）。
       旧实现只匹配 20 字符以上的 ``Bearer`` 值，短 token 完全漏检。
    2. **Basic 凭据被替换** —— 旧实现对 ``Authorization: Basic <base64>`` 无规则，
       只替换了格式名而**凭据原样泄露**。本 detector 覆盖 value 本体。
    3. **span 只覆盖 value 本体**（若存在 scheme 如 ``Bearer`` / ``Basic`` / ``Digest``，
       span 从 scheme 之后开始），替换后 ``Authorization: Bearer [REDACTED:x]``
       保留 header 名与 scheme —— 既不泄露凭据，也不破坏协议可读性。

    ``kind`` 固定 ``authorization_header``，``priority=90`` —— **高于** vendor 的 80：
    header 结构（``Name: Scheme value``）是比厂商前缀更强的证据。
    """

    rule_id: str = "headers"

    # header 结构证据强于厂商前缀（vendor=80），低于注册值精确匹配（registered=100）
    _HEADERS_PRIORITY: ClassVar[int] = 90

    # 敏感 header 名（大小写不敏感，`|` 连接）
    _HEADER_NAMES: ClassVar[tuple[str, ...]] = (
        "Authorization",
        "Proxy-Authorization",
        "X-API-Key",
        "X-Goog-API-Key",
        "API-Key",
        "X-API-Token",
        "X-Auth-Token",
        "X-Access-Token",
    )

    _FIELD_NAMES = frozenset(k.lower() for k in _HEADER_NAMES)

    @classmethod
    def is_header(cls, key: str) -> bool:
        return key.lower() in cls._FIELD_NAMES or _normalize_field_name(key) == "xbkapiauthorization"

    # 网关认证值通常为 JSON，不能按空格或逗号拆成多个凭据。
    _BKAPI_HEADER_RE: ClassVar[re.Pattern] = re.compile(
        r"""(?i)(?<![\w-])["']?X-Bkapi-Authorization["']?[ \t]*:[ \t]*([^\r\n]+)"""
    )

    # 可选 scheme 仅消费同行空白，不能把当前值当 scheme 后吞入下一行 header。
    _SCHEME_RE: ClassVar[str] = r"(?:[A-Za-z][A-Za-z0-9_-]*[ \t]+)?"

    # 从行首 / 分隔符 / 引号边界起匹配；包装值的引号或尖括号不计入凭据 span。
    #
    # 前缀边界为「行首 或 非标识符字符」：必须排除「字母 / 数字 / 下划线 / 连字符」，
    # 使 `myAuthorization` / `pre-authorization` 这类更长标识符不被误判为头名（负例），
    # 同时让包装形态的定界符（左括号 `(`、方括号 `[`、花括号 `{`、尖括号 `<`、
    # 等号 `=`、竖线 `|`）都能作为合法前缀 ——
    # 原先的 `(?:^|[\s;,:\"'])` 不含 `(` 等包装字符，导致 `(Authorization: Bearer x)`
    # 这类形态静默漏报（安全缺陷）。
    _HEADER_RE: ClassVar[re.Pattern] = re.compile(
        r"(?i)(?:^|[^\w-])[ \t]*("
        + "|".join(_HEADER_NAMES)
        + r")[ \t]*:[ \t]*"
        + _SCHEME_RE
        + r"[\"'<]?([^\s\"'<>,;)]+)",
    )

    # 已知 scheme 名：用于区分裸 scheme 与同名凭据
    _KNOWN_SCHEMES: ClassVar[tuple[str, ...]] = ("Bearer", "Basic", "Digest")
    _KNOWN_SCHEMES_LOWER: ClassVar[frozenset[str]] = frozenset(s.lower() for s in _KNOWN_SCHEMES)

    # 廉价预筛选：含 `:` 且含任一 header 名片段
    _HINT_NAMES: ClassVar[tuple[str, ...]] = (
        "authorization",
        "api-key",
        "api_key",
        "x-api",
        "x-auth",
        "x-access",
        "x-goog",
    )

    def could_match(self, text: str) -> bool:
        """廉价预筛选：文本含 ``:`` 与任一敏感 header 名片段。"""
        if not isinstance(text, str) or not text:
            return False
        if ":" not in text:
            return False
        lowered = text.lower()
        return any(hint in lowered for hint in self._HINT_NAMES)

    def scan(self, text: str) -> list[Finding]:
        # 预筛选所有权在本方法（T-vq0）：调用方无需（也不再）先行 could_match 判定，
        # 保证「新 detector 忘记接入预筛选」这一缺陷 3 的根因不再复现。
        if not self.could_match(text):
            return []

        findings: list[Finding] = []
        for match in self._BKAPI_HEADER_RE.finditer(text):
            findings.append(
                Finding(
                    start=match.start(1),
                    end=match.end(1),
                    rule_id=self.rule_id,
                    kind="authorization_header",
                    confidence="high",
                    priority=self._HEADERS_PRIORITY,
                )
            )
        for match in self._HEADER_RE.finditer(text):
            value = match.group(2)

            # 裸 scheme（如 `Authorization: Basic` 后即行尾）无凭据可遮，不产出 finding；
            # 但已有 `<scheme> ` 前缀时，其后同名值仍是凭据，由后续判断放行。
            if value.lower() in self._KNOWN_SCHEMES_LOWER:
                raw = text[match.start() : match.end()]
                if not any(f"{scheme} " in raw for scheme in self._KNOWN_SCHEMES):
                    continue

            findings.append(
                Finding(
                    start=match.start(2),
                    end=match.end(2),
                    rule_id=self.rule_id,
                    kind="authorization_header",
                    confidence="high",
                    priority=self._HEADERS_PRIORITY,
                )
            )
        return findings


class JwtDetector:
    """JWT 检测器（三段 JWS 与五段 JWE，均整体替换）
    根据 RFC 7516 的 Compact Serialization：
    第一段是：Protected Header
    base64url 编码以后通常：{"alg":... -> eyJ...
    JWE 第一段通常以 eyJ 开头（JSON Protected Header）, 这里仅检测 eyJ<seg> 类似的内容

    **必须整体替换**：
    只遮前三段等于泄露三段 JWS 的签名段、五段 JWE 的密文段与认证标签段都是敏感内容
    本 detector 显式枚举**三段**与**五段**两套模式，**两套都覆盖完整 token**

    新增能力（对比 vendor 的 ``eyJ...{8,}.x.x`` 三段正则）：
    - 覆盖**五段 JWE**（vendor 规则完全没有覆盖）；
    - 段用**有界**量词（``{8,4096}``），不使用模糊量词「``\\.`` 出现 2 到 4 次」（会让六段以上误命中且语义不清）

    段字符集 ``[A-Za-z0-9_-]``（base64url），段间**必须恰好**是 ``.``

    负例：单个 ``eyJ...`` 片段（无后续 ``.seg.seg``）不命中；
    普通文本中出现的 ``eyJ`` 前缀不命中

    ``kind`` = ``jwt``，``confidence="high"``，``priority=88``
    （**高于** vendor 的 80：本 detector 是结构化的、覆盖五段；vendor 的 JWT 规则只覆盖三段）。
    """

    rule_id: str = "jwt"

    # 结构化且覆盖五段 → 高于 vendor 的 JWT 规则（后者只有三段）
    _JWT_PRIORITY: ClassVar[int] = 88

    # 单段 base64url（有界量词，T-06-12）
    _SEGMENT: ClassVar[str] = r"[A-Za-z0-9_-]{8,4096}"

    # 三段 JWS：`eyJ<seg>.<seg>.<seg>`
    _JWS_RE: ClassVar[re.Pattern] = re.compile(r"eyJ" + _SEGMENT + r"\." + _SEGMENT + r"\." + _SEGMENT)

    # 五段 JWE：`eyJ<seg>.<seg>.<seg>.<seg>.<seg>`
    _JWE_RE: ClassVar[re.Pattern] = re.compile(
        r"eyJ" + _SEGMENT + r"\." + _SEGMENT + r"\." + _SEGMENT + r"\." + _SEGMENT + r"\." + _SEGMENT
    )

    def could_match(self, text: str) -> bool:
        """廉价预筛选：文本含 ``eyJ`` 即可能命中。"""
        if not isinstance(text, str) or not text:
            return False
        return "eyJ" in text

    def scan(self, text: str) -> list[Finding]:
        if not self.could_match(text):
            return []

        # 先扫五段（更长、更具体），再扫三段；两者覆盖范围由 merge_spans 处理
        findings: list[Finding] = []
        for match in self._JWE_RE.finditer(text):
            findings.append(
                Finding(
                    start=match.start(),
                    end=match.end(),
                    rule_id=f"{self.rule_id}.jwe",
                    kind="jwt",
                    confidence="high",
                    priority=self._JWT_PRIORITY,
                )
            )
        for match in self._JWS_RE.finditer(text):
            findings.append(
                Finding(
                    start=match.start(),
                    end=match.end(),
                    rule_id=f"{self.rule_id}.jws",
                    kind="jwt",
                    confidence="high",
                    priority=self._JWT_PRIORITY,
                )
            )
        return findings


class PemDetector:
    """PEM / PGP private key block 检测器（整块替换，只认 private 类 label）。

    PEM / PGP private key block 检测器。

    **整块替换**：finding span 覆盖 ``-----BEGIN ...-----`` 到 ``-----END ...-----`` 的完整 block（含 BEGIN/END 行）
    只遮 key body 等于泄露 header 信息, 只遮 header 等于泄露 key body。

    **LABEL 白名单**（必须命中）：``PRIVATE KEY`` / ``RSA PRIVATE KEY`` /
    ``EC PRIVATE KEY`` / ``OPENSSH PRIVATE KEY`` / ``ENCRYPTED PRIVATE KEY`` /
    ``PGP PRIVATE KEY BLOCK`` / ``SSH2 ENCRYPTED PRIVATE KEY``。

    **两套短横拼写均消费**：标准 5 短横 ``-----BEGIN X-----`` 与
    RFC 4716 §3 的 4 短横 ``---- BEGIN X ----``。二者共用同一
    ``iter_pem_blocks`` 解析源与 ``classify_pem_label`` 判据，
    故同 label 在两套拼写下结论一致（``scan`` 内即
    ``iter_pem_blocks(text, dash=5) + iter_pem_blocks(text, dash=4)``，
    与 ``is_pem_non_secret_span`` 逐字一致）。

    **负例显式排除**：``PUBLIC KEY`` / ``CERTIFICATE`` / ``PGP PUBLIC KEY BLOCK`` /
    ``SSH2 PUBLIC KEY`` —— 公钥与证书**不是秘密**，替换它们会破坏正常配置与信任链。
    实现方式是 **LABEL 白名单匹配**（而非「先匹配任意 BEGIN/END 再排除」），
    保证负例从一开始就不进入匹配。

    **BEGIN/END label 一致性**：用分组捕获 + **代码比对**实现，**不**使用正则 backreference。
    label 不一致（``BEGIN RSA PRIVATE KEY`` + ``END EC PRIVATE KEY``）不命中。

    **解析 / 分类定义在本模块上方**（原 ``redaction.pem``）：``iter_pem_blocks`` /
    ``classify_pem_label`` / ``normalize_label`` 的定义已随 ``260915-0dr``
    并入本文件（原为 detector 与熵侧共同依赖的干净叶子，仅 stdlib）。

    ``kind`` = ``private_key``，``confidence="high"``，``priority=95``（最高 —— private key 是不可逆泄露）。
    """

    rule_id: str = "pem"

    # private key 是不可逆泄露 → 最高优先级（高于 registered=100？否：registered 是精确值 100，
    # 此处 95 用于与其它结构 detector 区分：pem(95) > headers/dsn(90) > jwt(88) > cookie/url(85) > assignment(70)）
    _PEM_PRIORITY: ClassVar[int] = 95

    def could_match(self, text: str) -> bool:
        """廉价预筛选：文本含 ``-----BEGIN `` 或 RFC 4716 的 ``---- BEGIN ``。"""
        if not isinstance(text, str) or not text:
            return False
        return "-----BEGIN " in text or "---- BEGIN " in text

    def scan(self, text: str) -> list[Finding]:
        # 预筛选所有权在本方法（T-vq0）：调用方无需（也不再）先行 could_match 判定，
        # 保证「新 detector 忘记接入预筛选」这一缺陷 3 的根因不再复现。
        if not self.could_match(text):
            return []

        findings: list[Finding] = []
        # 共享解析源（缺陷 7）：5 短横（标准 PEM）与 4 短横（RFC 4716）两套拼写都要消费。
        # label 已在 iter_pem_blocks 内归一化，此处与熵侧共用 classify_pem_label 判定（缺陷 8）：
        # 只有 "secret" 才产 finding。``unknown`` 不产 finding —— 但**同样不会**被熵侧排除
        # （熵侧只放过 ``"non_secret"``），故 unknown 块 body 仍由裸熵兜底遮掉（fail-closed）。
        for block in iter_pem_blocks(text, dash=5) + iter_pem_blocks(text, dash=4):
            if classify_pem_label(block.label) != "secret":
                # non_secret（PUBLIC KEY / CERTIFICATE / CSR）与 unknown 均不在此产出；
                # 前者由熵侧排除保留，后者由熵侧兜底遮掉。
                continue
            # 空 body 豁免：只有 BEGIN/END 而无实质内容的「空壳」或教学省略
            # （``BEGIN X----- ... -----END X-----``）不是真实密钥，不该脱敏（S115/S116）。
            # **有**实质 body 的截断私钥仍照常整块脱敏（README 明确要求）。
            if not is_substantive_pem_body(text, block):
                continue
            findings.append(
                Finding(
                    start=block.start,
                    end=block.end,
                    rule_id=self.rule_id,
                    kind="private_key",
                    confidence="high",
                    priority=self._PEM_PRIORITY,
                )
            )

        # 未闭合私钥兜底（本次修复）：完整块之外，还要覆盖「有 BEGIN 但无**配对** END」的
        # secret 块 —— 否则纯 base64 body 会因 ``char_class_count < 3`` 躲过裸熵兜底
        # 而**明文泄露**（真实随机 RSA 私钥截断即复现）。
        # 区间右界止于下一个 BEGIN 或文末（未闭合时无法判定密钥真实边界，宁遮不漏）；
        # 元数据与上面的完整块路径**完全一致**，消费方无需区分两条路径。
        for span_start, span_end in iter_unterminated_secret_pem_spans(text):
            findings.append(
                Finding(
                    start=span_start,
                    end=span_end,
                    rule_id=self.rule_id,
                    kind="private_key",
                    confidence="high",
                    priority=self._PEM_PRIORITY,
                )
            )

        return findings


@dataclass(frozen=True)
class RegisteredValue:
    """一个显式注入的已知敏感值（**带 kind 元数据**，供 ``registered`` detector 定 rule_id）。

    此前名为 ``KnownValue``，与 :func:`redaction.operations.redact_known_values` 的
    ``Sequence[str]`` 入参**同名不同物**：本类携带 ``kind`` / ``secret_id`` 并参与
    detector span 合并，而后者是「裸值 → 单一占位符」的精确替换。改名以区分二者。

    Args:
        value: **仅驻留内存**，``repr()`` 不含该字段（``field(repr=False)`` —— T-06-02）。
        kind: 凭据类型标签，决定 finding 的 ``rule_id``（``registered:{kind}``）。
        secret_id: 非敏感内部 ID（可选，保留信息以备调用方按 id 去重）。
    """

    value: str = field(repr=False)
    kind: str = "known"
    secret_id: str = ""


@dataclass(frozen=True)
class RegisteredSecretDetector:
    """已知敏感值精确值匹配（priority=100，高于一切模式规则）。

    构造入口是 :meth:`from_values` —— 值**显式注入**，无模块级全局态。

    已知敏感值的精确匹配检测器（``priority=100``，高于一切模式规则）。

    按值的首字符分组做短路预筛选：文本中不含任何 group 首字符时直接跳过。
    组内按值长度降序，长值优先命中，避免短值先命中把长值切碎。

    **显式注入（T-urf-02）**：本 detector **不再读取任何模块级全局注册表** ——
    已知值由调用方经 :meth:`RegisteredSecretDetector.from_values` **每次构造显式传入**。
    这消除了旧的 ``redaction.registry`` 模块级可变状态（跨请求串扰面）
    并绕开平台配置路径的问题：配置 / backend 的解析留在调用方（core），
    redaction 只接收纯值列表。

    ``RegisteredValue.value`` 使用 ``field(repr=False)`` ——
    **值本身即 secret，绝不进入 ``repr()`` / 日志**
    （T-06-02 回归护栏，迁移自 TestRegisteredSecretRepr）。
    """

    # 已知值精确匹配的优先级（高于一切模式规则）
    _REGISTERED_PRIORITY: ClassVar[int] = 100

    _grouped: dict[str, tuple[RegisteredValue, ...]] = field(repr=False, default_factory=dict)
    rule_id: str = "registered"

    @classmethod
    def from_values(
        cls,
        values: Sequence[RegisteredValue | str],
        *,
        default_kind: str = "known",
    ) -> "RegisteredSecretDetector":
        """按值首字符分组构造；组内按值长度降序（长值优先命中）。

        Args:
            values: ``RegisteredValue`` 或裸 ``str`` 序列；裸 ``str`` 按 ``default_kind`` 归类。
            default_kind: 裸 ``str`` 入参使用的 kind。

        Returns:
            注入后的 detector（值序列为空 ⇒ 空 detector，``could_match`` 恒 False）。
        """
        grouped: dict[str, list[RegisteredValue]] = {}
        for item in values or ():
            entry = item if isinstance(item, RegisteredValue) else RegisteredValue(value=item, kind=default_kind)
            # 空值无法作为分组键，也无法被 ``str.find`` 有意义地定位 → 跳过（防御）。
            if not entry.value:
                continue
            grouped.setdefault(entry.value[0], []).append(entry)
        return cls(
            _grouped={
                key: tuple(sorted(items, key=lambda s: len(s.value), reverse=True)) for key, items in grouped.items()
            },
        )

    def exact_match(self, text: str) -> Finding | None:
        """判断完整文档是否为已登记值，不另行扫描文档中的所有子串。"""
        for item in self._grouped.get(text[:1], ()):
            if item.value == text:
                return Finding(
                    0, len(text), f"registered:{item.kind}", "registered_secret", "exact", self._REGISTERED_PRIORITY
                )
        return None

    def could_match(self, text: str) -> bool:
        """任一 group 的首字符出现在文本中即 True。"""
        if not isinstance(text, str) or not text:
            return False
        return any(char in text for char in self._grouped)

    def scan(self, text: str) -> list[Finding]:
        """对每个 group 做 ``str.find`` 循环推进，产出精确命中。"""
        # 预筛选所有权在本方法（T-vq0）：调用方无需（也不再）先行 could_match 判定，
        # 保证「新 detector 忘记接入预筛选」这一缺陷 3 的根因不再复现。
        if not self.could_match(text):
            return []

        findings: list[Finding] = []
        for items in self._grouped.values():
            for item in items:
                value = item.value
                offset = 0
                while (index := text.find(value, offset)) != -1:
                    findings.append(
                        Finding(
                            start=index,
                            end=index + len(value),
                            rule_id=f"registered:{item.kind}",
                            kind="registered_secret",
                            confidence="exact",
                            priority=self._REGISTERED_PRIORITY,
                        )
                    )
                    offset = index + len(value)
        return findings


class UrlDetector:
    """URL query / form-urlencoded 凭据检测器（只替换敏感值，不重新序列化）。

    URL query 与 form-urlencoded 凭据检测器（解 T-06-13）。

    **绝不重新序列化（T-06-13）**：本检测器**禁止**引入任何 URL 解析库 —— 不拆解再 ``urlencode`` 重组。
    只用正则定位 span，替换走统一 span 机制，参数顺序 / 编码 / 非敏感参数**自然保真**。
    重新序列化会破坏 OAuth callback、magic link、预签名 URL（参数顺序与编码有签名语义）。

    两条路径：
    1. **URL query**：``[?&](key)=(value)``，value 终止于 ``&`` / ``#`` / 空白 /
       ``"`` / ``'`` / ``<`` / ``>`` / ``;``。
    2. **form-urlencoded**：先确认整体或局部是 ``k=v(&k=v)+`` 形状（**先判形状再拆**），
       再按 ``&`` 拆 pair —— 不把任意 ``a=b`` 都当 form。

    敏感 key 集（大小写不敏感）：``access_token`` / ``token`` / ``refresh_token`` /
    ``api_key`` / ``apikey`` / ``secret`` / ``client_secret`` / ``password`` /
    ``signature`` / ``code`` / ``x-amz-signature`` / ``x-amz-credential`` /
    ``x-amz-security-token``。
    **``code`` 与 ``signature`` 只在此上下文敏感** —— ``status.code`` / ``error.code``
    不能当 OAuth code（ref.md §10.3）；HTTP 状态码文本 ``status code 200`` 不命中。

    **key 先归一化再比对（percent-decode 绕过防护）**：query key 在 RFC 3986 里
    允许 percent-encoding，``access%5Ftoken`` / ``%74oken`` / ``X-Amz-Security%2DToken``
    与明文 key 语义等价。只比对字面量会让攻击者用编码形式绕过检测，
    故 :meth:`_normalize_key` 先 ``unquote`` 再小写比对。
    注意归一化**只用于判定**，finding 的 span 仍落在**原文**上 —— 不重新序列化。

    同理，**值**也先 unquote 再判变量引用（``%24%7BTOKEN%7D`` → ``${TOKEN}``）：
    变量引用例外是「值本就是模板引用」的语义判定，不应因编码形式而失效。

    ``kind`` = ``url_credential``，``confidence="high"``，``priority=85``。
    """

    rule_id: str = "url"

    # url 结构化证据强度：与 cookie 同级（85），弱于 header/dsn 的完整协议形态
    _URL_PRIORITY: ClassVar[int] = 85

    # URL query 敏感 key（大小写不敏感）
    _SENSITIVE_QUERY_KEYS: ClassVar[frozenset[str]] = frozenset(
        {
            "access_token",
            "token",
            "refresh_token",
            "api_key",
            "apikey",
            "secret",
            "client_secret",
            "password",
            "signature",
            "code",
            "x-amz-signature",
            "x-amz-credential",
            "x-amz-security-token",
        }
    )

    # query key 字面量（廉价预筛选用）
    _KEY_HINTS: ClassVar[tuple[str, ...]] = tuple(sorted(_SENSITIVE_QUERY_KEYS))

    # URL query：`?` 或 `&` 后的 key=value，value 终止于 `&` / `#` / 空白 / 引号 / `<>` / `;`
    # key 允许 `%` 与 `+`（percent-encoded key，如 `access%5Ftoken` / `X-Amz-Secret%2B`）——
    # 不含这两个字符会让编码 key 连「结构性命中」都拿不到，直接整条绕过检测。
    #
    # value 与 key 一样用**无界**量词：写 `{1,4096}` 看似「有界更安全」，实际是把长凭据**截断**成 4096 字符的 finding
    # 余下部分原样留在输出里（`?token=<5000 个 A>` 只遮前 4096，后 904 泄露）。
    # value 字符类是**取反**类，每步必定消耗一个字符、无重叠歧义，是线性匹配，不存在 ReDoS 面。
    _QUERY_RE: ClassVar[re.Pattern] = re.compile(r"[?&]([A-Za-z0-9_.%+\-]{1,64})=([^&#\s\"'<>;]+)")

    # form-urlencoded：整体为 `k=v` 且含至少一个 `&` 或 `;`（先判形状）
    _FORM_SHAPE_RE: ClassVar[re.Pattern] = re.compile(r"^[^\s]*[A-Za-z0-9_.%+\-]{1,64}=[^&\s]*[&;][^\s]+$")

    # form pair 拆解。value 终止符含 `;`：与 _QUERY_RE 同口径，否则 `a=1; token=X` 的 value 会一路吞到行尾（`1;token=X`），把后续非敏感 pair 一起删掉。
    _FORM_PAIR_RE: ClassVar[re.Pattern] = re.compile(r"([A-Za-z0-9_.%+\-]{1,64})=([^&#\s;]+)")

    # `;` 分隔的 query pair：value 终止符与 _QUERY_RE 一致（含 `;` 自身）。
    # 只匹配 `;` 之后的 pair（`;token=` / 行首 `token=`）
    # 不能把 `?` / `&` 也收进分隔符类：那样 `?a=1&token=X` 会被本正则与 _QUERY_RE 各命中一次，同一 span 产出两个 finding
    # （unique_findings 合并成 1，但 raw_rule_hits 会虚高，且单测里 `len(findings) == 1` 直接失败）。
    # 行首 alternative 覆盖 `;token=` 的裸形态
    _SEMICOLON_PAIR_RE: ClassVar[re.Pattern] = re.compile(r"(?:\A|;)([A-Za-z0-9_.%+\-]{1,64})=([^&#\s\"'<>;]+)")

    # 单参数 form：整串恰为一个 `key=value`。
    # key 前**不得**紧跟标识符字符（`(?<![A-Za-z0-9_])`），且 key 内不得含 `.` / `-`
    # 否则 `status.code=200` / `x-amz-security-token=` 这类复合前缀会被当成单参数 form。
    # value 另须**长于 8 字符**：本路径没有 `?` / `&` 这类「这确实是一条 query」的外部证据，只有形状本身。
    # 而 `code` 是**上下文敏感** key（docstring：`code` 仅在 URL 上下文敏感），`code=200` / `code=500` 是 HTTP 状态码而非值。
    # 凭据值实际不会只有 ≤8 字符，故长度下限把上下文敏感的短值挡在外面，同时不放过任何真实凭据形态。
    _MIN_FORM_VALUE: ClassVar[int] = 8

    _SINGLE_PAIR_RE: ClassVar[re.Pattern] = re.compile(
        r"(?<![A-Za-z0-9_])([A-Za-z0-9_]{1,64})=([^&#\s\"'<>;]{1,4096})\Z"
    )

    # 变量引用值：`$X` / `${X}` / `{x}` / `os.getenv(...)` / `process.env.X` —— 源码模板例外（T-06-17）
    #
    _VAR_REF_RE: ClassVar[re.Pattern] = re.compile(
        r"^\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*\})\Z"
        r"|^\{[A-Za-z_][A-Za-z0-9_.]*\}"
        r"|^os\.getenv\s*\("
        r"|^os\.environ\s*\["
        r"|^process\.env\."
    )

    @staticmethod
    def _is_variable_reference(value: str) -> bool:
        """判断 query 值是否为源码变量引用（配置模板例外，T-06-17）。

        值可能被 percent-encoded（``%24%7BTOKEN%7D`` ↔ ``${TOKEN}``）。
        **不 try/except**：``unquote`` 对畸形 ``%`` 序列是原样保留而非抛错（``unquote("%zz") == "%zz"``）
        且本函数是 fail-closed 方向上的「跳过脱敏」闸门 —— 加 except 反而会在异常路径上放过真实 secret
        """
        return bool(UrlDetector._VAR_REF_RE.match(unquote(value)))

    @staticmethod
    def _normalize_key(key: str) -> str:
        """query key 归一化：percent-decode 后小写。

        ``access%5Ftoken`` / ``%74oken`` 与 ``access_token`` / ``token`` 语义等价，
        只在明文上比对等于给攻击者留了编码绕过口子。归一化仅用于**判定**，finding 的 span 始终落在原文（不重新序列化）。
        """
        return unquote(key).lower()

    def _is_sensitive(self, key: str) -> bool:
        return self._normalize_key(key) in self._SENSITIVE_QUERY_KEYS

    def _value_finding(self, match: re.Match, value_index: int = 2) -> Finding:
        """按匹配中的 value 组构造 finding（四条路径共用，保证 kind/priority 一致）。"""
        return Finding(
            start=match.start(value_index),
            end=match.end(value_index),
            rule_id=self.rule_id,
            kind="url_credential",
            confidence="high",
            priority=self._URL_PRIORITY,
        )

    def _is_skippable_value(self, value: str) -> bool:
        """值级护栏：空值 / 变量引用一律不产 finding（四条路径共用同一口径）。"""
        return not value or self._is_variable_reference(value)

    def could_match(self, text: str) -> bool:
        """廉价预筛选：含 ``=`` 且至少有一个 query/form 结构夹带敏感 key。

        两个子判据缺一不可，否则会引入误报：

        - **敏感 key 字面量**：靠 ``_KEY_HINTS`` 廉价命中。
          注意 ``token=${TOKEN}`` 这类「key 明文中、值是变量引用」的文本也满足本判据
          由 ``scan`` 的值级护栏（非秘密值一律不进 finding）兜住，预筛选**不必**（也不能）预判。
          只看字面量会漏掉**编码 key**（``?%74oken=`` 里没有子串 ``token``），
          故带 ``%`` 时须解码后再比一次；无 ``%`` 时不做 ``unquote``（省一次拷贝）。
        - **结构**：``?`` / ``&`` / ``;`` 之一或 form 形状。

        为什么必须有结构判据：只有 key 字面量时，``token=$TOKEN`` / ``code=200`` 这类**非 URL 字段文本**会一路进昂贵扫描，
        虽最终被值级护栏挡下，却让单测里 patch ``could_match`` 的「昂贵路径」判据失去区分度。

        为什么必须有 key 判据：只有结构时，``?a=1`` / ``k=v&x=y`` 这类无敏感 key的文本会进昂贵扫描 —— 那只是白费，但会让预筛选形同虚设。

        另：Python 3.10 起 ``urllib.parse.parse_qsl`` 默认 ``separator="&"``（``;`` 仅传 ``separator=";"`` 时不拆）。
        本判据比 ``query.count("=")==1``更严，是**有意**的 —— 结构判据若用「恰好一个 ``=``」，会被 value 里含 ``=``（base64 padding）的正常 query 绕过。
        """
        if not isinstance(text, str) or not text:
            return False
        if "=" not in text:
            return False
        lowered = text.lower()
        if not any(key in lowered for key in self._KEY_HINTS) and not any(
            key in unquote(lowered) for key in self._KEY_HINTS
        ):
            return False
        if "?" in text or "&" in text or ";" in text:
            return True
        # 形状判据按**行**判定（理由同 ``scan``：锚定正则在多行文本上会因前导 `\n` 失配）。
        return any(self._FORM_SHAPE_RE.match(line) or self._SINGLE_PAIR_RE.match(line) for line in text.split("\n"))

    def scan(self, text: str) -> list[Finding]:
        if not self.could_match(text):
            return []

        findings: list[Finding] = []
        findings.extend(self._scan_url_query(text))

        # query 亦可由 `;` 分隔（``?a=1;token=SECRET``）。
        # 默认 regex 不把 `;` 当分隔符，只认 `?` / `&` 会把 `;` 之后的敏感 pair 整段漏掉；显式再扫一遍。
        if ";" in text:
            findings.extend(self._scan_semicolon_query(text))

        # form-urlencoded：按**行**判定形状与 URL 性（缺陷修复）。
        #
        # 两条都必须是**按行**的，否则多行文本会整片漏报：
        #
        # 1. 形状判据 `_FORM_SHAPE_RE` / `_SINGLE_PAIR_RE` 是**行首锚定**的
        #    （`^...$` / `...\Z`），且 form value 字符集不含 `\s`。
        #    对整段文本 `.match()` 时，只要该 form 不在第 1 行（前面有 `\n`，
        #    典型场景是 `provider.read_file` 把整个文件 join 后一次性脱敏），
        #    锚点落在 `\n` 上即失配 → 整条漏报。
        # 2. `?` / `://` 的「非 URL」判据原先是**整段**的：文件里任意一处出现
        #    `?` 或 `://`，就会关掉**所有行**的 form 扫描。
        #    真实文件（如 url.md）几乎必然含 `?`，故 form 形状的凭据会**全部漏报**。
        #
        # 按行后语义与单行调用完全一致，且 URL 行仍由 `_scan_url_query` 负责，不重复计数。
        findings.extend(self._scan_form_lines(text))

        return findings

    def _scan_form_lines(self, text: str) -> list[Finding]:
        """逐行判定 form 形状并扫描，把行内偏移换算回整段偏移。

        每行独立做「非 URL + form 形状」判定，使「第 N 行（N > 1）的 form 凭据」
        与第 1 行同等对待，且不受文本其它位置的 `?` / `://` 影响。
        """
        findings: list[Finding] = []
        offset = 0
        for line in text.split("\n"):
            # 含 `?` / `://` 的行是 URL，其 `&` 分隔的 pair 已由 _scan_url_query 覆盖
            if "?" not in line and "://" not in line:
                if self._FORM_SHAPE_RE.match(line):
                    for finding in self._scan_form(line):
                        findings.append(replace(finding, start=finding.start + offset, end=finding.end + offset))
                elif self._SINGLE_PAIR_RE.match(line):
                    for finding in self._scan_single_pair(line):
                        findings.append(replace(finding, start=finding.start + offset, end=finding.end + offset))
            offset += len(line) + 1  # +1 为换行符
        return findings

    def _scan_single_pair(self, text: str) -> list[Finding]:
        """扫描单参数 form 形状（``key=value``，整个文本恰为一个 pair）。

        单参数 form（``access_token=SECRET``）：无分隔符，``_FORM_SHAPE_RE`` 有意不覆盖
        （「任意 a=b 都当 form」会误伤赋值语句）。但**整体恰为一个 pair 且 key 敏感**的形状
        （key 前无标识符字符、无 ``.`` / ``-`` 复合前缀）是 form body 的确凿形状 ——
        此时是 ``AssignmentDetector`` 的严格字段同款判据，故按 form 处理。
        不带 rule_id 后缀：与 query 路径同 rule，替换后 sentinel 一致
        （``AssignmentDetector`` 产出的是 ``[REDACTED:credential]``，见 TAG 命名分工）。
        """
        match = self._SINGLE_PAIR_RE.match(text)
        if match is None:  # pragma: no cover - 调用方已用同一正则判形状
            return []
        if not self._is_sensitive(match.group(1)):
            return []
        value = match.group(2)
        if self._is_skippable_value(value) or len(value) <= self._MIN_FORM_VALUE:
            return []
        # 占位符 / 已脱敏标记保留（与 AssignmentDetector 同一判据）：
        # 本路径没有 `?` / `&` 的外部结构证据，`token=[REDACTED_SECRET]` 会被形状判据当成 form pair
        # 不加此护栏就会把已经脱敏的文本二次污染，破坏 README 的「二次脱敏结果应不变」。
        if _is_credential_placeholder(unquote(value)):
            return []
        return [self._value_finding(match)]

    def _scan_url_query(self, text: str) -> list[Finding]:
        """扫描 URL query 形态（``?k=v`` / ``&k=v``）。"""
        findings: list[Finding] = []
        for match in self._QUERY_RE.finditer(text):
            if self._is_sensitive(match.group(1)) and not self._is_skippable_value(match.group(2)):
                findings.append(self._value_finding(match))
        return findings

    def _scan_semicolon_query(self, text: str) -> list[Finding]:
        """扫描以 ``;`` 分隔的 query（``?a=1;token=SECRET`` / ``;access_token=v``）

        与 ``_scan_url_query`` 同构：同样的 value 终止符集合（含 ``;``）
        同样的敏感 key 归一化，同样的变量引用护栏
        ``;`` 前的 pair 由本方法负责， ``?`` / ``&`` 前的 pair 由 ``_scan_url_query`` 负责，两者 span 不重叠
        """
        findings: list[Finding] = []
        for match in self._SEMICOLON_PAIR_RE.finditer(text):
            if self._is_sensitive(match.group(1)) and not self._is_skippable_value(match.group(2)):
                findings.append(self._value_finding(match))
        return findings

    def _scan_form(self, text: str) -> list[Finding]:
        """扫描 form-urlencoded 形态（已确认形状，按 ``&`` / ``;`` 拆 pair）。"""
        findings: list[Finding] = []
        for match in self._FORM_PAIR_RE.finditer(text):
            if not self._is_sensitive(match.group(1)):
                continue
            value = match.group(2)
            finding = self._value_finding(match)
            # 表单与赋值语法可能重叠。两者均只替换配对引号之间的完整内容。
            if value.startswith(("'", '"')):
                quoted = AssignmentDetector._QUOTED_VALUE_RE.match(text, finding.start + 1)
                if quoted:
                    value = quoted.group()
                    finding = replace(finding, start=quoted.start(), end=quoted.end())
            if not self._is_skippable_value(value):
                findings.append(replace(finding, rule_id=f"{self.rule_id}.form"))
        return findings


class VendorTokenDetector:
    """厂商前缀 Token 检测器（多规则，无单一 rule_id）。

    厂商 Token 前缀检测器。

    每条规则带 ``kind``（用于 typed sentinel）与 ``hints``（厂商前缀字面量，用于廉价预筛选）。
    规则只匹配高置信度的结构化 Token，避免误伤普通业务文本。

    **前缀字面量随规则同处声明（单一真源）**：``hints`` 不再是一张与 ``_VENDOR_RULES``
    平行维护的全局表 —— 新增 / 改动规则时若忘记同步 hint，会静默让该规则在 ``could_match`` 阶段被整体跳过（检测漏报且无报错）。
    """

    rule_id: str = ""

    # 厂商规则优先级（低于 registered 的 100，高于裸熵兜底）
    _VENDOR_PRIORITY: ClassVar[int] = 80

    _VENDOR_RULES: ClassVar[tuple[DetectorRule, ...]] = (
        DetectorRule(
            rule_id="vendor.openai",
            kind="openai_key",
            regex=re.compile(r"sk-(?:proj-)?[A-Za-z0-9_-]{16,}"),
            priority=_VENDOR_PRIORITY,
            hints=("sk-",),
        ),  # OpenAI / 通用 sk-
        DetectorRule(
            rule_id="vendor.github",
            kind="github_token",
            regex=re.compile(r"gh[pousr]_[A-Za-z0-9]{36}"),
            priority=_VENDOR_PRIORITY,
            hints=("ghp_", "gho_", "ghu_", "ghs_", "ghr_"),
        ),  # GitHub PAT / OAuth / app / server / refresh（classic 系）
        DetectorRule(
            rule_id="vendor.github_fine_grained",
            kind="github_token",
            regex=re.compile(r"github_pat_[A-Za-z0-9_]{22,}"),
            priority=_VENDOR_PRIORITY,
            hints=("github_pat_",),
        ),  # GitHub PAT (fine-grained)
        DetectorRule(
            rule_id="vendor.slack",
            kind="slack_token",
            # workflow token 的前缀是 `xwfp-`（**不是** `x[wa]fp-`）：
            # 原正则写成 `x[wa]fp-`（字符类 = w 或 a），比 `hints` 宽，
            # 于是 `xafp-…` 只在**同文本别处出现过 Slack hint**时才会被遮 ——
            # 因为 `could_match` 是整段的 OR，hints 命中后正则对全文生效，
            # `xafp-` 就被顺手匹配并遮掉。表现为**同一 token 独立出现不遮、
            # 与其它 Slack token 同文件出现时被遮**（非确定性，危险且难排查）。
            # 收紧为 `xwfp-` 与 hints / 文档口径（vendor.md S036、S106）一致。
            regex=re.compile(r"(?:xox[baprs]-[A-Za-z0-9-]{10,}|xwfp-[A-Za-z0-9-]{10,}|xapp-[A-Za-z0-9-]{10,})"),
            priority=_VENDOR_PRIORITY,
            hints=("xox", "xwfp-", "xapp-"),
        ),  # Slack（user/bot/app/refresh + workflow token + app-level token）
        DetectorRule(
            rule_id="vendor.aws",
            kind="aws_access_key_id",
            regex=re.compile(r"AKIA[0-9A-Z]{16}"),
            priority=_VENDOR_PRIORITY,
            hints=("AKIA",),
        ),  # AWS Access Key
        DetectorRule(
            rule_id="vendor.aws_temp",
            kind="aws_access_key_id",
            regex=re.compile(r"ASIA[0-9A-Z]{16}"),
            priority=_VENDOR_PRIORITY,
            hints=("ASIA",),
        ),  # AWS Temporary Access Key
        DetectorRule(
            rule_id="vendor.gitlab",
            kind="gitlab_token",
            regex=re.compile(r"glpat-[A-Za-z0-9_-]{20,}"),
            priority=_VENDOR_PRIORITY,
            hints=("glpat-",),
        ),  # GitLab PAT
        DetectorRule(
            rule_id="vendor.xai",
            kind="xai_key",
            regex=re.compile(r"xai-[A-Za-z0-9]{20,}"),
            priority=_VENDOR_PRIORITY,
            hints=("xai-",),
        ),  # xAI
        DetectorRule(
            rule_id="vendor.google_api_key",
            kind="google_token",
            regex=re.compile(r"AIza[0-9A-Za-z_-]{35}"),
            priority=_VENDOR_PRIORITY,
            hints=("AIza",),
        ),  # Google API Key
        DetectorRule(
            rule_id="vendor.google_oauth",
            kind="google_token",
            regex=re.compile(r"ya29\.[0-9A-Za-z_-]+"),
            priority=_VENDOR_PRIORITY,
            hints=("ya29.",),
        ),  # Google OAuth access token
        DetectorRule(
            rule_id="vendor.tencent",
            kind="tencent_secret_id",
            regex=re.compile(r"\bAKID[0-9A-Za-z]{13,}"),
            priority=_VENDOR_PRIORITY,
            hints=("AKID",),
        ),  # 腾讯云 SecretId
        DetectorRule(
            rule_id="vendor.aliyun",
            kind="aliyun_access_key",
            regex=re.compile(r"\bLTAI[0-9A-Za-z]{17,}"),
            priority=_VENDOR_PRIORITY,
            hints=("LTAI",),
        ),  # 阿里云 AccessKeyId
        DetectorRule(
            rule_id="vendor.jwt",
            kind="jwt",
            regex=re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
            priority=_VENDOR_PRIORITY,
            hints=("eyJ",),
        ),  # JWT
        DetectorRule(
            rule_id="vendor.bearer",
            kind="bearer",
            regex=re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}"),
            priority=_VENDOR_PRIORITY,
            hints=("Bearer",),
        ),  # Bearer Token
    )

    def could_match(self, text: str) -> bool:
        # 前缀字面量的唯一真源是各规则的 ``hints``（不再单独维护一份全局前缀表）：
        # 新增 / 改动规则时 hint 与 regex 同行，遗漏风险被结构性消除。
        if not isinstance(text, str) or not text:
            return False
        return any(hint in text for rule in self._VENDOR_RULES for hint in rule.hints)

    def scan(self, text: str) -> list[Finding]:
        # 预筛选所有权在本方法（T-vq0）：调用方无需（也不再）先行 could_match 判定，
        # 保证「新 detector 忘记接入预筛选」这一缺陷 3 的根因不再复现。
        if not self.could_match(text):
            return []

        findings: list[Finding] = []
        for rule in self._VENDOR_RULES:
            for match in rule.regex.finditer(text):
                findings.append(
                    Finding(
                        start=match.start(),
                        end=match.end(),
                        rule_id=rule.rule_id,
                        kind=rule.kind,
                        confidence="high",
                        priority=rule.priority,
                    )
                )
        return findings
