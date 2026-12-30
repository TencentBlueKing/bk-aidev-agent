/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */
import { toRaw } from 'vue';

import {
  type IKnowledgeRag,
  type IMessage,
  type IMessageModule,
  type IReferenceDocument,
  ActivityType,
  MessageRole,
  MessageStatus,
  MessageType,
  formatEventTimestampToCreatedAt,
} from '../message';
import {
  type IActivityDeltaEvent,
  type IActivitySnapshotEvent,
  type IArtifactsGeneratedCustomValue,
  type ICustomEvent,
  type IEvent,
  type IFlowAgentEndCustomValue,
  type IFlowAgentResultCustomValue,
  type IFlowAgentStartCustomValue,
  type IInfoCustomValue,
  type IKnowledgeRagResultCustomValue,
  type IKnowledgeRagTextContentCustomValue,
  type IMessagesSnapshotEvent,
  type IRawEvent,
  type IRunErrorEvent,
  type IRunFinishedEvent,
  type IRunInitializationCustomValue,
  type IRunStartedEvent,
  type IStateDeltaEvent,
  type IStateSnapshotEvent,
  type ISteerAcceptedCustomValue,
  type IStepFinishedEvent,
  type IStepStartedEvent,
  type ITempMessageCustomValue,
  type ITextMessageChunkEvent,
  type ITextMessageContentEvent,
  type ITextMessageEndEvent,
  type ITextMessageStartEvent,
  type IThinkingEndEvent,
  type IThinkingStartEvent,
  type IThinkingTextMessageContentEvent,
  type IThinkingTextMessageEndEvent,
  type IThinkingTextMessageStartEvent,
  type IToolCallArgsEvent,
  type IToolCallChunkEvent,
  type IToolCallEndEvent,
  type IToolCallResultEvent,
  type IToolCallStartEvent,
  CustomEventName,
  EventType,
  FlowTaskState,
  IApprovalResultCustomValue,
  IFlowAgentRestartCustomValue,
  RunFinishedOutcomeType,
  RunInitializationStatus,
} from './type';
import {
  transferMessageApi2Message
} from '../http/transform'
import { stampTraceIdIfEmpty } from '../message/trace-id';
import { getActiveStreamTicket, lookupTranscriptController } from '../message/transcript-internal';

import type { ISSEProtocol } from '../http/fetch';

const finishLoadingMessages = (messages: IMessageModule) => {
  const rows = messages.list.value;
  let last: IMessage | undefined;
  for (let index = rows.length - 1; index >= 0; index--) {
    const row = rows[index];
    if (row.role === MessageRole.User) break;
    if (row.status !== MessageStatus.Streaming && row.status !== MessageStatus.Pending) continue;
    // 保留原有最后一条加载消息的收口逻辑，同时结算本轮其余并行工具。
    last ??= row;
    if (row === last || (row.role === MessageRole.Assistant && row.toolCalls?.length)) {
      row.status = MessageStatus.Complete;
    }
  }
  return last;
};

const findToolOwner = (rows: IMessage[], id: string) => {
  for (let index = rows.length - 1; index >= 0; index--) {
    const item = rows[index];
    if (item.role === MessageRole.User) break;
    if (item.role === MessageRole.Assistant && item.toolCalls?.some(call => call.id === id)) return item;
  }
  return undefined;
};

/**
 * AGUI 协议
 * @param message - 消息模块
 */
export class AGUIProtocol implements ISSEProtocol {
  public messageModule: IMessageModule;
  private onDoneCallback?: () => void;
  private onErrorCallback?: (error: unknown) => void;
  private onMessageCallback?: (message: IEvent) => void;
  private onStartCallback?: () => void;
  /** 记录由 SSE 文本流（START / CHUNK）创建的临时用户消息占位，区分于快照/落库规范消息 */
  private sseUserProjections = new WeakSet<IMessage>();
  /** 本轮 RUN_STARTED.traceId；空表示本轮没有可写入的 id，不擦已打戳消息 */
  private currentRunTraceId = '';

  constructor(params?: {
    onDone?: () => void;
    onError?: (error: unknown) => void;
    onMessage?: (message: IEvent) => void;
    onStart?: () => void;
  }) {
    this.onDoneCallback = params?.onDone;
    this.onErrorCallback = params?.onError;
    this.onMessageCallback = params?.onMessage;
    this.onStartCallback = params?.onStart;
  }

  /**
   * 处理活动增量更新事件
   * 使用 JSON Patch 格式增量更新活动数据
   */
  handleActivityDeltaEvent(_event: IActivityDeltaEvent) {}

  /**
   * 处理活动快照事件
   * 记录活动的完整状态
   */
  handleActivitySnapshotEvent(event: IActivitySnapshotEvent) {
    if (event.activityType === ActivityType.Info) {
      const message = this.messageModule.getMessageByMessageId(event.messageId);
      if (message?.role === MessageRole.Info) {
        message.content = event.content as string;
      }
      return;
    }

    if (event.activityType === ActivityType.Interrupt) {
      const message = this.messageModule.getCurrentLoadingMessage();
      if (message?.role === MessageRole.Interrupt) {
        message.content = event.content as IApprovalResultCustomValue;
        message.status = MessageStatus.Complete;
      }
    }
  }

  handleArtifactsGeneratedCustomEvent(event: ICustomEvent) {
    const message = this.messageModule.list.value.findLast(item => item.role === MessageRole.Assistant);
    if (message) {
      const value = event.value as IArtifactsGeneratedCustomValue;
      message.property ??= {};
      message.property.artifacts = value.artifacts;
    }
  }

  /**
   * 处理自定义事件
   */
  handleCustomEvent(event: ICustomEvent) {
    switch (event.name) {
      case CustomEventName.ArtifactsGenerated:
        this.handleArtifactsGeneratedCustomEvent(event);
        break;
      case CustomEventName.FlowAgentStart:
        this.handleFlowAgentStartCustomEvent(event);
        break;
      case CustomEventName.FlowAgentResult:
        this.handleFlowAgentResultCustomEvent(event);
        break;
      case CustomEventName.FlowAgentEnd:
        this.handleFlowAgentEndCustomEvent(event);
        break;
      case CustomEventName.FlowAgentRestart:
        this.handleFlowAgentRestartCustomEvent(event);
        break;
      case CustomEventName.ReferenceDocument:
        this.handleReferenceDocumentCustomEvent(event);
        break;
      case CustomEventName.KnowledgeRagStart:
        this.handleKnowledgeRagStartCustomEvent(event);
        break;
      case CustomEventName.KnowledgeRagTextContent:
        this.handleKnowledgeRagTextContentCustomEvent(event);
        break;
      case CustomEventName.KnowledgeRagResult:
        this.handleKnowledgeRagResultCustomEvent(event);
        break;
      case CustomEventName.KnowledgeRagEnd:
        this.handleKnowledgeRagEndCustomEvent(event);
        break;
      case CustomEventName.TempMessage:
        this.handleTempMessageCustomEvent(event);
        break;
      case CustomEventName.ApprovalResult:
        this.handleApprovalResultCustomEvent(event);
        break;
      case CustomEventName.FlowAgentUpdate:
        this.handleFlowAgentUpdateCustomEvent(event);
        break;
      case CustomEventName.Info:
        this.handleInfoCustomEvent(event);
        break;
      case CustomEventName.SteerAccepted:
        this.handleSteerAcceptedCustomEvent(event);
        break;
      case CustomEventName.RunInitialization:
        this.handleRunInitializationCustomEvent(event);
        break;
      default:
        break;
    }
  }

  /**
   * 自定义事件 处理流程编排任务结束
   */
  handleFlowAgentEndCustomEvent(event: ICustomEvent) {
    const message = this.messageModule.getCurrentLoadingMessage();
    if (message && message.role === MessageRole.Activity && message.activityType === ActivityType.FlowAgent) {
      // 先把最后一个loading消息标记为complete
      message.status = MessageStatus.Complete;
      // 然后创建一个结束消息
      const value = event.value as IFlowAgentEndCustomValue;
      this.messageModule.plusMessage({
        role: MessageRole.Assistant,
        content: value.map(item => item.task_outputs.join('\n')).join('\n'),
        status: MessageStatus.Complete,
      });
    }
  }

  /**
   * 自定义事件 处理流程编排任务重启
   */
  handleFlowAgentRestartCustomEvent(event: ICustomEvent) {
    const value = event.value as IFlowAgentRestartCustomValue;
    this.messageModule.list.value.forEach(item => {
      if (item.role === MessageRole.Activity && item.activityType === ActivityType.FlowAgent) {
        const isSameTask = (item.content as IFlowAgentResultCustomValue)[0].task_id === value[0].task_id;
        // 通过第一个 task_id 判断是否是同一个任务，是的话直接更新消息状态为 streaming
        if (isSameTask) {
          item.status = MessageStatus.Streaming;
        }
      }
    });
  }

  /**
   * 自定义事件 处理流程编排任务结果（增量更新节点状态）
   */
  handleFlowAgentResultCustomEvent(event: ICustomEvent) {
    const message = this.messageModule.getCurrentLoadingMessage();
    if (message && message.role === MessageRole.Activity && message.activityType === ActivityType.FlowAgent) {
      message.content = event.value as IFlowAgentResultCustomValue;
    }
  }

  /**
   * 自定义事件 处理流程编排任务开始
   */
  handleFlowAgentStartCustomEvent(event: ICustomEvent) {
    const value = event.value as IFlowAgentStartCustomValue;
    this.messageModule.plusMessage({
      role: MessageRole.Activity,
      activityType: ActivityType.FlowAgent,
      content: value.map(item => ({
        nodes: {},
        task_id: item.task_id,
        task_name: '',
        task_outputs: [] as string[],
        task_state: FlowTaskState.Created,
      })),
      status: MessageStatus.Streaming,
    });
  }

  /**
   * 自定义事件 处理流程编排任务更新
   */
  handleFlowAgentUpdateCustomEvent(event: ICustomEvent) {
    const value = event.value as IFlowAgentResultCustomValue;
    this.messageModule.list.value.forEach(item => {
      if (item.role === MessageRole.Activity && item.activityType === ActivityType.FlowAgent) {
        const isSameTask = (item.content as IFlowAgentResultCustomValue)[0].task_id === value[0].task_id;
        // 通过第一个 task_id 判断是否是同一个任务，是的话直接更新消息内容
        if (isSameTask) {
          item.content = value;
        }
      }
    });
  }

  handleInfoCustomEvent(event: ICustomEvent) {
    const value = event.value as IInfoCustomValue;
    this.messageModule.plusMessage({
      role: MessageRole.Info,
      messageId: value.messageId,
      content: value.content,
      status: MessageStatus.Complete,
    });
  }

  /**
   * 自定义事件 处理意图识别结束
   */
  handleKnowledgeRagEndCustomEvent(_event: ICustomEvent) {
    const message = this.messageModule.getCurrentLoadingMessage();
    if (message && message.role === MessageRole.Activity && message.activityType === ActivityType.KnowledgeRag) {
      message.status = MessageStatus.Complete;
    }
  }

  /**
   * 自定义事件 处理意图识别结果
   */
  handleKnowledgeRagResultCustomEvent(event: ICustomEvent) {
    const message = this.messageModule.getCurrentLoadingMessage();
    if (message && message.role === MessageRole.Activity && message.activityType === ActivityType.KnowledgeRag) {
      (message.content as IKnowledgeRag).referenceDocument = event.value as IKnowledgeRagResultCustomValue;
    }
  }

  /**
   * 自定义事件 处理意图识别开始
   */
  handleKnowledgeRagStartCustomEvent(_event: ICustomEvent) {
    this.messageModule.plusMessage({
      role: MessageRole.Activity,
      activityType: ActivityType.KnowledgeRag,
      content: {
        content: '',
        referenceDocument: [],
      },
      status: MessageStatus.Streaming,
    });
  }

  /**
   *  自定义事件 处理意图识别文本
   */
  handleKnowledgeRagTextContentCustomEvent(event: ICustomEvent) {
    const message = this.messageModule.getCurrentLoadingMessage();
    if (message && message.role === MessageRole.Activity && message.activityType === ActivityType.KnowledgeRag) {
      const value = event.value as IKnowledgeRagTextContentCustomValue;
      (message.content as IKnowledgeRag).content = value.cover
        ? value.chunk.content
        : (message.content as IKnowledgeRag).content + value.chunk.content;
    }
  }

  /**
   * 处理消息快照事件
   * 用于同步多端消息状态；chat_completion 首帧会全量返回历史消息（含 created_at）
   */
  handleMessagesSnapshotEvent(event: IMessagesSnapshotEvent) {
    if (!event.messages || event.messages.length === 0) {
      return;
    }
    const rows = event.messages.map(transferMessageApi2Message);
    const controller = lookupTranscriptController(this.messageModule?.list);
    const ticket = getActiveStreamTicket(this);
    if (!controller) {
      if (ticket && !ticket.isLive()) {
        return;
      }
      this.messageModule.list.value = rows;
      return;
    }
    controller.acceptSnapshot(rows, ticket);
  }

  /**
   * 处理原始事件
   * 透传底层 AI 服务的原始事件
   */
  handleRawEvent(_event: IRawEvent) {
    // console.log('Raw:', _event);
  }

  /**
   * 自定义事件 处理参考文档事件
   */
  handleReferenceDocumentCustomEvent(event: ICustomEvent) {
    // 可以在这里处理参考文档事件
    this.messageModule.plusMessage({
      role: MessageRole.Activity,
      activityType: ActivityType.ReferenceDocument,
      content: event.value as IReferenceDocument,
      status: MessageStatus.Complete,
    });
  }

  /**
   * 自定义事件 处理本轮执行前初始化提示（CUSTOM name = 'run.initialization'）
   * 最新消息已是 run.initialization 活动消息时原地覆盖更新，否则新增一条活动消息。
   */
  handleRunInitializationCustomEvent(event: ICustomEvent) {
    const RUN_INITIALIZATION_STATUS_MAP: Record<RunInitializationStatus, MessageStatus> = {
      [RunInitializationStatus.Started]: MessageStatus.Streaming,
      [RunInitializationStatus.Succeeded]: MessageStatus.Complete,
      [RunInitializationStatus.Failed]: MessageStatus.Error,
    };
    const value = event.value as IRunInitializationCustomValue;
    const status = RUN_INITIALIZATION_STATUS_MAP[value.status];
    const list = this.messageModule.list.value;
    const lastMessage = list[list.length - 1];
    if (
      lastMessage &&
      lastMessage.role === MessageRole.Activity &&
      lastMessage.activityType === ActivityType.RunInitialization
    ) {
      lastMessage.content = value;
      lastMessage.status = status;
      return;
    }

    this.messageModule.plusMessage({
      role: MessageRole.Activity,
      activityType: ActivityType.RunInitialization,
      content: value,
      status,
    });
  }

  /**
   * 处理运行错误事件
   */
  handleRunErrorEvent(event: IRunErrorEvent) {
    if (
      event.code === 'CANCELLED' ||
      event.code === 'CANCELLED_BEFORE_DISPATCH' ||
      (!event.code && event.message === '用户已取消')
    ) {
      const ticket = getActiveStreamTicket(this);
      if (!ticket || ticket.isLive()) {
        this.messageModule.settleStoppedTurn(ticket?.sessionCode);
      }
      return;
    }
    finishLoadingMessages(this.messageModule);
    // 然后创建一个错误消息
    this.messageModule.plusMessage({
      role: MessageRole.Assistant,
      content: event.message,
      status: MessageStatus.Error,
    });
  }

  /**
   * 处理运行完成事件
   */
  handleRunFinishedEvent(event: IRunFinishedEvent) {
    const createdAt = formatEventTimestampToCreatedAt(event.timestamp);
    const message = finishLoadingMessages(this.messageModule);
    // 本轮流式消息在落库前没有 createdAt，用 RUN_FINISHED.timestamp 转成 ISO 后补上；已有时间的历史消息不覆盖
    if (createdAt) {
      applyCreatedAtToCurrentRun(this.messageModule.list.value, createdAt);
    }
    // 如果是中断消息，则创建一个中断消息
    if (event.outcome?.type === RunFinishedOutcomeType.Interrupt) {
      this.messageModule.plusMessage({
        role: MessageRole.Interrupt,
        content: event,
        status: MessageStatus.Pending,
        ...(createdAt ? { createdAt } : {}),
      });
    }
    // 二次返回，直接更新消息内容
    if (event.outcome?.type === RunFinishedOutcomeType.Success && message?.role === MessageRole.Interrupt) {
      message.content = event;
    }
  }

  /**
   * 处理运行开始事件
   * 仅从 RUN_STARTED.traceId 更新本轮 id；回放事件忽略。空值清空本轮 id，不擦已打戳消息。
   */
  handleRunStartedEvent(event: IRunStartedEvent) {
    if (event.resume_replay === true) {
      return;
    }
    this.currentRunTraceId = typeof event.traceId === 'string' ? event.traceId.trim() : '';
  }

  /**
   * 处理状态增量更新事件
   */
  handleStateDeltaEvent(_event: IStateDeltaEvent) {
    // 可以在这里实现 JSON Patch 逻辑
    // console.log('StateDelta:', event);
  }

  /**
   * 处理状态快照事件
   */
  handleStateSnapshotEvent(_event: IStateSnapshotEvent) {
    // console.log('StateSnapshot:', event);
  }

  /**
   * 处理步骤完成事件
   */
  handleStepFinishedEvent(_event: IStepFinishedEvent) {
    // console.log('StepFinished:', _event);
  }

  /**
   * 处理步骤开始事件
   */
  handleStepStartedEvent(_event: IStepStartedEvent) {
    // console.log('StepStarted:', _event);
  }

  /**
   * 自定义事件 处理临时消息，转换为 AI 文本消息
   */
  handleTempMessageCustomEvent(event: ICustomEvent) {
    const value = event.value as ITempMessageCustomValue;
    this.messageModule.plusMessage({
      role: MessageRole.Assistant,
      content: value.message,
      status: value.status,
    });
  }

  /**
   * 自定义事件 处理审批结果
   */
  handleApprovalResultCustomEvent(event: ICustomEvent) {
    const value = event.value as IApprovalResultCustomValue;
    const message = this.messageModule.getCurrentLoadingMessage();
    if (message) {
      message.content = value;
      message.status = MessageStatus.Complete;
    }
  }

  private isSseUserProjection(message: IMessage): boolean {
    return message.role === MessageRole.User && this.sseUserProjections.has(toRaw(message));
  }

  private findMessageByEventId(messageId?: string): IMessage | undefined {
    if (!messageId) {
      return undefined;
    }
    const byMessageId = this.messageModule.getMessageByMessageId(messageId);
    if (byMessageId) {
      return byMessageId;
    }
    return this.messageModule.list.value.find(
      item => item.role === MessageRole.User && item.id != null && String(item.id) === messageId,
    );
  }

  /**
   * 自定义事件 处理 Steering 指令被后端吸收
   * 将后端落库后的用户消息插入会话末尾；若已存在同 id / messageId 的文本流占位则升级为规范消息，
   * 若已是规范消息则按需补齐缺失规范字段且不重复插入
   */
  handleSteerAcceptedCustomEvent(event: ICustomEvent) {
    const value = event.value as ISteerAcceptedCustomValue | undefined;
    if (!value?.message) {
      return;
    }
    const nextMessage = transferMessageApi2Message(value.message);
    const existingIndex = this.messageModule.list.value.findIndex(
      item =>
        (nextMessage.id != null && item.id != null && String(item.id) === String(nextMessage.id)) ||
        (nextMessage.messageId != null && item.messageId === nextMessage.messageId),
    );
    if (existingIndex === -1) {
      this.messageModule.plusMessage({
        ...nextMessage,
        status: nextMessage.status || MessageStatus.Complete,
      });
      return;
    }

    const existing = this.messageModule.list.value[existingIndex];
    if (this.isSseUserProjection(existing)) {
      this.messageModule.list.value[existingIndex] = {
        ...existing,
        ...nextMessage,
        status: nextMessage.status || MessageStatus.Complete,
      } as IMessage;
      return;
    }

    const shouldUpgradeContent = !Array.isArray(existing.content) && Array.isArray(nextMessage.content);
    const existingProperty = 'property' in existing ? existing.property : undefined;
    const nextProperty = 'property' in nextMessage ? nextMessage.property : undefined;
    const needsEnrich =
      (existing.id == null && nextMessage.id != null) ||
      (existing.messageId == null && nextMessage.messageId != null) ||
      (existing.createdAt == null && nextMessage.createdAt != null) ||
      (existing.sessionCode == null && nextMessage.sessionCode != null) ||
      shouldUpgradeContent ||
      (!existingProperty && Boolean(nextProperty));
    if (needsEnrich) {
      this.messageModule.list.value[existingIndex] = {
        ...existing,
        ...(existing.id == null && nextMessage.id != null ? { id: nextMessage.id } : {}),
        ...(existing.messageId == null && nextMessage.messageId != null ? { messageId: nextMessage.messageId } : {}),
        ...(existing.createdAt == null && nextMessage.createdAt != null ? { createdAt: nextMessage.createdAt } : {}),
        ...(existing.sessionCode == null && nextMessage.sessionCode != null
          ? { sessionCode: nextMessage.sessionCode }
          : {}),
        ...(shouldUpgradeContent ? { content: nextMessage.content } : {}),
        ...(!existingProperty && nextProperty ? { property: nextProperty } : {}),
      } as IMessage;
    }
  }

  /**
   * 处理文本消息块事件
   */
  handleTextMessageChunkEvent(event: ITextMessageChunkEvent) {
    if (event.role === MessageRole.User) {
      const existing = this.findMessageByEventId(event.messageId);
      if (existing && existing.role === MessageRole.User) {
        if (this.isSseUserProjection(existing) && typeof existing.content === 'string') {
          existing.content += event.delta || '';
        }
        return;
      }
      const created: IMessage = {
        role: MessageRole.User,
        content: event.delta || '',
        status: MessageStatus.Complete,
        messageId: event.messageId,
      };
      this.sseUserProjections.add(toRaw(created));
      this.messageModule.plusMessage(created);
      return;
    }
    const message = this.messageModule.getCurrentLoadingMessage();
    if (message?.role === MessageRole.Assistant && !message.toolCalls?.length) {
      message.content += event.delta || '';
    } else {
      this.messageModule.plusMessage({
        role: event.role as MessageRole.Assistant,
        content: event.delta || '',
        status: MessageStatus.Complete,
        messageId: event.messageId,
      });
    }
  }

  /**
   * 处理文本消息内容事件（流式输出）
   */
  handleTextMessageContentEvent(event: ITextMessageContentEvent) {
    const message = this.findMessageByEventId(event.messageId);
    if (!message) {
      return;
    }
    if (message.role === MessageRole.User) {
      if (this.isSseUserProjection(message) && typeof message.content === 'string') {
        message.content += event.delta;
      }
      return;
    }
    message.content += event.delta;
  }

  /**
   * 处理文本消息结束事件
   */
  handleTextMessageEndEvent(event: ITextMessageEndEvent) {
    const message = this.findMessageByEventId(event.messageId);
    if (!message) {
      return;
    }
    if (message.role === MessageRole.User && !this.isSseUserProjection(message)) {
      return;
    }
    message.status = MessageStatus.Complete;
  }

  /**
   * 处理文本消息开始事件
   * 断线续传时会重放缓存事件：同 messageId 已存在且为规范用户消息时忽略，避免覆盖附件与属性；
   * 助手消息或进行中的文本流占位则重置内容，避免重复气泡/文本翻倍
   */
  handleTextMessageStartEvent(event: ITextMessageStartEvent) {
    const existing =
      event.role === MessageRole.User
        ? this.findMessageByEventId(event.messageId)
        : this.messageModule.getMessageByMessageId(event.messageId);
    if (existing) {
      if (existing.role === MessageRole.User && !this.isSseUserProjection(existing)) {
        return;
      }
      existing.content = '';
      existing.status = MessageStatus.Streaming;
      return;
    }
    const created: IMessage = {
      role: event.role === MessageRole.User ? MessageRole.User : MessageRole.Assistant,
      content: '',
      status: MessageStatus.Streaming,
      messageId: event.messageId,
    };
    if (created.role === MessageRole.User) {
      this.sseUserProjections.add(toRaw(created));
    }
    this.messageModule.plusMessage(created);
  }

  /**
   * 处理思考结束事件
   */
  handleThinkingEndEvent(event: IThinkingEndEvent) {
    const message = this.messageModule.getCurrentLoadingMessage();
    if (message && message.role === MessageRole.Reasoning) {
      message.duration = event.duration;
      message.status = MessageStatus.Complete;
    }
  }

  /**
   * 处理思考开始事件
   */
  handleThinkingStartEvent(_event: IThinkingStartEvent) {
    this.messageModule.plusMessage({
      role: MessageRole.Reasoning,
      content: [],
      status: MessageStatus.Streaming,
    });
  }

  /**
   * 处理思考文本消息内容事件
   */
  handleThinkingTextMessageContentEvent(event: IThinkingTextMessageContentEvent) {
    const message = this.messageModule.getCurrentLoadingMessage();
    if (message && message.role === MessageRole.Reasoning) {
      message.content[message.content.length - 1] += event.delta;
    }
  }

  /**
   * 处理思考文本消息结束事件
   */
  handleThinkingTextMessageEndEvent(_event: IThinkingTextMessageEndEvent) {
    // console.log(_event);
  }

  /**
   * 处理思考文本消息开始事件
   */
  handleThinkingTextMessageStartEvent(_event: IThinkingTextMessageStartEvent) {
    const message = this.messageModule.getCurrentLoadingMessage();
    if (message && message.role === MessageRole.Reasoning) {
      message.content.push('');
    }
  }

  /**
   * 处理工具调用参数事件
   */
  handleToolCallArgsEvent(event: IToolCallArgsEvent) {
    const item = findToolOwner(this.messageModule.list.value, event.toolCallId);
    const call = item?.toolCalls?.find(tool => tool.id === event.toolCallId);
    if (call) {
      call.function.arguments += event.delta;
    }
  }

  /**
   * 处理工具调用块事件
   */
  handleToolCallChunkEvent(_event: IToolCallChunkEvent) {}

  /**
   * 处理工具调用结束事件
   */
  handleToolCallEndEvent(event: IToolCallEndEvent) {
    const owner = findToolOwner(this.messageModule.list.value, event.toolCallId);
    if (owner?.status === MessageStatus.Streaming) {
      owner.status = MessageStatus.Pending;
    }
  }

  /**
   * 处理工具调用结果事件
   */
  handleToolCallResultEvent(event: IToolCallResultEvent) {
    const owner = findToolOwner(this.messageModule.list.value, event.toolCallId);
    if (owner && owner.status !== MessageStatus.Stop) {
      owner.status = event.isError ? MessageStatus.Error : MessageStatus.Complete;
    }
    this.messageModule.plusMessage({
      role: MessageRole.Tool,
      content: event.content,
      duration: event.duration,
      status: event.isError ? MessageStatus.Error : MessageStatus.Complete,
      toolCallId: event.toolCallId,
      messageId: event.messageId,
    });
  }

  /**
   * 处理工具调用开始事件
   */
  handleToolCallStartEvent(event: IToolCallStartEvent) {
    this.messageModule.plusMessage({
      role: MessageRole.Assistant,
      content: '',
      status: MessageStatus.Streaming,
      toolCalls: [
        {
          id: event.toolCallId,
          type: MessageType.Function,
          function: {
            mcpName: event.mcpName,
            name: event.toolCallName,
            arguments: '',
            description: event.description,
            function_type: event.function_type,
          },
        },
      ],
    });
  }

  injectMessageModule(message: IMessageModule) {
    this.messageModule = message;
  }

  onDone() {
    // 回调给上层
    this.onDoneCallback?.();
  }

  onError(error: Error) {
    // 在聊天区域显示错误消息
    this.messageModule?.plusMessage({
      role: MessageRole.Assistant,
      content: error.message,
      status: MessageStatus.Error,
    });
    // 回调给上层
    this.onErrorCallback?.(error);
  }

  onMessage(message: unknown) {
    const event = message as IEvent;
    // 回调给上层
    this.onMessageCallback?.(event);
    // 处理事件
    switch (event.type) {
      case EventType.ActivityDelta:
        this.handleActivityDeltaEvent(event);
        break;
      case EventType.ActivitySnapshot:
        this.handleActivitySnapshotEvent(event);
        break;
      case EventType.Custom:
        this.handleCustomEvent(event);
        break;
      case EventType.MessagesSnapshot:
        this.handleMessagesSnapshotEvent(event);
        break;
      case EventType.Raw:
        this.handleRawEvent(event);
        break;
      case EventType.RunError:
        this.handleRunErrorEvent(event);
        break;
      case EventType.RunFinished:
        this.handleRunFinishedEvent(event);
        break;
      case EventType.RunStarted:
        this.handleRunStartedEvent(event);
        break;
      case EventType.StateDelta:
        this.handleStateDeltaEvent(event);
        break;
      case EventType.StateSnapshot:
        this.handleStateSnapshotEvent(event);
        break;
      case EventType.StepFinished:
        this.handleStepFinishedEvent(event);
        break;
      case EventType.StepStarted:
        this.handleStepStartedEvent(event);
        break;
      case EventType.TextMessageChunk:
        this.handleTextMessageChunkEvent(event);
        break;
      case EventType.TextMessageContent:
        this.handleTextMessageContentEvent(event);
        break;
      case EventType.TextMessageEnd:
        this.handleTextMessageEndEvent(event);
        break;
      case EventType.TextMessageStart:
        this.handleTextMessageStartEvent(event);
        break;
      case EventType.ThinkingEnd:
        this.handleThinkingEndEvent(event);
        break;
      case EventType.ThinkingStart:
        this.handleThinkingStartEvent(event);
        break;
      case EventType.ThinkingTextMessageContent:
        this.handleThinkingTextMessageContentEvent(event);
        break;
      case EventType.ThinkingTextMessageEnd:
        this.handleThinkingTextMessageEndEvent(event);
        break;
      case EventType.ThinkingTextMessageStart:
        this.handleThinkingTextMessageStartEvent(event);
        break;
      case EventType.ToolCallArgs:
        this.handleToolCallArgsEvent(event);
        break;
      case EventType.ToolCallChunk:
        this.handleToolCallChunkEvent(event);
        break;
      case EventType.ToolCallEnd:
        this.handleToolCallEndEvent(event);
        break;
      case EventType.ToolCallResult:
        this.handleToolCallResultEvent(event);
        break;
      case EventType.ToolCallStart:
        this.handleToolCallStartEvent(event);
        break;
      default:
        break;
    }
    this.stampCurrentRunTraceId();
  }

  private stampCurrentRunTraceId() {
    if (!this.messageModule?.list) {
      return;
    }
    stampTraceIdIfEmpty(this.messageModule.list.value, this.currentRunTraceId);
  }

  onStart() {
    this.onStartCallback?.();
  }
}

/** 从列表尾部向前，给本轮尚未带时间的消息补 createdAt，遇到已有时间的历史消息即停 */
function applyCreatedAtToCurrentRun(messages: IMessage[], createdAt: string): void {
  for (let index = messages.length - 1; index >= 0; index--) {
    const item = messages[index];
    if (item.createdAt) {
      break;
    }
    item.createdAt = createdAt;
  }
}
