/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

import type { Ref } from 'vue';

import { buildObservabilityTraceUrl, canOpenAgentObservation, resolveAssistantTraceId } from '@blueking/chat-helper';
import { MessageRole, useClipboard } from '@blueking/chat-x';

import {
  applyRequestOptionsContext,
  buildDocSchemaPayload,
  collectTurnMessages,
  collectTurnMessagesByAnchor,
  findLastUserMessageIdBefore,
} from '../../utils';

import type { ChatBusinessManager } from '../../manager/business/chat-business-manager';
import type { IShortcut } from '../../manager/business/types';
import type { IChatHelper, IRequestOptions } from '../../types';
import type { ChatBotEmitFn } from './use-chatbot-init';
import type { ReportChatBotError } from './use-error-reporter';
import type { IMessage, IUserMessage } from '@blueking/chat-helper';
import type { IToolBtn, Message, Shortcut, TagSchema, UserMessage } from '@blueking/chat-x';

export interface UseToolActionsParams {
  chatBusinessManager: Ref<ChatBusinessManager | null>;
  chatHelper: Ref<IChatHelper | null>;
  cite: Ref<string>;
  emit: ChatBotEmitFn;
  buildShortcutProperty: (shortcut: Shortcut, formModel: Record<string, unknown>) => any;
  focusInput: () => void;
  getShortcutFromMessage: (message: Message) => IShortcut | null;
  /** 返回最新 requestOptions 的 getter（每次调用时读取，确保响应式） */
  getRequestOptions?: () => IRequestOptions | undefined;
  /** 内置「新建分支会话」；由 useForkSession 提供 */
  onFork?: (messages: Message[]) => Promise<void> | void;
  reportError: ReportChatBotError;
  /** 停止生成的统一入口（由 useMessageSender 提供，含 stop / error 事件上报） */
  stopGeneration: () => Promise<void>;
}

export interface UseToolActionsReturn {
  handleAgentAction: (tool: IToolBtn, messages: Message[]) => Promise<string[] | void>;
  handleAgentFeedback: (
    tool: IToolBtn,
    messages: Message[],
    reasonList: string[],
    otherReason: string,
  ) => Promise<void>;
  handleStopStreaming: () => Promise<void>;
  handleUserAction: (tool: IToolBtn, message: Message) => Promise<void>;
  handleUserInputConfirm: (message: Message, content: UserMessage['content'], docSchema: TagSchema) => Promise<void>;
  handleUserShortcutConfirm: (message: Message, formModel: Record<string, unknown>) => Promise<void>;
}

export function useToolActions(params: UseToolActionsParams): UseToolActionsReturn {
  const {
    emit,
    chatHelper,
    chatBusinessManager,
    cite,
    focusInput,
    getShortcutFromMessage,
    buildShortcutProperty,
    getRequestOptions,
    onFork,
    reportError,
    stopGeneration,
  } = params;
  const { copy } = useClipboard();

  /**
   * 处理删除消息（AI 消息组 + 对应的用户消息）
   */
  const handleDeleteMessages = async (aiMessages: Message[]) => {
    if (!chatBusinessManager.value || !chatHelper.value) {
      console.error('[ChatBot] Cannot delete messages: chatBusinessManager not initialized');
      return;
    }

    try {
      const allMessages = chatBusinessManager.value.messages.value as Message[];
      const messagesToDelete = collectTurnMessagesByAnchor(allMessages, aiMessages[0]);
      if (!messagesToDelete) {
        console.error('[ChatBot] Cannot delete messages: AI messages do not map to a single turn');
        return;
      }
      await chatHelper.value.message.deleteMessages(messagesToDelete as IMessage[]);
    } catch (error) {
      reportError(error, 'Failed to delete messages');
    }
  };

  /**
   * 处理重新生成
   */
  const handleRegenerate = async (aiMessages: Message[]) => {
    if (!chatBusinessManager.value || !chatHelper.value) {
      console.error('[ChatBot] Cannot regenerate: chatBusinessManager not initialized');
      return;
    }

    const sessionCode = chatHelper.value.session.current?.value?.sessionCode;
    if (!sessionCode) {
      console.error('[ChatBot] Cannot regenerate: no active session');
      return;
    }

    try {
      await chatBusinessManager.value.regenerateFromAIMessages(aiMessages as any, sessionCode);
    } catch (error) {
      reportError(error, 'Failed to regenerate');
    }
  };

  /**
   * 处理删除用户消息（用户消息 + 对应的 AI 回复）
   */
  const handleDeleteUserMessage = async (userMessage: Message) => {
    if (!chatBusinessManager.value || !chatHelper.value) {
      console.error('[ChatBot] Cannot delete message: chatHelper not initialized');
      return;
    }

    try {
      const allMessages = chatBusinessManager.value.messages.value as Message[];
      const messagesToDelete = collectTurnMessages(allMessages, userMessage);
      if (!messagesToDelete) {
        console.error('[ChatBot] User message not found in messages list');
        return;
      }

      await chatHelper.value.message.deleteMessages(messagesToDelete as IMessage[]);
    } catch (error) {
      reportError(error, 'Failed to delete user message');
    }
  };

  /**
   * 处理 AI 消息工具操作
   */
  const handleAgentAction = async (tool: IToolBtn, messages: Message[]) => {
    if (tool.id === 'cite') {
      const content = messages
        .filter(message => message.role !== MessageRole.Reasoning)
        .map(message => (typeof message.content === 'string' ? message.content : JSON.stringify(message.content || '')))
        .join('\n');
      cite.value = content;
      focusInput();
      return;
    }

    if (tool.id === 'rebuild') {
      await handleRegenerate(messages);
      return;
    }

    if (tool.id === 'fork') {
      await onFork?.(messages);
      return;
    }

    if (tool.id === 'delete') {
      await handleDeleteMessages(messages);
      return;
    }

    if (tool.id === 'copyRequestId') {
      const traceId = resolveAssistantTraceId(messages);
      if (!traceId) return;
      await copy(traceId);
      return;
    }

    if (tool.id === 'agentObservation') {
      const observability = chatHelper.value?.agent.observability?.value;
      if (!observability || !canOpenAgentObservation(observability)) return;
      const url = buildObservabilityTraceUrl(observability.traceUrlTemplate, resolveAssistantTraceId(messages));
      if (!url) return;
      window.open(url, '_blank', 'noopener,noreferrer');
      return;
    }

    if (tool.id === 'like' || tool.id === 'unlike') {
      const rate = tool.id === 'like' ? 5 : 0;
      try {
        const reasons = await chatHelper.value?.session.getSessionFeedbackReasons(rate);
        return reasons || [];
      } catch (error) {
        console.error('[ChatBot] Failed to get feedback reasons:', error);
        return [];
      }
    }

    // 内置 cite/rebuild/fork/delete/like/unlike 已处理；其余交给业务方
    emit('agent-action', tool, messages);
  };

  /**
   * 处理 Agent 反馈提交（like/unlike）
   */
  const handleAgentFeedback = async (
    tool: IToolBtn,
    messages: Message[],
    reasonList: string[],
    otherReason: string,
  ) => {
    if (!chatHelper.value) {
      console.error('[ChatBot] Cannot submit feedback: chatHelper not initialized');
      return;
    }

    const sessionCode = chatHelper.value.session.current?.value?.sessionCode;
    if (!sessionCode) {
      console.error('[ChatBot] Cannot submit feedback: no active session');
      return;
    }

    const allMessages = (chatBusinessManager.value?.messages.value || []) as Message[];
    const userMessageId = findLastUserMessageIdBefore(allMessages, messages[0]);

    if (userMessageId === undefined) {
      console.error('[ChatBot] Cannot submit feedback: no user message found');
      return;
    }

    const rate = tool.id === 'like' ? 5 : 0;

    try {
      await chatHelper.value.session.postSessionFeedback({
        sessionCode,
        sessionContentIds: [userMessageId],
        rate,
        labels: reasonList,
        comment: otherReason,
      });
      emit('feedback', tool, messages[0], reasonList, otherReason);
    } catch (error) {
      reportError(error, 'Failed to submit feedback');
    }
  };

  /**
   * 处理用户消息工具操作
   */
  const handleUserAction = async (tool: IToolBtn, message: Message) => {
    if (tool.id === 'delete') {
      await handleDeleteUserMessage(message);
      return;
    }

    if (tool.id === 'cite') {
      const content = typeof message.content === 'string' ? message.content : JSON.stringify(message.content || '');
      cite.value = content;
      focusInput();
      return;
    }
  };

  /**
   * 处理用户消息编辑确认
   */
  const handleUserInputConfirm = async (message: Message, content: UserMessage['content'], docSchema: TagSchema) => {
    if (!chatHelper.value) {
      console.error('[ChatBot] Cannot edit message: chatHelper not initialized');
      return;
    }

    const sessionCode = chatHelper.value.session.current?.value?.sessionCode;
    if (!sessionCode) {
      console.error('[ChatBot] Cannot edit message: no active session');
      return;
    }

    const messageId = message.id;
    if (messageId === undefined) {
      console.error('[ChatBot] Cannot edit message: message has no id');
      return;
    }

    try {
      const existingProperty = (message as unknown as { property?: Record<string, unknown> }).property;
      const docSchemaPayload = buildDocSchemaPayload(docSchema);
      // 编辑器没再带回标签（例如图片已删除）时，旧 docSchema 不能留着，否则后端仍能读到附件
      const propertyWithoutDocSchema = { ...existingProperty };
      delete propertyWithoutDocSchema.docSchema;
      const nextProperty = docSchemaPayload
        ? { ...existingProperty, docSchema: docSchemaPayload }
        : Object.keys(propertyWithoutDocSchema).length > 0
          ? propertyWithoutDocSchema
          : undefined;
      const mergedProperty = applyRequestOptionsContext(nextProperty, getRequestOptions);
      await chatBusinessManager.value?.resendMessageWithProperty(
        String(messageId),
        sessionCode,
        (content ?? '') as IUserMessage['content'],
        mergedProperty,
      );
    } catch (error) {
      reportError(error, 'Failed to edit and resend message');
    }
  };

  /**
   * 处理用户快捷指令消息编辑确认
   */
  const handleUserShortcutConfirm = async (message: Message, formModel: Record<string, unknown>) => {
    if (!chatBusinessManager.value || !chatHelper.value) {
      console.error('[ChatBot] Cannot edit shortcut message: chatHelper not initialized');
      return;
    }

    const sessionCode = chatHelper.value.session.current?.value?.sessionCode;
    if (!sessionCode) {
      console.error('[ChatBot] Cannot edit shortcut message: no active session');
      return;
    }

    const messageId = message.id;
    if (messageId === undefined) {
      console.error('[ChatBot] Cannot edit shortcut message: message has no id');
      return;
    }

    try {
      const shortcut = getShortcutFromMessage(message);
      if (!shortcut) {
        console.error('[ChatBot] Cannot edit shortcut message: shortcut not found');
        return;
      }

      const property = buildShortcutProperty(shortcut as Shortcut, formModel);
      const mergedProperty = applyRequestOptionsContext(property, getRequestOptions);
      const newContent = String(formModel.input ?? '');

      await chatBusinessManager.value.resendMessageWithProperty(
        String(messageId),
        sessionCode,
        newContent,
        mergedProperty,
      );
    } catch (error) {
      reportError(error, 'Failed to edit shortcut message');
    }
  };

  const handleStopStreaming = stopGeneration;

  return {
    handleAgentAction,
    handleAgentFeedback,
    handleUserAction,
    handleUserInputConfirm,
    handleUserShortcutConfirm,
    handleStopStreaming,
  };
}
