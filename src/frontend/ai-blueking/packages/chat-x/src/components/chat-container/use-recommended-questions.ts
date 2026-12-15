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
import { computed, onScopeDispose, shallowRef, watch } from 'vue';

import { type Message, MessageRole, MessageStatus } from '../../ag-ui/types';
import { type GetRecommendedQuestions, normalizeRecommendedQuestions } from '../ai-questions/recommended-questions';
import { isMessageGenerating } from '../chat-message/message-process/message-process-status';

import type { MessageGroup } from '../../composables/use-message-group';

const answerStatuses = new Set([
  MessageStatus.Complete,
  MessageStatus.Completed,
  MessageStatus.Success,
  MessageStatus.Error,
]);

// 重建消息对象时 uid 可能变化，优先按业务 messageId 关联。缺失或空串时才使用 uid，避免回填 id 打断推荐。
const getMessageKey = (message?: Message) => {
  if (!message) return;
  const { messageId } = message;
  return messageId != null && messageId !== '' ? messageId : message.uid ?? message.id;
};

export function useRecommendedQuestions(options: {
  getGroups: () => MessageGroup[];
  getProvider: () => GetRecommendedQuestions | undefined;
  getStatus: () => MessageStatus | undefined;
  isWaitingForUser?: () => boolean;
}) {
  const recommendedQuestions = shallowRef<string[]>([]);
  let requestId = 0;
  let pendingUser: number | string | undefined;
  let submittedUserIndex = -1;

  const turn = computed(() => {
    const provider = options.getProvider();
    if (!provider) return;
    const status = options.getStatus();
    if (status === MessageStatus.StopLoading || status === MessageStatus.Stop || status === MessageStatus.Disabled)
      return;

    const groups = options.getGroups();
    const last = groups.at(-1);
    if (!last) return;
    const userIndex = groups.length - (last.type === MessageRole.User ? 1 : 2);
    const userMessage = groups[userIndex]?.messages[0];
    if (userMessage?.role !== MessageRole.User) return;
    const generating = isMessageGenerating(status);
    // 恢复生成时中断卡片可能还在，直到本轮结束才会更新为已处理。
    if (!generating) {
      const tail = last.messages.at(-1);
      if (last.pause || options.isWaitingForUser?.() || tail?.role === MessageRole.Pause) return;
      if (tail?.role === MessageRole.Interrupt && tail.content?.outcome?.type === 'interrupt') return;
    }
    const userKey = getMessageKey(userMessage);
    const answer =
      !generating && last.type === MessageRole.Assistant
        ? last.messages.findLast(message => message.role === MessageRole.Assistant)
        : undefined;
    const assistantMessage = answer && answerStatuses.has(answer.status) ? answer : undefined;
    return { userIndex, userKey, userMessage, generating, assistantMessage, provider };
  });

  const dismiss = () => {
    pendingUser = undefined;
    submittedUserIndex = -1;
    requestId++;
    if (recommendedQuestions.value.length) recommendedQuestions.value = [];
  };
  onScopeDispose(dismiss);

  const beginSend = () => {
    dismiss();
    // 建连前就失败时可能从未进入 Streaming。只为这次本地发送新增的提问兜底，
    // 期间临时用户消息可能被服务端消息替换，不能提前锁定它的标识。
    if (options.getProvider()) submittedUserIndex = options.getGroups().length;
  };

  watch(
    [
      () => turn.value?.userKey,
      () => turn.value?.generating,
      () => getMessageKey(turn.value?.assistantMessage),
    ],
    async () => {
      const current = turn.value;
      if (!current || current.generating) {
        dismiss();
        if (current?.generating) pendingUser = current.userKey;
        return;
      }
      // 只消费实际生成或本地发送的轮次，历史回显、删除末轮均不能触发补拉。
      if (pendingUser !== current.userKey && submittedUserIndex !== current.userIndex) {
        dismiss();
        return;
      }
      const { userMessage, assistantMessage, provider } = current;
      if (!assistantMessage) return;
      pendingUser = undefined;
      submittedUserIndex = -1;
      const id = ++requestId;
      try {
        const questions = await provider({ userMessage, assistantMessage });
        // 新一轮、重新生成、切换会话或卸载后，旧 Promise 即便最后返回也不能覆盖当前推荐。
        if (id === requestId) recommendedQuestions.value = normalizeRecommendedQuestions(questions);
      } catch {
        // 推荐是可选的附加内容，加载和失败均不打扰对话。
      }
    },
    { immediate: true },
  );

  return { recommendedQuestions, beginSend, dismiss };
}
