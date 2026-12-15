# -*- coding: utf-8 -*-
"""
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
"""

from __future__ import annotations

import re

# APIGW 来源工具共享编码协议：apigw__{gateway_name}__{resource_name}
# 名称参与拼接网关调用地址，须符合网关与资源命名规则
APIGW_TOOL_CODE_PREFIX = "apigw__"
APIGW_TOOL_CODE_SEPARATOR = "__"
APIGW_GATEWAY_NAME_REGEX = r"[a-z][a-z0-9-]*"
APIGW_RESOURCE_NAME_REGEX = r"[a-zA-Z][a-zA-Z0-9_]*"
APIGW_TOOL_CODE_REGEX = (
    rf"^{APIGW_TOOL_CODE_PREFIX}({APIGW_GATEWAY_NAME_REGEX}){APIGW_TOOL_CODE_SEPARATOR}({APIGW_RESOURCE_NAME_REGEX})$"
)
_APIGW_TOOL_CODE_PATTERN = re.compile(APIGW_TOOL_CODE_REGEX)


def build_apigw_tool_code(gateway_name: str, resource_name: str) -> str:
    """按统一格式拼接 APIGW 来源工具编码。"""
    return f"{APIGW_TOOL_CODE_PREFIX}{gateway_name}{APIGW_TOOL_CODE_SEPARATOR}{resource_name}"


def parse_apigw_tool_code(tool_code: object) -> tuple[str, str] | None:
    """解析 ``apigw__<gateway>__<resource>``，非法或非 APIGW 编码返回 None。"""
    matched = _APIGW_TOOL_CODE_PATTERN.match(tool_code) if isinstance(tool_code, str) else None
    return (matched.group(1), matched.group(2)) if matched else None
