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

from pydantic import BaseModel, Field

from aidev_agent.config import BKAI_TOOL_LOOP_GUARD_ENABLED, settings


class ToolNodeSettings(BaseModel):
    """ToolNode wrappers settings.

    安全相关字段默认开启，最终值由 ``ReActAgentBuilder`` 在装配时从 ``SecuritySettings`` 注入。
    本类不持有 ``SecuritySettings`` 对象、也不直接读取环境变量。

    - ``use_tool_redaction``：结果脱敏（所有工具结果按 MODEL_OUTPUT purpose 掩码凭据）。
    - ``use_tool_pollution_sanitize``：递归移除结构化数据中的污染键。
    - ``use_tool_threat_scan``：扫描不可信结果中的注入痕迹，仅记录告警。
    - ``use_tool_untrusted_wrap``：为交给模型的不可信内容添加边界标记。
    - ``use_tool_call_proxy``：延迟加载 ``tool_call`` 代理解包；由装配层按是否启用延迟加载注入。
    - ``use_timer``：工具计时，只决定 ``duration`` / ``description`` 元数据是否按真实耗时写入。
      工具结果事件（``on_tool_node_finish``）不受该开关影响，始终派发一次。
    """

    enable_tool_loop_guard: bool = Field(default=BKAI_TOOL_LOOP_GUARD_ENABLED, description="启用工具连续重复调用防护")
    use_timer: bool = True
    use_result_limit: bool = True
    result_limit_thrd: int = Field(default=settings.TOOL_RESULT_LIMIT_THRD, ge=1, description="结果长度限制阈值")
    use_json_repair_on_error: bool = True
    use_tool_redaction: bool = True
    use_tool_pollution_sanitize: bool = True
    use_tool_threat_scan: bool = True
    use_tool_untrusted_wrap: bool = True
    use_tool_call_proxy: bool = False

    def for_programmatic_calls(self) -> "ToolNodeSettings":
        """子工具将原始数据交给 PTC。外层 ToolNode 按安全配置处理返回给模型的最终结果。"""
        return self.model_copy(
            update={
                "use_tool_call_proxy": False,
                "enable_tool_loop_guard": False,
                "use_json_repair_on_error": False,
                "use_tool_redaction": False,
                "use_tool_pollution_sanitize": False,
                "use_tool_threat_scan": False,
                "use_tool_untrusted_wrap": False,
                "use_result_limit": False,
            }
        )
