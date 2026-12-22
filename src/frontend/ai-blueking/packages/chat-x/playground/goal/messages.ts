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
import isEqual from 'lodash/isEqual';

import {
  APPROVAL_STATUS,
  InterruptReason,
  MessageContentType,
  MessageRole,
  MessageStatus,
} from '../../src/ag-ui/types';
import { isGoalActivity, isGoalContent } from '../../src/composables/goal/goal-message';

import type { GoalActivityMessage, GoalContent, Interrupt, Message, UserMessage } from '../../src/ag-ui/types';
import type { GoalActivityRecord, GoalActivitySnapshot, GoalInfo } from './protocol';

type EchoMessage = UserMessage & { inputId?: string };
const validText = (text: unknown) => typeof text === 'string' && text.trim().length > 0;

const positive = (n: number) => Number.isSafeInteger(n) && n > 0;
const reasons = new Set(['revised', 'switched', 'removed', 'mode_cancelled', 'user_stop']);

export interface GoalSelection {
  card?: GoalActivityMessage;
  reason?: 'conflict' | 'missing-card' | 'transition';
}

export interface GoalSnapshotState {
  goalInfo?: GoalInfo | null;
  messages: Message[];
  sessionCode: string;
}

export interface GoalStreamContext {
  runId: string;
  sessionCode: string;
  /** 仅本次新建时填写已保存的用户消息 ID，不能从历史目标标记推断。 */
  sourceMessageId?: string;
}

export function compareGoalCards(previous: GoalActivityMessage, next: GoalActivityMessage) {
  const before = previous.content;
  const after = next.content;
  if (
    before.goal_id !== after.goal_id ||
    before.goal_version !== after.goal_version ||
    before.source_message_id !== after.source_message_id ||
    before.goal_content !== after.goal_content
  )
    return 'conflict';
  if (before.revision === after.revision && !isEqual(before, after)) return 'conflict';
  return after.revision > before.revision ? 'replace' : 'ignore';
}

/** 同一 Run 可沿用多个目标版本，当前卡之前的问询以及已回复的中断都不能继续阻塞。 */
export function getGoalInterrupts(messages: readonly Message[], info: GoalInfo) {
  const pending = new Map<string, Interrupt>();
  const resolved = new Set<string>();
  for (let index = messages.length - 1; index >= 0; index--) {
    const message = messages[index];
    if (message.role === MessageRole.Activity && String(message.messageId) === info.message_id) break;
    if (message.role !== MessageRole.Interrupt || message.content.runId !== info.run_id) continue;
    const { result, outcome } = message.content;
    if (result) {
      // attach 可能再次回放原问题。已结算的同一个 interruptId 始终优先。
      resolved.add(result.interruptId);
      pending.delete(result.interruptId);
    }
    if (outcome?.type !== 'interrupt') continue;

    for (const item of outcome.interrupts) {
      if (resolved.has(item.id)) continue;
      const status = item.reason === InterruptReason.AIDevToolApproval ? item.metadata?.ticket?.status : undefined;
      if (
        item.reason === InterruptReason.UserQuestion ||
        (item.reason === InterruptReason.AIDevToolApproval &&
          (status === APPROVAL_STATUS.PENDING || status === APPROVAL_STATUS.DRAFT))
      ) {
        if (!pending.has(item.id)) pending.set(item.id, item);
      } else {
        pending.delete(item.id);
        resolved.add(item.id);
      }
    }
  }
  return [...pending.values()];
}

/** 传入宿主已拼好正文的 UserMessage 及可选 rawEvent.data。分帧和重放只更新同一正式气泡。 */
export function mergeGoalUserEcho(
  messages: readonly Message[],
  message: EchoMessage,
  data?: { input_id?: string; message?: { property?: { goal_mode?: boolean } } },
): Message[] {
  const index = messages.findIndex(
    item => item.role === MessageRole.User && String(item.messageId) === String(message.messageId),
  );
  const previous = messages[index] as EchoMessage | undefined;
  const inputId = data?.input_id ?? message.inputId ?? previous?.inputId;
  const marked = data?.message?.property?.goal_mode;
  const next: EchoMessage = {
    ...previous,
    ...message,
    ...(inputId && { inputId }),
    property: {
      ...previous?.property,
      ...message.property,
      ...(typeof marked === 'boolean' && { goal_mode: marked }),
    },
  };
  const updated = messages.slice();
  if (index < 0) updated.push(next);
  else updated[index] = next;
  return updated;
}

/**
 * 一次只归并一张卡。实时帧的会话和运行来自连接，历史与 stop 回执来自记录。
 * 在停止、换版、重连时，旧卡仍可更新自己的记录，不能借着较大的 revision 抢回当前指针。
 */
export function reduceGoalSnapshot(
  state: GoalSnapshotState,
  record: GoalActivityRecord | GoalActivitySnapshot,
  live?: GoalStreamContext,
): GoalSnapshotState & { conflict?: true } {
  const streaming = 'activityType' in record;
  const { messages, sessionCode, goalInfo } = state;
  const unchanged = { messages, sessionCode, goalInfo };
  if ((streaming ? live?.sessionCode : record.session_code) !== sessionCode) return unchanged;
  const conflict = { ...unchanged, conflict: true } as const;
  const id = streaming ? record.messageId : record.message_id;
  const data = record.content;
  if (!validText(id) || !validSnapshot(data)) return conflict;
  if (
    streaming
      ? record.type !== 'ACTIVITY_SNAPSHOT' || record.activityType !== 'GOAL' || record.replace !== true
      : record.role !== 'activity' || record.activity_type !== 'GOAL' || record.status !== 'complete'
  )
    return conflict;
  const index = messages.findIndex(message => String(message.messageId) === String(id));
  const previous = messages[index];
  const card: GoalActivityMessage = {
    ...previous,
    role: MessageRole.Activity,
    activityType: MessageContentType.Goal,
    status: MessageStatus.Complete,
    content: data,
    messageId: id,
    id: (!streaming && record.id != null ? record.id : previous?.id) ?? id,
    createdAt: streaming ? previous?.createdAt : (record.created_at ?? previous?.createdAt),
  };
  if (previous) {
    if (!isGoalActivity(previous)) return conflict;
    const decision = compareGoalCards(previous, card);
    if (decision === 'conflict') return conflict;
    if (decision === 'ignore') {
      if (previous.id === card.id && previous.createdAt === card.createdAt) return unchanged;
      // 先见 SSE 时只有逻辑 ID，历史可补齐记录元数据，业务内容仍使用更新的修订。
      const enriched = messages.slice();
      enriched[index] = { ...previous, id: card.id, createdAt: card.createdAt };
      return { ...unchanged, messages: enriched };
    }
  } else if (
    messages.some(
      m => isGoalActivity(m) && m.content.goal_id === data.goal_id && m.content.goal_version === data.goal_version,
    )
  )
    return conflict;

  const updated = messages.slice();
  if (index < 0) updated.push(card);
  else updated[index] = card;
  let pointer = goalInfo;
  const current =
    goalInfo?.goal_id === data.goal_id && goalInfo.message_id === id && goalInfo.goal_version === data.goal_version;
  // 完成时仅结束 Run，保留目标指针以便继续查看、切换或显式删除。
  if (current && data.goal_status === 'cancelled' && data.reason !== 'revised') {
    pointer = null;
  } else if (streaming && live && data.goal_content && data.goal_status === 'running') {
    const created =
      !previous && live.sourceMessageId === data.source_message_id && (!goalInfo || current) && data.goal_version === 1;
    const revised =
      goalInfo?.goal_id === data.goal_id && goalInfo.run_id === live.runId && data.goal_version > goalInfo.goal_version;
    if (created || revised) {
      pointer = { goal_id: data.goal_id, goal_version: data.goal_version, message_id: id, run_id: live.runId };
    }
  }
  return { sessionCode, messages: updated, goalInfo: pointer };
}

/** 详情指针是恢复时唯一的选卡依据。缺卡时通知补齐，绝不回退到列表里的最后一张。 */
export function resolveGoalCard(messages: readonly Message[], info?: GoalInfo | null): GoalSelection {
  if (!info) return {};
  const card = messages.find(m => m.role === MessageRole.Activity && String(m.messageId) === String(info.message_id));
  if (!card) return { reason: 'missing-card' };
  if (
    !isGoalActivity(card) ||
    !card.content.goal_content ||
    card.content.goal_id !== info.goal_id ||
    card.content.goal_version !== info.goal_version ||
    messages.some(
      m =>
        m !== card &&
        isGoalActivity(m) &&
        m.content.goal_id === info.goal_id &&
        m.content.goal_version >= info.goal_version,
    )
  ) {
    return { reason: 'conflict' };
  }
  if (card.content.goal_status === 'cancelled' && card.content.reason === 'revised') {
    return { reason: 'transition', card };
  }
  return { card };
}

function validSnapshot(data: GoalContent) {
  if (
    !isGoalContent(data) ||
    !validText(data.goal_id) ||
    !validText(data.source_message_id) ||
    !positive(data.goal_version) ||
    !positive(data.revision) ||
    (data.goal_content !== '' && !validText(data.goal_content)) ||
    (data.reason !== undefined && !reasons.has(data.reason))
  )
    return false;
  const ids = new Set<string>();
  for (const task of data.tasks) {
    if (
      !validText(task.task_id) ||
      ids.has(task.task_id) ||
      !validText(task.subject) ||
      (task.blocked_by !== undefined && !(Array.isArray(task.blocked_by) && task.blocked_by.every(validText))) ||
      (task.owner !== undefined && typeof task.owner !== 'string') ||
      (task.active_form !== undefined && typeof task.active_form !== 'string')
    )
      return false;
    ids.add(task.task_id);
  }
  return true;
}
