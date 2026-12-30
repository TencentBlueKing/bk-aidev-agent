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
import type { ComputedRef, MaybeRef, Ref } from 'vue';
import { computed, ref as deepRef, shallowRef, toValue, watch, watchEffect } from 'vue';

import {
  type AssistantMessage,
  type Message,
  APPROVAL_STATUS,
  InterruptReason,
  MessageContentType,
  MessageRole,
  MessageStatus,
} from '../ag-ui/types';
import { LOADING_MESSAGE_ID, RenderMode } from '../common/constants';
import { t } from '../lang/lang';
import { generateUUID, getMessageArtifacts } from '../utils';

import type { InterruptMessage, UserQuestionInterrupt } from '../ag-ui/types/interrupt';
import type { InfoMessage } from '../ag-ui/types/messages';
import type { SessionArtifact } from './use-artifact-preview';

export type MessageGroup = {
  checked: boolean;
  isHover: boolean;
  messages: Message[];
  pause?: boolean;
  startTime?: number; // 执行时间
  type: MessageRole;
  uid: string;
};

const pendingApprovalStatusSet = new Set([APPROVAL_STATUS.PENDING, APPROVAL_STATUS.DRAFT]);

const isRunInitialization = (message: Message) =>
  message.role === MessageRole.Activity && message.activityType === MessageContentType.RunInitialization;

/**
 * 从后往前查找最近一条仍在等待用户响应（outcome=interrupt）的 UserQuestion 中断。
 * 供 ChatContainer 在 chat-input 上方渲染交互浮层。
 */
const findActiveUserQuestion = (messages: Message[]): undefined | UserQuestionInterrupt => {
  for (let index = messages.length - 1; index >= 0; index--) {
    const message = messages[index];
    if (message.role !== MessageRole.Interrupt) continue;
    const content = (message as InterruptMessage).content;
    if (content?.outcome?.type !== 'interrupt') continue;
    const question = content.outcome.interrupts.find(item => item.reason === InterruptReason.UserQuestion);
    if (question) return question as UserQuestionInterrupt;
  }
  return undefined;
};

const countPendingApprovalInterrupts = (messages: Message[]): number =>
  messages.reduce((count, message) => {
    if (message.role !== MessageRole.Interrupt) {
      return count;
    }
    const content = (message as InterruptMessage).content;
    if (content?.outcome?.type !== 'interrupt') {
      return count;
    }
    const pendingCount = content.outcome.interrupts.filter(
      item =>
        item.reason === InterruptReason.AIDevToolApproval &&
        pendingApprovalStatusSet.has(item.metadata?.ticket?.status),
    ).length;
    return count + pendingCount;
  }, 0);

export const useMessageGroup = (options: {
  messages: ComputedRef<Message[]>;
  renderMode?: MaybeRef<RenderMode>;
  selectedUserMessages: Ref<Message[] | undefined>;
}) => {
  const messageGroups = deepRef<MessageGroup[]>([]);
  /**
   * 是否为分享模式
   */
  const isShareMode = shallowRef(false);

  // 历史快照中 END 后可能只有取消终态，缺少 RESULT 的工具应随该轮停止。
  const settleGroup = (messages: Message[]) => {
    if (!messages.some(message => message.status === MessageStatus.Stop)) return messages;
    return messages.map(message =>
      message.role === MessageRole.Assistant && message.toolCalls?.some(call => !call.toolMessage)
        ? { ...message, status: MessageStatus.Stop }
        : message,
    );
  };

  watchEffect(() => {
    let assistantMessages: Message[] = [];
    const list: MessageGroup[] = [];
    for (const message of options.messages.value) {
      if (!message?.uid) {
        message.uid = generateUUID();
      }
      // 初始化进度可能在正文到达后仍留在原列表里，不参与回答的折叠、复制和分享。
      if (isRunInitialization(message)) continue;

      // 分支会话的分叉点提示单独成组：排在上一轮回复的工具栏之后，也不并入该轮的复制 / 删除 / 反馈范围
      const isForkInfo = message.role === MessageRole.Info && !!(message as InfoMessage).property?.fork_info;
      if (message.role === MessageRole.User || isForkInfo) {
        if (assistantMessages.length > 0) {
          list.push({
            messages: settleGroup(assistantMessages),
            type: MessageRole.Assistant,
            isHover: false,
            checked: false,
            uid: generateUUID(),
            pause: assistantMessages?.some(m => m.property?.extra?.pause) ?? false,
          });
          assistantMessages = [];
        }
        list.push({
          messages: [message],
          type: isForkInfo ? MessageRole.Info : MessageRole.User,
          isHover: false,
          checked: false,
          uid: generateUUID(),
        });
        continue;
      }

      if (message.role === MessageRole.Tool) {
        const assistantToolMessage = assistantMessages.findLast(
          m => m.role === MessageRole.Assistant && m.toolCalls?.some(t => t.id === message.toolCallId),
        ) as AssistantMessage | undefined;
        if (assistantToolMessage) {
          const toolCall = assistantToolMessage.toolCalls?.find(t => t.id === message.toolCallId);
          if (toolCall) {
            toolCall.toolMessage = message;
          }
          assistantToolMessage.status = message.error
            ? MessageStatus.Error
            : assistantToolMessage.status || MessageStatus.Complete;
          continue;
        }
      }
      assistantMessages.push(message);
    }
    if (assistantMessages.length > 0) {
      list.push({
        messages: settleGroup(assistantMessages),
        type: MessageRole.Assistant,
        isHover: false,
        checked: false,
        uid: generateUUID(),
        pause: assistantMessages?.some(m => m.property?.extra?.pause) ?? false,
      });
    }
    const last = options.messages.value.at(-1);
    if (last && (last.role === MessageRole.User || isRunInitialization(last)) && toValue(options.renderMode) !== RenderMode.Share) {
      // 只有等待首条响应的占位才使用 LOADING_MESSAGE_ID。初始化事件沿用原对象，接收 helper 的原地更新。
      const loadingMessage: Message = last.role === MessageRole.User
        ? {
            role: MessageRole.Loading,
            content: '',
            status: MessageStatus.Pending,
            messageId: '',
            id: LOADING_MESSAGE_ID,
            uid: generateUUID(),
          }
        : last;
      list.push({
        messages: [loadingMessage],
        type: MessageRole.Loading,
        isHover: false,
        checked: false,
        uid: generateUUID(),
      });
    }
    messageGroups.value = list;
  });

  /**
   * 会话级文件产物：收集助手产物与具有 outputId 的上传附件，
   * 以 outputId 为唯一键去重，保留最后一次出现（列表顺序同最后一次出现的相对顺序）。
   */
  const sessionArtifacts = computed<SessionArtifact[]>(() => {
    // delete + set：同 key 覆盖内容，并把该项挪到 Map 末尾，保证「最后出现」顺序
    const byOutputId = new Map<string, SessionArtifact>();
    for (const message of options.messages.value) {
      for (const file of getMessageArtifacts(message)) {
        if (byOutputId.has(file.outputId)) {
          byOutputId.delete(file.outputId);
        }
        byOutputId.set(file.outputId, file);
      }
    }
    return Array.from(byOutputId.values());
  });

  const activeUserQuestionInterrupt = computed(() => findActiveUserQuestion(options.messages.value));
  const pendingApprovalCount = computed(() => countPendingApprovalInterrupts(options.messages.value));
  const pendingApprovalTipText = computed(() => {
    if (!pendingApprovalCount.value) {
      return '';
    }
    return t('当前会话有 {count} 个待审批单，如需继续，请先取消审批').replace(
      '{count}',
      String(pendingApprovalCount.value),
    );
  });

  /**
   * 是否为全选
   */
  const isAllSelected = computed(() => {
    return messageGroups.value?.filter(group => group.type === MessageRole.User).every(group => group.checked);
  });

  /**
   * 切换全选
   * @param isAllSelected - 是否全选
   */
  const onToggleShareAll = (isAllSelected: boolean) => {
    options.selectedUserMessages.value = isAllSelected
      ? messageGroups.value?.filter(group => group.type === MessageRole.User).flatMap(group => group.messages)
      : [];
  };
  /**
   * 取消分享
   */
  const onCancelShare = () => {
    options.selectedUserMessages.value = [];
    isShareMode.value = false;
  };

  /**
   * 确认分享
   * @returns 分享的消息
   */
  const onConfirmShare = () => {
    return (
      messageGroups.value
        ?.filter(group => group.checked && group.type === MessageRole.User)
        .flatMap(group => group.messages) ?? []
    );
  };

  watch(
    options.selectedUserMessages,
    selectedList => {
      if (!messageGroups.value.length) return;
      for (const [index, group] of messageGroups.value.entries()) {
        if (group.type === MessageRole.Assistant) {
          continue;
        }
        const isChecked = selectedList?.some(m => group.messages.some(s => m.id === s.id)) ?? false;
        group.checked = isChecked;
        if (group.type === MessageRole.User) {
          const relatedGroup = messageGroups.value.at(index + 1);
          if (relatedGroup) {
            relatedGroup.checked = isChecked;
          }
        }
      }
    },
    {
      immediate: true,
      flush: 'post',
    },
  );

  return {
    messageGroups,
    sessionArtifacts,
    activeUserQuestionInterrupt,
    pendingApprovalCount,
    pendingApprovalTipText,
    isShareMode,
    isAllSelected,
    onToggleShareAll,
    onCancelShare,
    onConfirmShare,
  };
};
