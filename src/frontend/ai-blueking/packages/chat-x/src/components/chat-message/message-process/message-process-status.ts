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
import { InterruptReason, MessageContentType, MessageRole, MessageStatus } from '../../../ag-ui/types/constants';
import { isGoalActivity, isGoalTaskGroup } from '../../../composables/goal/goal-message';

import type { Message } from '../../../ag-ui/types';

/** 会话仍在生成；「停止生成」按钮与过程状态栏共用这一判断 */
const GENERATING_MESSAGE_STATUSES = new Set<MessageStatus>([
  MessageStatus.Streaming,
  MessageStatus.StopLoading,
  MessageStatus.Fetching,
  MessageStatus.Pending,
]);

export type ProcessLabelKey = '处理中' | '失败' | '已停止' | '已完成' | '已禁用';

/** 入参为容器级 messageStatus，不是单条消息的状态 */
export const isMessageGenerating = (status?: MessageStatus) =>
  status !== undefined && GENERATING_MESSAGE_STATUSES.has(status);

/**
 * 生成中统一显示「处理中」。
 * 终态文案看最后一条：失败 / 停止 / 禁用各自独立，其余归为「已完成」。
 */
export const resolveProcessLabelKey = (
  messages: readonly { status?: MessageStatus }[],
  generating: boolean,
): ProcessLabelKey => {
  if (generating) {
    return '处理中';
  }
  switch (messages.at(-1)?.status) {
    case MessageStatus.Error:
      return '失败';
    case MessageStatus.Stop:
      return '已停止';
    case MessageStatus.Disabled:
      return '已禁用';
    default:
      return '已完成';
  }
};

/** 任务卡及其问询、审批由自己显示状态。外层 complete 不能用来推断目标完成。 */
export const onlyGoalCards = (messages: readonly unknown[]) => {
  let hasGoal = false;
  for (const item of messages) {
    const message = item as Message;
    if (message?.role === MessageRole.Interrupt) continue;
    if (!message || !isGoalActivity(message)) return false;
    hasGoal = true;
  }
  return hasGoal;
};

export const shouldShowMessageProcess = (group: { messages: readonly unknown[]; type: string }) =>
  group.type === MessageRole.Assistant && group.messages.length > 0 && !onlyGoalCards(group.messages);

/** 终态从最后一条 assistant 或更早的流程 / 第三方审批开始保留；生成中或没有 assistant 时不折叠 */
export const resolveProcessCollapseIndex = (messages: readonly Message[], generating: boolean) => {
  if (generating) {
    return 0;
  }
  let collapseIndex = 0;
  for (let index = messages.length - 1; index >= 0; index--) {
    if (messages[index].role === MessageRole.Assistant) {
      collapseIndex = index;
      break;
    }
  }
  // 前序出现流程或审批时，从首次出现的位置起全部保留，包括审批处理后的回显。
  for (let index = 0; index < collapseIndex; index++) {
    const message = messages[index];
    if (
      message.role === MessageRole.Activity &&
      (message.activityType === MessageContentType.FlowAgent ||
        (message.activityType === MessageContentType.Goal && isGoalTaskGroup(message.content)))
    ) {
      return index;
    }
    if (message.role === MessageRole.Interrupt) {
      const outcome = message.content?.outcome;
      const result = message.content?.result;
      if (
        (outcome?.type === 'interrupt' &&
          outcome.interrupts.some(item => item.reason === InterruptReason.AIDevToolApproval)) ||
        (outcome?.type === 'success' && result?.reason === InterruptReason.AIDevToolApproval)
      ) {
        return index;
      }
    }
  }
  return collapseIndex;
};
