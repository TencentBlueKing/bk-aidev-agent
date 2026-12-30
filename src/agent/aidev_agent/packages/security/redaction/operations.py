# -*- coding: utf-8 -*-
"""aidev_agent.packages.security.redaction.operations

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

识别和替换共用标量判断与 JSON 边界。识别模式不改写来源。
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any

from aidev_agent.packages.security.redaction.detectors import (
    AssignmentDetector,
    CookieDetector,
    Detector,
    DsnDetector,
    DsnJdbcDetector,
    EntropyDetector,
    HeadersDetector,
    JwtDetector,
    PemDetector,
    RegisteredSecretDetector,
    UrlDetector,
    VendorTokenDetector,
)
from aidev_agent.packages.security.redaction.findings import Finding, ScanResult, merge_spans
from aidev_agent.packages.security.redaction.json_parser import is_json_text, iter_json_fragments, iter_json_values
from aidev_agent.packages.security.redaction.masking import mask
from aidev_agent.packages.security.redaction.policy import RedactionPurpose, mask_style_for
from aidev_agent.pydantic_models import SecurityRedactionSettings

from .fields import assigned_field, field_name, is_property, resolve_field
from .utils import _normalize_field_name
from .values import SensitiveValues, is_distinct


def _split_known_sensitive_values(raw: str | None) -> list[str]:
    """把 ``SecurityRedactionSettings.known_sensitive_values``（逗号分隔原文）拆成 list。

    **刻意不做任何规范化**（不 lower / 不去尾点）：敏感值是大小写敏感的 secret，
    规范化会让脱敏静默失效。只做 ``strip`` + 过滤空串。
    """
    return [v.strip() for v in (raw or "").split(",") if v.strip()]


# 固定顺序，只实例化已开启的检测器。DSN 与 JDBC 共用开关。
_SIMPLE_DETECTORS = (
    ("enable_redact_private_keys", PemDetector),
    ("enable_redact_authorization_headers", HeadersDetector),
    ("enable_redact_jwt", JwtDetector),
    ("enable_redact_dsn_passwords", DsnDetector),
    ("enable_redact_dsn_passwords", DsnJdbcDetector),
    ("enable_redact_cookies", CookieDetector),
    ("enable_redact_url_credentials", UrlDetector),
    ("enable_redact_vendor_tokens", VendorTokenDetector),
    ("enable_redact_structured_fields", AssignmentDetector),
)


def _detectors_for_scan(*, settings: SecurityRedactionSettings) -> list[Detector]:
    """总开关优先。注册值与裸熵检测器使用本次调用的配置，不共享状态。"""
    if not settings.enable_redact_secrets:
        return []
    detectors: list[Detector] = []
    if settings.enable_redact_registered_secrets:
        values = _split_known_sensitive_values(settings.known_sensitive_values)
        detectors.append(RegisteredSecretDetector.from_values(values))
    detectors.extend(detector() for option, detector in _SIMPLE_DETECTORS if getattr(settings, option))
    if settings.enable_redact_bare_entropy:
        detectors.append(
            EntropyDetector(
                min_length=settings.redact_secrets_min_length,
                alnum_threshold=settings.redact_secrets_entropy_threshold,
            )
        )
    return detectors


def _preserve_line_breaks_in(value: str, placeholder: str) -> str:
    """被替换区间保留原有 LF 数量，避免运行时工具的展示行号发生偏移。"""
    return placeholder + "\n" * value.count("\n")


def _apply_replacements(
    text: str,
    findings: list[Finding],
    *,
    purpose: RedactionPurpose,
    settings: SecurityRedactionSettings,
    preserve_line_breaks: bool = False,
) -> str:
    """按合并后的有序区间拼接一次，避免多段 PEM 重复复制整篇文本。

    partial 掩码阈值由 ``settings`` 派生并显式传给 :func:`mask`（T-urf-03）——
    阈值不再硬编码在 ``masking`` 模块中。

    ``preserve_line_breaks=True`` 时改用 :func:`_preserve_line_breaks_in`：
    命中区间跨 N 行就仍占 N 行（首行放掩码，其后留空）。**仅影响替换输出** ——
    检测集合 / span 合并 / 命中计数与本参数无关（见 :func:`scan_text`）。
    """
    if not findings:
        return text

    style = mask_style_for(purpose)
    parts = []
    cursor = 0
    for finding in findings:
        raw = text[finding.start : finding.end]
        masked = mask(
            raw,
            kind=finding.kind,
            style=style,
            partial_min_len=settings.redact_partial_min_len,
            partial_head=settings.redact_partial_head,
            partial_tail=settings.redact_partial_tail,
        )
        replacement = _preserve_line_breaks_in(raw, masked) if preserve_line_breaks else masked
        parts.extend((text[cursor : finding.start], replacement))
        cursor = finding.end
    parts.append(text[cursor:])
    return "".join(parts)


def scan_text(
    text: str,
    *,
    purpose: RedactionPurpose = RedactionPurpose.LOG,
    settings: SecurityRedactionSettings | None = None,
    preserve_line_breaks: bool = False,
) -> ScanResult:
    """扫描文本并按 purpose 脱敏，返回 ``ScanResult``。

    Args:
        text: 待扫描文本。
        purpose: 脱敏出口语义（决定掩码风格）。
        settings: 脱敏配置（阈值 / 开关 / 已知敏感值）。``None`` 时回落
            ``SecurityRedactionSettings()``（env 默认工厂路径，与不传参时行为对等）；
            调用方（``security_wrapper``）应按需传入平台下发实例。
            叶节点不直读 env（T-06-24）。**已知敏感值也经此传入** ——
            见 :func:`_detectors_for_scan`。
        preserve_line_breaks: 保行替换开关，默认 ``False``（与改动前逐字节相同）。
            ``True`` 时命中区间跨 N 行就仍占 N 行 —— 首行放掩码、其后留空，
            命中区间按 LF 的数量保留空行。**只作用于替换阶段**：
            检测集合 / span 合并 / ``unique_findings`` / ``raw_rule_hits``
            在任何取值下都相同。用途是让 runtime 工具在**加展示行号之前**脱敏时
            不压缩行数，从而保持源码行号与原文一致。

    Returns:
        ``ScanResult``（脱敏文本 + 合并后 cluster 数 + 合并前 rule_id 计数）。
        ``raw_rule_hits`` 含裸熵的独立键（``entropy.bare_alnum`` / ``entropy.bare_base64``）。
    """
    if not isinstance(text, str) or not text:
        return ScanResult(redacted_text=text, unique_findings=0, raw_rule_hits={})

    effective_settings = settings if settings is not None else SecurityRedactionSettings()

    if not effective_settings.enable_redact_secrets:
        return ScanResult(text, 0, {})
    scan = _Scan(effective_settings, purpose, preserve_line_breaks=preserve_line_breaks)
    redacted = scan.scalar(text)
    return ScanResult(redacted, scan.count, dict(scan.hits))


def _text_parts(text: str, raw: list[Finding]) -> Iterator[tuple[str, list[Finding] | None, str]]:
    """保留跨区间命中（如整块 PEM）。独立 JSON 片段用 None 标识并保留赋值的字段名。"""
    if "{" not in text and "[" not in text:
        yield text, raw, ""
        return
    ordered = sorted(raw, key=lambda f: f.start)
    text_start = first_hit = next_hit = 0
    blocked_until = rescan_until = 0

    def advance(boundary: int, span: tuple[int, int]) -> bool:
        """消费边界前开始的命中，返回当前 JSON 是否仍可切分。"""
        nonlocal next_hit, blocked_until, rescan_until
        start = span[0]
        while next_hit < len(ordered) and ordered[next_hit].start < boundary:
            hit = ordered[next_hit]
            next_hit += 1
            if hit.end > boundary:
                # 仅从 JSON 内部跨出的行头交给字段检测，后续正文需补扫。
                if hit.kind == "authorization_header" and hit.start > start:
                    rescan_until = max(rescan_until, hit.end)
                else:
                    blocked_until = max(blocked_until, hit.end)
            elif (hit.start, hit.end) == span and hit.confidence != "exact":
                # 精确匹配交给 document 保留结构，其他整段命中仍按正文处理。
                blocked_until = max(blocked_until, hit.end)
        return blocked_until <= start

    def plain(end: int, stop: int) -> tuple[str, list[Finding], str]:
        part = text[text_start:end]
        local = ordered[first_hit:stop]
        if text_start:
            local = [replace(f, start=f.start - text_start, end=f.end - text_start) for f in local]
        if text_start < rescan_until:
            # 上一个 JSON 中的整行规则可能遮住后续正文里的独立认证头。
            local.extend(HeadersDetector().scan(part[: rescan_until - text_start]))
        return part, local, ""

    for span in iter_json_fragments(text):
        start, end = span
        # 左边界被阻断时，片段内部的命中仍属正文，留到下一次推进。
        if not advance(start, span):
            continue
        first_inside = next_hit
        if not advance(end, span):
            continue
        if text_start < start:
            yield plain(start, first_inside)
        yield text[start:end], None, assigned_field(text, start, text_start)
        first_hit, text_start = next_hit, end

    if text_start == 0:
        yield text, raw, ""
    elif text_start < len(text):
        yield plain(len(text), len(ordered))


def _in_rendered_mask(text: str, finding: Finding) -> bool:
    """精确值匹配不得二次改写自己生成的标记，任意其他外部标签仍须检查。"""
    if finding.confidence != "exact":
        return False
    for tag in ("[REDACTED:credential]", "[REDACTED:registered_secret]"):
        start = text.rfind("[", max(0, finding.end - len(tag)), finding.start + 1)
        if start >= 0 and text.startswith(tag, start):
            return True
    return False


@dataclass(repr=False)
class _Scan:
    """每次调用独享。collect 接收命中的原值，apply_masks 控制是否回写，两项能力相互独立。"""

    settings: SecurityRedactionSettings
    purpose: RedactionPurpose = RedactionPurpose.MODEL_OUTPUT
    apply_masks: bool = True
    collect: set[str | int] | None = None
    derived: SensitiveValues | None = None
    preserve_line_breaks: bool = False

    def __post_init__(self):
        self.detectors = [] if self.derived else _detectors_for_scan(settings=self.settings)
        self.matcher = self.derived or next(
            (d for d in self.detectors if isinstance(d, RegisteredSecretDetector)), None
        )
        self.key_name = None if self.derived else field_name
        self.count = 0
        self.changed = False
        self.hits: Counter[str] = Counter()

    def payload(self, obj: Any, path: tuple[str, ...] = (), siblings: Mapping[str, Any] | None = None) -> Any:
        if isinstance(obj, dict):
            result = {}
            for key, value in obj.items():
                name = key if isinstance(key, str) else ""
                if self.key_name:
                    name = self.key_name(name, obj)
                result[key] = self.payload(value, (*path, name), obj)
            return result
        if isinstance(obj, (list, tuple)):
            items = (self.payload(item, path, siblings) for item in obj)
            return tuple(items) if isinstance(obj, tuple) else list(items)
        return self.scalar(obj, path, siblings)

    def scalar(
        self,
        value: Any,
        path: tuple[str, ...] = (),
        siblings: Mapping[str, Any] | None = None,
        *,
        source: str = "",
        start: int = 0,
        end: int | None = None,
        inherited: Finding | None = None,
    ) -> Any:
        """标量只决定走哪条处理路径。未命中的数值和布尔值保留原类型。"""
        if value is None:
            return value
        quoted = isinstance(value, str)
        # JSON 字符串已解码，数值和布尔值按需读取原文，保留精度和拼写。
        text = value if quoted else source[start:end] or str(value)
        if inherited:
            return self._render(text, [replace(inherited, start=0, end=len(text))])

        key, field = self._detect_field(path, siblings, text, quoted=quoted)
        if isinstance(value, bool) and not field:
            return value
        if quoted and is_json_text(text):
            return self.document(text, path, field, as_value=bool(path))
        hits = (
            self.derived.scan(text, path, numeric=not quoted)
            if self.derived
            else self._detect_text(text, key, field, value)
        )
        if not quoted or field:
            return self._render(text, hits) if hits else value
        return "".join(
            self.document(part, (*path, parent) if parent else path)
            if findings is None
            else self._render(part, findings)
            for part, findings, parent in _text_parts(text, hits)
        )

    def _detect_field(
        self,
        path: tuple[str, ...],
        siblings: Mapping[str, Any] | None,
        text: str,
        *,
        quoted: bool,
    ) -> tuple[str, Finding | None]:
        """返回字段语义和整值命中。即使没有整值命中，Cookie 和认证头仍需提取内部凭据。"""
        if self.derived or not path or not text:
            return "", None
        settings = self.settings
        siblings = siblings or {}
        key = resolve_field(path, siblings)
        name = _normalize_field_name(key)
        if len(path) > 1 and _normalize_field_name(path[-2]) in CookieDetector.CONTAINER_NAMES:
            names = (key, siblings.get("name"), siblings.get("key")) if name == "value" else (key,)
            if key == "cookie_value" or any(map(CookieDetector.is_sensitive_name, names)):
                # Cookie 开关独立。关闭时也不能让 token 等名称落入普通字段规则。
                return "", CookieDetector.field_finding(0, len(text)) if settings.enable_redact_cookies else None

        if settings.enable_redact_authorization_headers and HeadersDetector.is_header(key):
            # 已确认的认证头只豁免合法变量引用，不重复执行普通字段判定。
            matched = not (text.startswith("$") and AssignmentDetector.is_field_exempt(key, text, quoted=quoted))
        else:
            matched = settings.enable_redact_structured_fields and bool(
                AssignmentDetector.field_kind(key, text, quoted=quoted)
            )
        return name, AssignmentDetector.field_finding(key, 0, len(text)) if matched else None

    def _detect_text(self, text: str, key: str, field: Finding | None, value: Any) -> list[Finding]:
        if field and self.collect is not None and type(value) is int:
            # PTC 对数值型来源保留类型，不能把字符串口令 "1" 扩散到普通数字。
            self.collect.add(value)
            if not self.apply_masks:
                return []
        hits = [hit for detector in self.detectors for hit in detector.scan(text)]
        if field:
            hits.append(field)
        if key in {"cookie", "setcookie"} and self.settings.enable_redact_cookies:
            hits.extend(CookieDetector().scan_header_value(text))
        if (
            self.collect is not None
            and key.endswith("authorization")
            and self.settings.enable_redact_authorization_headers
        ):
            # 子工具可能只返回 Bearer 之后的凭据，保留其原值，但不修改实际替换区间。
            header = f"Authorization: {text}"
            self.collect.update(header[f.start : f.end] for f in HeadersDetector().scan(header))
        return hits

    def _render(self, text: str, findings: list[Finding]) -> str:
        if "[REDACTED:" in text:
            findings = [f for f in findings if not _in_rendered_mask(text, f)]
        if not findings:
            return text
        if self.collect is not None:
            # 先记录各命中的原文，重叠区间合并后将无法区分嵌套凭据。
            self.collect.update(text[f.start : f.end] for f in findings if f.end > f.start)
        if not self.apply_masks:
            return text
        merged = merge_spans(findings)
        self.count += len(merged)
        self.hits.update(f.rule_id for f in findings)
        output = _apply_replacements(
            text, merged, purpose=self.purpose, settings=self.settings, preserve_line_breaks=self.preserve_line_breaks
        )
        self.changed |= output != text
        return output

    def document(
        self, text: str, path: tuple[str, ...], field: Finding | None = None, *, as_value: bool = False
    ) -> str:
        """嵌入的文档按标量回写。序列化的凭据字段整体替换，识别时仍读取内部原值。"""
        whole = (self.matcher.exact_match(text) if self.matcher else None) or field
        outer = None
        rewrite = self.apply_masks
        preserve_metadata = False
        if whole:
            preserve_metadata = whole.confidence != "exact"
            if as_value:
                # 字段整体替换时不拼接会被丢弃的内部 JSON。
                outer = whole
                rewrite = False
            if self.collect is not None:
                # 仍要先识别内部原值，保护后续工具回显。
                self.collect.add(text)
            elif outer:
                return self._render(text, [outer])

        parts = []
        cursor = 0
        for start, end, keys, value, siblings in iter_json_values(text, key_name=self.key_name):
            # 精确值覆盖所有叶子。普通凭据字段下的元数据仍要独立检测。
            inherited = None if preserve_metadata and keys and is_property(keys[-1]) else whole
            masked = self.scalar(value, path + keys, siblings, source=text, start=start, end=end, inherited=inherited)
            if rewrite and masked != value:
                parts.extend((text[cursor:start], json.dumps(masked, ensure_ascii=False)))
                cursor = end
        if outer:
            return self._render(text, [outer])
        parts.append(text[cursor:])
        return "".join(parts)


def identify_sensitive_values(sources: Iterable[dict], *, settings: SecurityRedactionSettings) -> set[str | int]:
    """只在宿主内存中识别来源。返回值不得写入配置、工具消息或持久状态。"""
    values: set[str | int] = set()
    if settings.enable_redact_secrets:
        scan = _Scan(settings, apply_masks=False, collect=values)
        for source in sources:
            scan.payload(source)
    return values


@dataclass(repr=False)
class RedactionScope:
    """一个 Runtime 的宿主侧策略。只保留有辨识度的值，短值不跨执行传播。"""

    settings: SecurityRedactionSettings

    def __post_init__(self):
        self.settings = self.settings.model_copy(deep=True)
        self.clear()

    def clear(self) -> None:
        self._retained: frozenset[str] = frozenset()
        self._matcher: SensitiveValues | None = None
        self.finish()

    def finish(self) -> None:
        """仅清除当前执行的短值。PTC manager 串行化同一 Runtime 的执行。"""
        self._current: set[str | int] = set()

    def _remember(self, sources: Iterable[dict]) -> set[str | int]:
        """发布不可变匹配器，供并行或后续的工具使用。其余值只在当前执行内传播。"""
        values = identify_sensitive_values(sources, settings=self.settings)
        retained = frozenset(str(v) for v in values if is_distinct(str(v)))
        if not retained <= self._retained:
            self._retained |= retained
            self._matcher = SensitiveValues(self._retained)
        return {v for v in values if str(v) not in retained}

    def observe(self, sources: Iterable[dict]) -> None:
        """子调用一旦完成即识别，后续超时或取消不丢失已确认的凭据。"""
        self._current.update(self._remember(sources))

    def redact(self, result: Any) -> Any:
        """保护后续工具回显的凭据。保持配置和原始数据不变。"""
        return _redact_values(result, self._matcher, self.settings)

    def __call__(
        self, result: dict, sources: Iterable[dict] = (), *, truncated: frozenset[tuple[str, ...]] = frozenset()
    ) -> dict:
        if not self.settings.enable_redact_secrets:
            return result
        current = self._current.copy()
        if sources:
            # 单次调用保持原接口，不把它的短值带到下一次调用。
            current.update(self._remember(sources))
        if truncated and self.settings.enable_redact_registered_secrets:
            current.update(_split_known_sensitive_values(self.settings.known_sensitive_values))
        if not current and not truncated:
            return self.redact(result)
        return _redact_values(result, SensitiveValues(current | self._retained, truncated), self.settings)


def _redact_values(result: Any, matcher: SensitiveValues | None, settings: SecurityRedactionSettings) -> Any:
    if not matcher:
        return result
    return _Scan(settings, derived=matcher).payload(result)


def redact_derived_result(result: dict, sources: Iterable[dict], *, settings: SecurityRedactionSettings) -> dict:
    """单次调用入口。作用域不会进入共享配置。"""
    return RedactionScope(settings)(result, sources)


def redact_text(
    text: str,
    *,
    purpose: RedactionPurpose = RedactionPurpose.LOG,
    settings: SecurityRedactionSettings | None = None,
    preserve_line_breaks: bool = False,
) -> str:
    """对自由文本执行脱敏。

    Args:
        text: 待脱敏文本。
        purpose: 脱敏出口语义。
        settings: 脱敏配置（``None`` 回落 ``SecurityRedactionSettings()``）；见 :func:`scan_text`。
        preserve_line_breaks: 保行替换开关（默认 ``False``）；语义见 :func:`scan_text`。

    Returns:
        脱敏后的文本。
    """
    return scan_text(text, purpose=purpose, settings=settings, preserve_line_breaks=preserve_line_breaks).redacted_text


def redact_payload(
    obj: Any,
    *,
    purpose: RedactionPurpose = RedactionPurpose.LOG,
    settings: SecurityRedactionSettings | None = None,
) -> Any:
    """递归处理原生结构，保留字典键、元组与未命中标量的类型。"""

    effective = settings if settings is not None else SecurityRedactionSettings()
    if not effective.enable_redact_secrets:
        return obj
    return _Scan(effective, purpose).payload(obj)


def redact_tool_content(content: Any, *, settings: SecurityRedactionSettings | None = None) -> Any:
    """同一条模型消息中，凭据也可能被重复写入说明或其他业务字段。"""
    effective = settings if settings is not None else SecurityRedactionSettings()
    if not effective.enable_redact_secrets:
        return content
    values: set[str | int] = set()
    scan = _Scan(effective, collect=values)
    masked = scan.payload(content)
    if not scan.changed:
        return masked
    # 只传播本条消息中的高辨识度值。字段顺序未知，引用可能出现在凭据之前。
    retained = {str(v) for v in values if is_distinct(str(v))}
    return _redact_values(masked, SensitiveValues(retained), effective)


def count_sensitive_hits(text: str, *, settings: SecurityRedactionSettings | None = None) -> dict[str, int]:
    """统计文本中的敏感信息命中数（只计数、不落明文）。

    与 ``redact_text`` 共享同一 ``scan_text``，消除「脱敏口径」与「审计口径」漂移。
    保持旧的三键口径（``vendor_token`` / ``credential_key_value`` / ``total``）；
    ``credential_key_value`` 现由 assignment detector 提供**真实计数**
    （``raw_rule_hits`` 中所有 ``assignment.*`` 键之和）。

    ``total`` 以 vendor + credential_key_value 为口径 —— 裸熵（``entropy.bare_*``）
    是兜底命中的**独立命名空间**，其计数保留在 ``ScanResult.raw_rule_hits`` 中供
    误伤校准，不并入此处三键（避免与 vendor/assignment 同口径重叠导致重复计数）。

    Args:
        text: 待统计文本。
        settings: 脱敏配置（``None`` 回落 ``SecurityRedactionSettings()``）；见 :func:`scan_text`，
            已知敏感值同样经此传入。

    Returns:
        命中计数字典：``vendor_token`` / ``credential_key_value`` / ``total``。
    """
    result = scan_text(text, purpose=RedactionPurpose.LOG, settings=settings)
    vendor_token = sum(count for rule_id, count in result.raw_rule_hits.items() if rule_id.startswith("vendor."))
    credential_key_value = sum(
        count for rule_id, count in result.raw_rule_hits.items() if rule_id.startswith("assignment.")
    )
    return {
        "vendor_token": vendor_token,
        "credential_key_value": credential_key_value,
        "total": vendor_token + credential_key_value,
    }


def redact_for_export(obj: Any) -> Any:
    """导出 / 上报前的强制脱敏入口（等价于 ``purpose=EXPORT``）。"""
    return redact_payload(obj, purpose=RedactionPurpose.EXPORT)


__all__ = [
    # 文本脱敏 / 扫描
    "redact_text",
    "scan_text",
    # 结构化脱敏
    "redact_payload",
    "redact_for_export",
    # 命中统计
    "count_sensitive_hits",
]
