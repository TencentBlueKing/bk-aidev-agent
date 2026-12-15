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

import asyncio
import logging
import time
from typing import Any

from langchain_core.callbacks import adispatch_custom_event, dispatch_custom_event
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, BaseMessage, HumanMessage
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_core.runnables.config import merge_configs
from langchain_core.tools import BaseTool
from openai import RateLimitError
from tenacity import RetryError

from aidev_agent.config import settings
from aidev_agent.core.ag_ui.types import SessionPersistenceEventNames
from aidev_agent.core.hook.protocol import HookRetry
from aidev_agent.packages.langchain_core.output_parsers import StructuredOutputToToolMessageParser
from aidev_agent.packages.opentelemetry.context_obs import measure_context, observe_assembly
from aidev_agent.utils.message_metadata import AssistantCompletionTimestamp, finalize_memory_source

try:
    from aidev_agent.packages.opentelemetry.resilience import record_model_rate_limit, record_model_retry
except ImportError:  # OpenTelemetry is an optional SDK extra.
    record_model_rate_limit = None
    record_model_retry = None

from .basic_middleware import is_steering_input
from .pydantic_models import (
    RETRYABLE_EXCEPTIONS,
    ProcessorContext,
    RecoveryRetryError,
    RetryableRateLimitError,
)
from .quality_gate import QualityGate
from .utils import has_content_after_think_block, promote_plain_text_tool_call_message

logger = logging.getLogger(__name__)


def _resolve_retry_strategy(llm) -> str:
    configured = getattr(llm, "retry_strategy", None)
    if configured:
        return configured
    primary = getattr(llm, "runnable", None)
    return getattr(primary, "retry_strategy", None) or settings.LLM_RETRY_STRATEGY


def _promote_message(message: AnyMessage, allowed_tool_names: set[str]) -> AnyMessage:
    """尝试将消息中的纯文本工具调用提升为原生 tool_calls。"""
    if not isinstance(message, AIMessage):
        return message
    return promote_plain_text_tool_call_message(message, allowed_tool_names)


def _extract_query_text_and_images(query: Any) -> tuple[Any, list[dict[str, Any]]]:
    """从 query 中提取文本和图片（OpenAI 风格内容列表）。

    支持 ``image_url`` 与前端 ``binary``（image/*）。binary 原样挂载，
    由 ``ChatModel._get_request_payload`` 统一转 ``image_url``（与 history 一致），
    此处只负责在进 prompt 前剥离，避免被 ``str()`` 进文本。
    """

    if not isinstance(query, list):
        return query, []

    text_parts: list[str] = []
    image_contents: list[dict[str, Any]] = []
    for item in query:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type == "text":
            text = item.get("text")
            if isinstance(text, str):
                text_parts.append(text)
        elif (
            item_type == "image_url" or item_type == "binary" and str(item.get("mime_type") or "").startswith("image/")
        ):
            image_contents.append(item)

    return "\n".join(text_parts), image_contents


def _attach_images_to_last_human_message(messages: list[BaseMessage], image_contents: list[dict[str, Any]]) -> None:
    """将图片内容挂载到最后一条非引导 HumanMessage，避免丢失多模态输入。"""

    if not image_contents:
        return

    for idx in range(len(messages) - 1, -1, -1):
        if not isinstance(messages[idx], HumanMessage) or is_steering_input(messages[idx]):
            continue

        human_message = messages[idx]
        rendered_text = human_message.content if isinstance(human_message.content, str) else ""
        multimodal_content: list[dict[str, Any]] = []
        if rendered_text:
            multimodal_content.append({"type": "text", "text": rendered_text})
        multimodal_content.extend(image_contents)
        messages[idx] = human_message.model_copy(update={"content": multimodal_content})
        return


def build_llm_with_tools(
    *,
    llm: BaseChatModel,
    tools: list[BaseTool],
    use_structured_response: bool,
    enable_parallel_tool_calls: bool,
    use_tool_call_promotion: bool,
    track_memory_source: bool = False,
) -> Runnable:
    """从原始 LLM 构建可执行的 chain。

    根据模式标志绑定工具、结构化响应解析器、promotion 等，返回
    可直接调用的 Runnable。

    构建顺序：
    1. 无工具时直接返回 llm——StructuredOutputToToolMessageParser 的唯一
       作用是将 JSON 输出解析为 tool_calls，无工具时无意义
    2. structured / 非 structured 分支构建 chain
    3. promotion 统一加在末尾（两个分支一致）

    注意：max_tokens 不在此处绑定。``llm.bind(max_tokens=...)`` 返回的
    ``RunnableBinding`` 在后续 ``bind_tools`` 时会通过 ``__getattr__``
    代理到底层 ChatModel，绕开 ``RunnableBinding.bind`` 的 kwargs 合并，
    导致 max_tokens 丢失。max_tokens 改由调用方在 ``invoke`` / ``ainvoke``
    时按 ``max_tokens_override`` 传入（利用 ``RunnableBinding.invoke`` 的
    ``{**self.kwargs, **kwargs}`` 合并语义）。
    """
    # 1. 无工具 → 直接返回 llm
    #    StructuredOutputToToolMessageParser 的作用是把 JSON 输出解析为
    #    tool_calls；没有工具时 parser 无意义，无论 use_structured_response
    #    取值如何都应直接返回 llm。
    if not tools:
        return llm

    # 2. 构建 chain（tools 非空）
    if use_structured_response:
        chain = llm | StructuredOutputToToolMessageParser(
            llm=llm,
            enable_parallel_tool_calls=enable_parallel_tool_calls,
            keep_memory_source=track_memory_source,
        )
    else:
        chain = llm.bind_tools(tools)

    # 3. promotion（两个分支统一加；无工具时已在上方提前返回）
    if use_tool_call_promotion:
        allowed_tool_names = {t.name for t in tools}
        chain = chain | RunnableLambda(lambda msg, _names=allowed_tool_names: _promote_message(msg, _names))
    return chain


def _exhaustion_fallback(ctx: ProcessorContext) -> ProcessorContext:
    """当所有重试耗尽时返回最后响应。"""
    return ctx


def _accepted_memory_source(ctx: ProcessorContext) -> dict | None:
    """对通过质量门禁的最终响应结算记忆来源资格。

    终端恢复路由仍可能返回仅含思考内容的响应，因此只有在 think 块外有非空正文时才视为被接受；
    返回 `finalize_memory_source` 的结算 payload，响应未处于待结算状态时返回 `None`。
    """
    content = getattr(ctx.response, "content", None)
    return finalize_memory_source(
        ctx.response,
        accepted=isinstance(content, str) and has_content_after_think_block(content),
    )


def _build_model_chain(
    *,
    llm,
    context_assembly,
    max_retries: int,
    quality_gate: QualityGate,
    use_structured_response: bool,
    enable_parallel_tool_calls: bool,
    use_tool_call_promotion: bool,
    token_limit: int | None = None,
    token_margin: int | None = None,
    track_memory_source: bool = False,
    hook_runner=None,
) -> Runnable:
    """构建共享的 LCEL 模型链。

    将原 _run_recovery_loop / _arun_recovery_loop 的 while 循环逻辑
    替换为 LCEL 管道：RunnableLambda 步骤 → RunnableRetry → RunnableWithFallbacks。

    链尾追加一个**结算语义**步骤（位于 with_fallbacks 之外）：模型 I/O 审计。
    它对链的最终结果执行且仅执行一次 —— 重试不产生重复审计记录，
    重试耗尽走 fallback 时也仍会审计一次。

    Args:
        llm: 语言模型
        context_assembly: 上下文装配器
        max_retries: 模型调用失败或返回无效消息时的最大重试次数
        quality_gate: 质量门禁实例（评估响应并决定恢复路由）
        use_structured_response: 是否使用结构化响应模式
        enable_parallel_tool_calls: 是否启用并行工具调用
        use_tool_call_promotion: 是否启用工具调用提升
        token_limit: 上下文 token 预算（原值上报，未配置为 None）
        token_margin: 上下文 token 余量（原值上报，未配置为 None）
        track_memory_source: 本次运行是否接入个人记忆；关闭时不标记待结算、不派发记忆来源结算事件
        hook_runner: hook 执行器；None 时链结构与方法体保持基线（不新增 Runnable 步骤）。
            ``model_pre`` 在重试单元之外，每次调用模型链触发一次；``model_post`` 在重试单元
            之内、质量门禁之后，重试与回退途中不会漏掉。

    Returns:
        Runnable，支持 .invoke() 和 .ainvoke()
    """

    def _with_completion_callback(runnable: Runnable) -> Runnable:
        """仅在接入个人记忆时挂载完成时间回调并标记待结算，普通模型调用保持原链。"""
        if not track_memory_source:
            return runnable
        return runnable.with_config(
            merge_configs(
                getattr(runnable, "config", None),
                {"callbacks": [AssistantCompletionTimestamp(pending_transform=track_memory_source)]},
            )
        )

    # ------------------------------------------------------------------
    # 内部函数：上下文装配（模板 + 变量 + 渲染 + 工具选择）
    # ------------------------------------------------------------------
    def _assemble(ctx: ProcessorContext) -> ProcessorContext:
        """装配 prompt 模板为消息列表并完成工具选择，填入 ctx.messages / ctx.tools。

        复用入口 ctx（不构造临时 ProcessorContext——D-08）。原地变更
        ctx.messages 并返回同一对象，使重试边界重新执行时消息保留。

        一次装配只产生一条 ``context.assembly`` span，覆盖模板构建、变量装配
        （含压缩）、消息渲染与工具选择；span 在本次模型调用开始前结束。
        """
        if ctx.llm is None:
            ctx.llm = llm
        with observe_assembly(ctx, token_limit=token_limit, token_margin=token_margin) as observation:
            chat_prompt_template = context_assembly.get_chat_prompt_template(ctx)
            context_variables = context_assembly.get_chat_prompt_variables(ctx)
            image_contents: list[dict[str, Any]] = []
            query, image_contents = _extract_query_text_and_images(context_variables.get("query"))
            if image_contents:
                context_variables = {**context_variables, "query": query}
            prompt_value = chat_prompt_template.invoke(context_variables, config=ctx.config)
            messages: list[BaseMessage] = prompt_value.to_messages()
            _attach_images_to_last_human_message(messages, image_contents)
            ctx.messages = messages  # 原地变更 ctx，返回同一对象
            # 工具选择前移到装配步骤：一次装配只选一次，结果留在 ctx.tools，
            # 重试时 _call_llm / _acall_llm 直接读取，不再重选。
            ctx.tools = context_assembly.get_choice_tools(ctx)
            if observation is not None:
                observation.record_chars(measure_context(ctx, query_text=query))
            return ctx

    # ------------------------------------------------------------------
    # 内部函数：LLM 调用步骤
    # ------------------------------------------------------------------
    def _call_llm(ctx: ProcessorContext) -> ProcessorContext:
        """从原始 LLM 构建 chain 并调用，处理 RateLimitError。

        依赖装配步骤（``_assemble``）已填充 ``ctx.tools``：单独复用该 lambda
        会退化为不绑定工具。
        """
        tools = ctx.tools
        retry_strategy = _resolve_retry_strategy(ctx.llm)
        llm_with_tools = build_llm_with_tools(
            llm=ctx.llm,
            tools=tools,
            use_structured_response=use_structured_response,
            enable_parallel_tool_calls=enable_parallel_tool_calls,
            use_tool_call_promotion=use_tool_call_promotion,
            track_memory_source=track_memory_source,
        )
        llm_with_tools = _with_completion_callback(llm_with_tools)
        # max_tokens 在 invoke 时传入，避免 bind(max_tokens) 与 bind_tools
        # 组合时 max_tokens 被 RunnableBinding.__getattr__ 代理丢弃。
        invoke_kwargs: dict[str, Any] = {}
        if ctx.model_chain_state.max_tokens_override:
            invoke_kwargs["max_tokens"] = ctx.model_chain_state.max_tokens_override
        try:
            response = llm_with_tools.invoke(ctx.messages, config=ctx.config, **invoke_kwargs)
        except RateLimitError as error:
            if record_model_rate_limit is not None:
                record_model_rate_limit(retry_strategy=retry_strategy, error=error)
            if retry_strategy != "sdk":
                raise
            ctx.model_chain_state.empty_content_retries += 1
            attempt = ctx.model_chain_state.empty_content_retries
            max_attempts = ctx.model_chain_state.max_retries
            logger.warning(
                "Rate limit error, waiting 60s before retry (%d/%d)",
                attempt,
                max_attempts,
            )
            if attempt > max_attempts:
                if record_model_retry is not None:
                    record_model_retry(
                        outcome="exhausted",
                        attempt=attempt,
                        max_attempts=max_attempts,
                        wait_seconds=60,
                        retry_strategy=retry_strategy,
                        error=error,
                    )
                raise
            if record_model_retry is not None:
                record_model_retry(
                    outcome="scheduled",
                    attempt=attempt,
                    max_attempts=max_attempts,
                    wait_seconds=60,
                    retry_strategy=retry_strategy,
                    error=error,
                )
            time.sleep(60)
            if record_model_retry is not None:
                record_model_retry(
                    outcome="started",
                    attempt=attempt,
                    max_attempts=max_attempts,
                    wait_seconds=60,
                    retry_strategy=retry_strategy,
                    error=error,
                )
            raise RetryableRateLimitError(ctx.response or AIMessage(content=""))
        ctx.response = response
        return ctx

    async def _acall_llm(ctx: ProcessorContext) -> ProcessorContext:
        """从原始 LLM 异步构建 chain 并调用，处理 RateLimitError。

        同 ``_call_llm``：依赖装配步骤已填充 ``ctx.tools``。
        """
        tools = ctx.tools
        retry_strategy = _resolve_retry_strategy(ctx.llm)
        llm_with_tools = build_llm_with_tools(
            llm=ctx.llm,
            tools=tools,
            use_structured_response=use_structured_response,
            enable_parallel_tool_calls=enable_parallel_tool_calls,
            use_tool_call_promotion=use_tool_call_promotion,
            track_memory_source=track_memory_source,
        )
        llm_with_tools = _with_completion_callback(llm_with_tools)
        # max_tokens 在 invoke 时传入，避免 bind(max_tokens) 与 bind_tools
        # 组合时 max_tokens 被 RunnableBinding.__getattr__ 代理丢弃。
        invoke_kwargs: dict[str, Any] = {}
        if ctx.model_chain_state.max_tokens_override:
            invoke_kwargs["max_tokens"] = ctx.model_chain_state.max_tokens_override
        try:
            response = await llm_with_tools.ainvoke(ctx.messages, config=ctx.config, **invoke_kwargs)
        except RateLimitError as error:
            if record_model_rate_limit is not None:
                record_model_rate_limit(retry_strategy=retry_strategy, error=error)
            if retry_strategy != "sdk":
                raise
            ctx.model_chain_state.empty_content_retries += 1
            attempt = ctx.model_chain_state.empty_content_retries
            max_attempts = ctx.model_chain_state.max_retries
            logger.warning(
                "Rate limit error, waiting 60s before retry (%d/%d)",
                attempt,
                max_attempts,
            )
            if attempt > max_attempts:
                if record_model_retry is not None:
                    record_model_retry(
                        outcome="exhausted",
                        attempt=attempt,
                        max_attempts=max_attempts,
                        wait_seconds=60,
                        retry_strategy=retry_strategy,
                        error=error,
                    )
                raise
            if record_model_retry is not None:
                record_model_retry(
                    outcome="scheduled",
                    attempt=attempt,
                    max_attempts=max_attempts,
                    wait_seconds=60,
                    retry_strategy=retry_strategy,
                    error=error,
                )
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                if record_model_retry is not None:
                    record_model_retry(
                        outcome="cancelled",
                        attempt=attempt,
                        max_attempts=max_attempts,
                        wait_seconds=60,
                        retry_strategy=retry_strategy,
                        error=error,
                    )
                raise
            if record_model_retry is not None:
                record_model_retry(
                    outcome="started",
                    attempt=attempt,
                    max_attempts=max_attempts,
                    wait_seconds=60,
                    retry_strategy=retry_strategy,
                    error=error,
                )
            raise RetryableRateLimitError(ctx.response or AIMessage(content=""))
        ctx.response = response
        return ctx

    def _finalize_response(ctx: ProcessorContext) -> ProcessorContext:
        """质量门禁通过后结算记忆来源，有结果时同步派发 `MemorySourceFinalized` 事件，原样返回 ctx。"""
        source = _accepted_memory_source(ctx)
        if source is not None:
            dispatch_custom_event(SessionPersistenceEventNames.MemorySourceFinalized.value, source)
        return ctx

    async def _afinalize_response(ctx: ProcessorContext) -> ProcessorContext:
        """`_finalize_response` 的异步版本，通过 `adispatch_custom_event` 派发结算事件。"""
        source = _accepted_memory_source(ctx)
        if source is not None:
            await adispatch_custom_event(SessionPersistenceEventNames.MemorySourceFinalized.value, source)
        return ctx

    def _check_quality(ctx: ProcessorContext) -> ProcessorContext:
        """执行质量门禁；门禁抛出（含恢复重试类）异常时，先把本次响应结算为非记忆来源并派发事件再重新抛出。

        原始模型结束事件仍处于待结算状态，显式发布拒绝结果，供独立观察结算事件的宿主使用。
        """
        try:
            return quality_gate(ctx)
        except Exception:
            # Raw model-end events remain pending; publish rejection explicitly
            # for hosts that observe finalization events independently.
            source = finalize_memory_source(ctx.response, accepted=False)
            if source is not None:
                dispatch_custom_event(SessionPersistenceEventNames.MemorySourceFinalized.value, source)
            raise

    # ------------------------------------------------------------------
    # 链组合：_assemble（仅一次）| model_chain（含重试 + 回退）
    # ------------------------------------------------------------------
    # _assemble 不参与重试——装配是幂等的、只应跑一次，
    # 重试时只需重建 model_chain（llm | capture | quality）。
    # with_fallbacks 也只包裹 model_chain——耗尽时返回最后响应。
    # Keep every raw result ineligible until transforms and quality recovery accept it.
    # Rejected attempts and exhausted retry fallbacks never reach finalization.
    def _apply_model_pre(ctx: ProcessorContext) -> ProcessorContext:
        """装配后、请求前触发 ``model_pre``；处理器直接读写 ``ctx``。"""
        hook_runner.model_pre(ctx)
        return ctx

    def _apply_model_post(ctx: ProcessorContext) -> ProcessorContext:
        """模型调用成功后触发 ``model_post``，位于重试单元内、质量门禁之后。

        处理器直接读写 ``ctx``；抛 ``HookRetry`` 转为可重试异常，由 ``with_retry`` 重新调用模型。
        """
        try:
            hook_runner.model_post(ctx)
        except HookRetry as error:
            raise RecoveryRetryError(ctx.response, str(error)) from error
        return ctx

    model_chain = RunnableLambda(_call_llm, _acall_llm) | RunnableLambda(
        _check_quality if track_memory_source else quality_gate
    )
    if hook_runner is not None:
        model_chain = model_chain | RunnableLambda(_apply_model_post)
    if track_memory_source:
        model_chain = model_chain | RunnableLambda(_finalize_response, _afinalize_response)
    # 用重试包装 — 捕获所有 RETRYABLE_EXCEPTIONS
    retryable_model_chain = model_chain.with_retry(
        retry_if_exception_type=RETRYABLE_EXCEPTIONS,
        stop_after_attempt=max_retries + 1,
        wait_exponential_jitter=True,
        exponential_jitter_params={"initial": 0.001},  # 最小化 — 实际等待在 Lambda 中
    )

    # _exhaustion_fallback 是模块级函数（无闭包依赖）

    assembler = RunnableLambda(_assemble)
    if hook_runner is not None:
        assembler = assembler | RunnableLambda(_apply_model_pre)

    model_chain = assembler | retryable_model_chain.with_fallbacks(
        [RunnableLambda(_exhaustion_fallback)],
        exceptions_to_handle=(RetryError,),
    )

    return model_chain
