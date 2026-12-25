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

import logging
from typing import Annotated, Any, Dict, List

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AnyMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph._internal._runnable import RunnableCallable
from langgraph.graph.message import add_messages
from langgraph.store.base import BaseStore
from typing_extensions import Required, TypedDict

from aidev_agent.packages.langchain_core.models.runtime import RunModelProvider

from .basic_middleware import (
    BaseVariablesMiddleware,
    DeepSeekR1VariablesMiddleware,
    SpecialVariablesMiddleware,
    SpecialVariablesPostMiddleware,
)
from .context_assembly import ContextAssembly
from .handoff import HandoffCompressionMiddleware, HandoffToolsMiddleware
from .model_chain import _build_model_chain
from .prompt_middleware import (
    BeijingTimeMiddleware,
    DecisionSystemMiddleware,
    HistorySystemPromptMiddleware,
    ImageRenderingMiddleware,
    KnowledgeCitationPromptMiddleware,
    NoSystemInThinkingMiddleware,
    RoleDefinitionMiddleware,
    StructuredChatFormatMiddleware,
)
from .pydantic_models import ModelChainState, ModelNodeSettings, ProcessorContext
from .quality_gate import QualityGate
from .security_middleware import (
    ContentGuardMiddleware,
    SecurityGuidanceMiddleware,
)
from .token_compression import (
    ChatHistoryCompressionMiddleware,
    KnowledgeCompressionMiddleware,
    KnowledgeCompressor,
    ToolOutputCompressor,
    ToolOutputLengthCompressionMiddleware,
    ToolOutputTokenCompressionMiddleware,
)

logger = logging.getLogger(__name__)


class ModelState(TypedDict, total=False):
    """模型节点的类型安全状态定义。

    使用 TypedDict 提供类型安全的状态访问，与 LangChain AgentState 模式保持一致。

    Attributes:
        messages: 消息列表，使用 add_messages 注解确保消息正确合并
        handoff: Handoff 压缩状态（摘要、偏移、压缩轮次），随 checkpoint 持久化
    """

    messages: Required[Annotated[list[AnyMessage], add_messages]]
    handoff: Dict[str, Any]


# ---------------------------------------------------------------------------
# build_model_node
# ---------------------------------------------------------------------------


def _build_node_result(ctx: ProcessorContext) -> Dict[str, Any]:
    """构造模型节点返回值。

    Handoff 中间件对 state 的修改只能通过节点返回值提交进 checkpoint，
    因此仅在中间件写入 ``_handoff_state_update`` 时附带 handoff 键。
    """
    result: Dict[str, Any] = {"messages": [*ctx.metadata.get("_handoff_messages", []), ctx.response]}
    handoff_update = ctx.metadata.get("_handoff_state_update")
    if handoff_update is not None:
        result["handoff"] = handoff_update
    return result


def build_model_node(
    *,
    llm: BaseChatModel | RunModelProvider,
    non_thinking_llm: BaseChatModel = None,
    judge_llm: BaseChatModel | None = None,
    tools: List[BaseTool],
    node_options: ModelNodeSettings | None = None,
    hook_runner=None,
) -> RunnableCallable:
    """创建标准 QA 场景的模型节点。

    模型节点内部包含 recovery 循环，处理模型响应异常（空内容、纯思考、截断等），
    无需在 graph 层添加额外的 recovery 节点。

    Args:
        llm: 固定模型实例或运行级模型引用；节点入口获取快照，内部重试保持不变
        non_thinking_llm: 辅助模型
        judge_llm: 判断用 LLM（用于 quality_gate 评估任务完成度）；None 时 fail-open
        tools: 工具列表（全量工具，内部会根据 state 决策筛选）
        node_options: 模型节点选项（可选，不传则使用默认值）
        hook_runner: hook 执行器；None 时模型链不插入任何 hook 步骤

    Returns:
        RunnableCallable，包含同步和异步两个节点函数
    """

    if node_options is None:
        node_options = ModelNodeSettings()

    use_structured_response = node_options.use_structured_response
    enable_parallel_tool_calls = node_options.enable_parallel_tool_calls
    quality_gate = QualityGate(
        judge_llm=judge_llm,
        enable_judge_response=node_options.enable_judge_response,
    )

    # 在内部构建 ContextAssembly，并手动加载所有必需的中间件
    context_assembly = ContextAssembly(tools=tools)
    # 加载和构造 prompt-template 相关的中间件
    context_assembly.add_middleware(
        "template",
        StructuredChatFormatMiddleware(use_structured_response=use_structured_response),
    )
    # 内置提示词开关：关闭后跳过四个内置段（角色定义/北京时间/图片渲染/防复述），场景 NOTES 仅保留注意行
    enable_builtin_prompt = node_options.enable_builtin_prompt
    context_assembly.add_middleware("template", RoleDefinitionMiddleware(enable_builtin_prompt=enable_builtin_prompt))
    context_assembly.add_middleware(
        "template",
        DecisionSystemMiddleware(
            enable_query_clarification=node_options.enable_query_clarification,
            enable_builtin_prompt=enable_builtin_prompt,
        ),
    )
    context_assembly.add_middleware("template", BeijingTimeMiddleware(enable_builtin_prompt=enable_builtin_prompt))
    context_assembly.add_middleware("template", ImageRenderingMiddleware(enable_builtin_prompt=enable_builtin_prompt))
    context_assembly.add_middleware(
        "template", NoSystemInThinkingMiddleware(enable_builtin_prompt=enable_builtin_prompt)
    )
    context_assembly.add_middleware("template", HistorySystemPromptMiddleware())
    # 注入数据安全行为契约（模型引导层，软引导；硬约束见 utils 级防护）
    if node_options.enable_security_guidance:
        context_assembly.add_middleware("template", SecurityGuidanceMiddleware())
    # 加载由 graph 层注入的额外模板中间件（例如 SkillsPromptMiddleware）
    for middleware in node_options.extra_template_middlewares:
        context_assembly.add_middleware("template", middleware)
    context_assembly.add_middleware(
        "template",
        KnowledgeCitationPromptMiddleware(has_knowledge_tool=any(tool.name == "knowledge_retrieval" for tool in tools)),
    )
    # 加载和构造 prompt-variables 相关的中间件
    context_assembly.add_middleware("variable", BaseVariablesMiddleware())
    context_assembly.add_middleware(
        "variable",
        SpecialVariablesMiddleware(
            use_structured_response=use_structured_response,
            use_general_knowledge_on_miss=node_options.use_general_knowledge_on_miss,
            rejection_message=node_options.rejection_message,
            enable_parallel_tool_calls=enable_parallel_tool_calls,
            enable_builtin_prompt=enable_builtin_prompt,
        ),
    )
    # 提示词装配侧注入净化：扫描知识库内容与 role_prompts，命中注入即阻断
    if node_options.enable_prompt_injection_guard:
        context_assembly.add_middleware("variable", ContentGuardMiddleware())
    if node_options.handoff.enabled:
        context_assembly.add_middleware(
            "variable",
            HandoffCompressionMiddleware(
                node_options.handoff,
                token_limit=node_options.token_limit,
                token_margin=node_options.token_margin,
                tools=tools,
            ),
        )
        # Handoff 生效前隐藏历史检索工具
        context_assembly.add_middleware("tool", HandoffToolsMiddleware())
    else:
        # 知识库的压缩器
        context_assembly.add_middleware(
            "variable",
            KnowledgeCompressionMiddleware(
                knowledge_compressor_func=KnowledgeCompressor(non_thinking_llm),
                token_limit=node_options.token_limit,
                token_margin=node_options.token_margin,
            ),
        )
        # 基于字符长度阈值的工具输出压缩
        tool_output_compressor = ToolOutputCompressor(
            non_thinking_llm, compressor_type=node_options.tool_output_compressor_type
        )
        # 基于 Token 超限的工具输出压缩
        context_assembly.add_middleware(
            "variable",
            ToolOutputLengthCompressionMiddleware(
                tool_output_compress_thrd=node_options.tool_output_compress_thrd,
                tool_output_compressor_func=tool_output_compressor,
            ),
        )
        # 工具压缩后重新渲染agent_scratchpad
        context_assembly.add_middleware(
            "variable",
            ToolOutputTokenCompressionMiddleware(
                tool_output_compressor_func=tool_output_compressor,
                token_limit=node_options.token_limit,
                token_margin=node_options.token_margin,
            ),
        )
        context_assembly.add_middleware(
            "variable",
            SpecialVariablesPostMiddleware(use_structured_response=use_structured_response),
        )
        context_assembly.add_middleware(
            "variable",
            ChatHistoryCompressionMiddleware(
                token_limit=node_options.token_limit,
                token_margin=node_options.token_margin,
            ),
        )
    context_assembly.add_middleware(
        "variable",
        DeepSeekR1VariablesMiddleware(use_deepseek_r1_models_process=node_options.use_deepseek_r1_models_process),
    )
    for m in getattr(node_options, "extra_tool_middlewares", []) or []:
        context_assembly.add_middleware("tool", m)

    # 在闭包作用域中一次性构建共享的 LCEL 模型链。
    model_chain = _build_model_chain(
        llm=llm,
        context_assembly=context_assembly,
        max_retries=node_options.max_model_retries,
        quality_gate=quality_gate,
        use_structured_response=use_structured_response,
        enable_parallel_tool_calls=enable_parallel_tool_calls,
        use_tool_call_promotion=node_options.use_tool_call_promotion,
        token_limit=node_options.token_limit,
        token_margin=node_options.token_margin,
        track_memory_source=node_options.track_memory_source,
        hook_runner=hook_runner,
    )

    def model_node(
        state: ModelState,
        config: RunnableConfig,
        *,
        store: BaseStore,
    ) -> Dict[str, Any]:
        """同步模型推理节点（含内部恢复循环）。"""
        ctx = ProcessorContext(
            state=state,
            config=config,
            store=store,
            llm=llm.current_model() if isinstance(llm, RunModelProvider) else llm,
            model_chain_state=ModelChainState(
                max_retries=node_options.max_model_retries,
            ),
            messages=[],
            response=None,
        )
        # 断言链运行时必填字段（中间件路径不校验）
        assert ctx.config is not None and ctx.state is not None
        final_ctx = model_chain.invoke(ctx)
        return _build_node_result(final_ctx)

    async def amodel_node(
        state: ModelState,
        config: RunnableConfig,
        *,
        store: BaseStore,
    ) -> Dict[str, Any]:
        """异步模型推理节点（含内部恢复循环）。"""
        ctx = ProcessorContext(
            state=state,
            config=config,
            store=store,
            llm=llm.current_model() if isinstance(llm, RunModelProvider) else llm,
            model_chain_state=ModelChainState(
                max_retries=node_options.max_model_retries,
            ),
            messages=[],
            response=None,
        )
        # 断言链运行时必填字段（中间件路径不校验）
        assert ctx.config is not None and ctx.state is not None
        final_ctx = await model_chain.ainvoke(ctx)
        return _build_node_result(final_ctx)

    return RunnableCallable(model_node, amodel_node, trace=True)
