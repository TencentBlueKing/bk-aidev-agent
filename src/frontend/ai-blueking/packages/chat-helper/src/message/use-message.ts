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
import { ref } from 'vue';

import { createTranscriptController, registerTranscriptController } from './transcript-internal';
import { type IMessage, MessageRole, MessageStatus } from './type';

import type { IMediatorModule } from '../mediator';

/**
 * 生成临时消息 ID
 */
const generateTempId = () => `temp_${Date.now()}_${Math.random().toString(36).slice(2, 9)}`;

/**
 * 使用消息模块，主要做业务的组合
 * @param http - HTTP 模块
 * @returns 消息模块
 */
export const useMessage = (mediator: IMediatorModule) => {
  const list = ref<IMessage[]>([]);
  const isListLoading = ref(false);
  const isDeleteLoading = ref(false);
  /** 历史消息清空或模块重置时递增（兼容旧观测点） */
  const clearRevision = ref(0);
  /** 历史消息成功清空或模块重置事件：带明确目标 sessionCode（null 表示全局 reset） */
  const clearedMessagesEvent = ref<{ seq: number; sessionCode: string | null }>({ seq: 0, sessionCode: null });

  const controller = createTranscriptController(mediator, {
    list,
    isListLoading,
    isDeleteLoading,
    clearRevision,
    clearedMessagesEvent,
  });
  registerTranscriptController(list, controller);

  const getMessages = (sessionCode: string): Promise<void> | undefined => controller.getMessages(sessionCode);

  /**
   * 清空消息列表 & 调用接口删除所有数据
   * - 先校验当前 list 归属与 active session 一致，防止切会话尚未加载完成时误删旧会话消息
   * - 仅移除调用瞬间捕获的消息快照，成功后再按稳定 ID 精确清掉同会话期间被刷回的旧行，绝不误清其他会话或新消息
   */
  const clearMessages = async () => controller.clearMessages();

  const modifyMessage = (message: IMessage) => {
    controller.modifyMessage(message);
  };

  const plusMessage = (message: IMessage) => {
    controller.plusMessage(message);
  };

  const getCurrentLoadingMessage = () => {
    return list.value.findLast(item => [MessageStatus.Pending, MessageStatus.Streaming].includes(item.status));
  };

  /**
   * 用户停止时把本轮尾段消息收成终态。
   * 范围：最后一条 User 之后，跳过 Interrupt（中断卡片本身为 Pending，等待用户处理）。
   * 尾段没有助手正文（仅有思考 / 工具调用，或完全为空）时补一条「用户已取消」（前端显示为停止），
   * 与后端取消回写规则一致：后端仅在无助手文本输出时补写该条，刷新前后条目相同。
   */
  const settleStoppedTurn = (sessionCode?: string) => {
    if (!controller.settleStoppedTurnAllowed(sessionCode)) {
      return;
    }
    const messages = list.value;
    let lastUserIndex = -1;
    messages.forEach((item, index) => {
      if (item.role === MessageRole.User) {
        lastUserIndex = index;
      }
    });
    const tail = messages.slice(lastUserIndex + 1);
    const nonInterruptTail = tail.filter(item => item.role !== MessageRole.Interrupt);
    const lastAssistant = nonInterruptTail.findLast(
      item => item.role === MessageRole.Assistant && typeof item.content === 'string' && item.content.trim() !== '',
    );
    const results = new Set(tail.flatMap(item => (item.role === MessageRole.Tool ? [item.toolCallId] : [])));
    nonInterruptTail.forEach(item => {
      // END 只结束参数生成，RESULT 才能证明工具执行完毕。
      const unresolved = item.role === MessageRole.Assistant && item.toolCalls?.some(call => !results.has(call.id));
      if (
        item.status === MessageStatus.Streaming ||
        item.status === MessageStatus.Pending ||
        (item.status === MessageStatus.Complete && (unresolved || item === lastAssistant))
      ) {
        item.status = MessageStatus.Stop;
        controller.recordLocalEdit(item);
      }
    });
    if (!lastAssistant) {
      const cancelledMessage: IMessage = {
        role: MessageRole.Assistant,
        content: '用户已取消',
        status: MessageStatus.Stop,
        ...(sessionCode ? { sessionCode } : {}),
      };
      controller.plusMessage(cancelledMessage);
    }
  };

  const getMessageByMessageId = (id: string) => {
    return list.value.find(item => item.messageId === id);
  };

  /**
   * 创建并添加消息（乐观更新）
   * 1. 立即在前端显示消息（使用临时 ID）
   * 2. 同时调用后端 API
   * 3. API 返回后更新为真实 ID
   * 4. 失败时标记为错误状态
   */
  const createAndPlusMessage = async (message: IMessage) => {
    const tempId = generateTempId();
    const capturedSessionCode = message.sessionCode;
    const optimisticMessage: IMessage = {
      ...message,
      id: tempId,
      messageId: tempId,
    };
    const displayed = controller.plusMessage(optimisticMessage);
    const view = displayed ? controller.captureView() : undefined;

    try {
      const res = await mediator.http?.message.plusMessage(message);

      if (res && displayed && view && controller.canSettleDisplayedWrite(view, optimisticMessage)) {
        const mergedMessage: IMessage = {
          ...res,
          ...('property' in message && message.property ? { property: message.property } : {}),
        };
        if (capturedSessionCode && !mergedMessage.sessionCode) {
          mergedMessage.sessionCode = capturedSessionCode;
        }
        controller.replaceRow(optimisticMessage, mergedMessage);
      }
    } catch (error) {
      if (displayed && view && controller.canSettleDisplayedWrite(view, optimisticMessage)) {
        const failedMessage: IMessage = {
          ...optimisticMessage,
          status: MessageStatus.Error,
        };
        controller.replaceRow(optimisticMessage, failedMessage);
      }
      throw error;
    }
  };

  /**
   * 批量删除消息（乐观更新）
   * 1. 立即从列表中移除消息
   * 2. 调用后端 API
   * 3. 失败时恢复消息
   * 接口只需要传 user message id 列表
   */
  const deleteMessages = async (messages: IMessage[]) => controller.deleteMessages(messages);

  /**
   * 分享消息
   * 提取 user message id 列表，调用后端分享接口
   * @param sessionCode 会话编码
   * @param messages 要分享的消息列表
   * @param expiredAt 过期时间（可选）
   * @returns 分享结果（包含 share_url）
   */
  const shareMessages = async (sessionCode: string, messages: IMessage[], expiredAt?: number) => {
    const contentIds = messages.reduce((acc, item) => {
      if (item.role === MessageRole.User) {
        acc.push(item.id);
      }
      return acc;
    }, [] as string[]);

    if (contentIds.length <= 0) {
      return;
    }

    return mediator.http?.message.shareMessages(sessionCode, contentIds, expiredAt);
  };

  /**
   * 拉取服务端消息，按 messageId 给本地缺少 id 的消息（流式消息只有 messageId）回填持久化 id。
   * 不整表替换 list，避免打断当前渲染；返回服务端列表，供调用方按轮次对齐。
   */
  const syncMessageIds = async (sessionCode: string): Promise<IMessage[]> => {
    const view = controller.captureView();
    const eligible = new Set(list.value);
    const res = (await mediator.http?.message.getMessages(sessionCode)) ?? [];
    if (!controller.isCurrent(view)) {
      return res;
    }
    const idByMessageId = new Map<string, IMessage['id']>();
    for (const item of res) {
      if (item.messageId && item.id != null) {
        idByMessageId.set(item.messageId, item.id);
      }
    }
    for (const item of list.value) {
      if (!eligible.has(item)) {
        continue;
      }
      if (item.id == null && item.messageId && idByMessageId.has(item.messageId)) {
        item.id = idByMessageId.get(item.messageId);
        controller.recordLocalEdit(item);
      }
    }
    return res;
  };

  const getFlowAgentTaskInfo = (taskId: number) => mediator.http?.message.getFlowAgentTaskInfo(taskId);

  const getFlowAgentTaskNodeInfo = (taskId: number, nodeId: string) =>
    mediator.http?.message.getFlowAgentTaskNodeInfo(taskId, nodeId);

  const reset = () => {
    controller.reset();
    clearRevision.value += 1;
    clearedMessagesEvent.value = {
      seq: clearedMessagesEvent.value.seq + 1,
      sessionCode: null,
    };
  };

  return {
    list,
    isListLoading,
    isDeleteLoading,
    clearRevision,
    clearedMessagesEvent,
    getMessages,
    clearMessages,
    getCurrentLoadingMessage,
    settleStoppedTurn,
    getMessageByMessageId,
    modifyMessage,
    plusMessage,
    createAndPlusMessage,
    deleteMessages,
    shareMessages,
    syncMessageIds,
    getFlowAgentTaskInfo,
    getFlowAgentTaskNodeInfo,
    reset,
  };
};

export type IMessageModule = ReturnType<typeof useMessage>;
