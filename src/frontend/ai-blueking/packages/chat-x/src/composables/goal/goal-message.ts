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
import { MessageContentType, MessageRole } from '../../ag-ui/types';

import type { GoalActivityMessage, GoalContent, GoalInfo, GoalMessage, Message } from '../../ag-ui/types';

const statuses = new Set(['running', 'paused', 'completed', 'failed', 'cancelled']);
const stepStatuses = new Set([...statuses, 'pending', 'skipped']);
export function isGoalActivity(message: Message): message is GoalActivityMessage {
  return (
    message.role === MessageRole.Activity &&
    message.activityType === MessageContentType.Goal &&
    message.messageId != null &&
    isGoalContent(message.content)
  );
}

/** 仅检查消息能否安全展示。版本递增、来源和任务标识的一致性由使用方在合并时判断。 */
export function isGoalContent(data: unknown): data is GoalContent {
  return (
    hasGoalFields(data) &&
    'tasks' in data &&
    Number.isSafeInteger(data.revision) &&
    data.revision > 0 &&
    Array.isArray(data.tasks) &&
    data.tasks.every(
      task =>
        typeof task?.task_id === 'string' &&
        typeof task.subject === 'string' &&
        typeof task.description === 'string' &&
        stepStatuses.has(task.status),
    )
  );
}

export function isGoalInfo(value: unknown): value is GoalInfo {
  return (
    hasGoalFields(value) &&
    !!value.goal_content.trim() &&
    !('tasks' in value) &&
    !('revision' in value) &&
    'run_id' in value &&
    typeof value.run_id === 'string' &&
    !!value.run_id.trim()
  );
}

/** 摘要只参与目标栏渲染。没有任务和修订号的普通任务组或残缺快照不能作为摘要。 */
export function isGoalMessage(message: Message): message is GoalMessage {
  if (isGoalActivity(message)) return true;
  if (
    message.role !== MessageRole.Activity ||
    message.activityType !== MessageContentType.Goal ||
    message.messageId == null
  ) {
    return false;
  }
  return isGoalInfo(message.content);
}

/** 显式目标只驱动输入区，普通对话拆出的任务组才是可见的消息。 */
export function isGoalTaskGroup(content: unknown): content is GoalContent {
  return isGoalContent(content) && content.goal_content === '';
}

export function isMessageListItem(message: Message) {
  return (
    message.role !== MessageRole.Activity ||
    message.activityType !== MessageContentType.Goal ||
    isGoalTaskGroup(message.content)
  );
}

function hasGoalFields(value: unknown): value is GoalContent | GoalInfo {
  const data = value as GoalContent | GoalInfo;
  return (
    typeof data?.goal_content === 'string' &&
    (data.goal_content === '' || !!data.goal_content.trim()) &&
    statuses.has(data.goal_status) &&
    typeof data.goal_id === 'string' &&
    !!data.goal_id.trim() &&
    typeof data.source_message_id === 'string' &&
    !!data.source_message_id.trim() &&
    Number.isSafeInteger(data.goal_version) &&
    data.goal_version > 0
  );
}
