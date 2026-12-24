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
import { isGoalActivity, isGoalContent, latestGoalActivity } from '../../src/composables/goal/goal-message';

import type {
  GoalActivityMessage,
  GoalContent,
  Interrupt,
  Message,
  UserMessage,
} from '../../src/ag-ui/types';
import type { GoalActivitySnapshot } from './protocol';

type EchoMessage = UserMessage & { inputId?: string };
const validText = (text: unknown) => typeof text === 'string' && text.trim().length > 0;

const positive = (n: number) => Number.isSafeInteger(n) && n > 0;
const reasons = new Set(['revised', 'removed', 'mode_cancelled']);

export interface GoalSnapshotState {
  messages: Message[];
  /** 已经退出、删除的目标不允许由缓存重放恢复。随会话释放。 */
  retired?: ReadonlySet<string>;
  /** 执行归属独立于活动内容，暂停、失败后仍用于校验恢复命令。 */
  runId?: string;
  sessionCode: string;
}

export interface GoalStreamContext {
  /** 只有已确认绑定旧执行的新 Run 才能跨执行恢复同一目标。 */
  previousRunId?: string;
  runId: string;
  sessionCode: string;
  /** 仅本次新建时填写已保存的用户消息 ID，不能从历史目标标记推断。 */
  sourceMessageId?: string;
}

export function removeGoal(state: GoalSnapshotState): GoalSnapshotState {
  const card = latestGoalActivity(state.messages);
  if (!card) return state;
  return {
    ...state,
    runId: undefined,
    messages: state.messages.filter(m => !isGoalActivity(m) || !m.content.goal_content),
    retired: new Set(state.retired).add(card.content.goal_id),
  };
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
export function getGoalInterrupts(messages: readonly Message[], sourceMessageId: string, runId: string) {
  const pending = new Map<string, Interrupt>();
  const resolved = new Set<string>();
  for (let index = messages.length - 1; index >= 0; index--) {
    const message = messages[index];
    if (message.role === MessageRole.User && String(message.messageId) === sourceMessageId) break;
    if (message.role !== MessageRole.Interrupt || message.content.runId !== runId) continue;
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

/** 首尾 MESSAGES_SNAPSHOT 只替换聊天记录。临时任务跟随来源消息，历史中没有来源时放在末尾。 */
export function mergeGoalHistory(messages: Message[], history: Message[]) {
  const bySource = new Map<string, GoalActivityMessage[]>();
  for (const activity of messages.filter(isGoalActivity)) {
    const source = activity.content.source_message_id;
    const group = bySource.get(source) ?? [];
    group.push(activity);
    bySource.set(source, group);
  }
  const next: Message[] = [];
  for (const message of history) {
    if (isGoalActivity(message)) continue;
    next.push(message);
    if (message.role !== MessageRole.User) continue;
    const source = String(message.messageId);
    next.push(...(bySource.get(source) ?? []));
    bySource.delete(source);
  }
  for (const remaining of bySource.values()) next.push(...remaining);
  return next;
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

/** 仅处理当前连接的全量活动。先校验会话和执行归属，再比较正文版本、同版修订。 */
export function reduceGoalSnapshot(
  state: GoalSnapshotState,
  frame: GoalActivitySnapshot,
  live: GoalStreamContext,
): GoalSnapshotState & { conflict?: true } {
  if (state.sessionCode !== live.sessionCode || !validText(live.runId)) return state;
  const { messages, runId } = state;
  const current = latestGoalActivity(messages)?.content;
  const { content, messageId } = frame;
  const conflict = { ...state, conflict: true } as const;
  if (
    frame.type !== 'ACTIVITY_SNAPSHOT' ||
    frame.activityType !== MessageContentType.Goal ||
    frame.replace !== true ||
    !validText(messageId) ||
    !validSnapshot(content)
  )
    return conflict;

  const explicit = content.goal_content !== '';
  if (explicit) {
    if (state.retired?.has(content.goal_id)) return state;
    if (current?.goal_id !== content.goal_id) {
      const canStart = !current || current.goal_status === 'completed' ||
        (current.goal_status === 'cancelled' && current.reason !== 'revised');
      if (
        !canStart ||
        content.goal_version !== 1 ||
        content.goal_status !== 'running' ||
        live.sourceMessageId !== content.source_message_id
      )
        return state;
    } else {
      if (!runId || current.goal_status === 'completed' || content.goal_version < current.goal_version) return state;
      // 换版时保留旧版的真实终态，只有新版快照可以重新打开目标。
      if (current.goal_status === 'cancelled' &&
          (current.reason !== 'revised' || content.goal_version === current.goal_version)) return state;
      const stopped = current.goal_status === 'paused' || current.goal_status === 'failed';
      if (live.runId === runId) {
        if (stopped && content.goal_status === 'running') return state;
      } else if (!stopped || live.previousRunId !== runId) return state;
      if (content.goal_version === current.goal_version &&
          (content.goal_content !== current.goal_content || content.source_message_id !== current.source_message_id))
        return conflict;
    }
  }

  const index = messages.findIndex(message => String(message.messageId) === messageId);
  const previous = messages[index];
  const card: GoalActivityMessage = {
    ...previous,
    id: previous?.id ?? messageId,
    messageId,
    role: MessageRole.Activity,
    activityType: MessageContentType.Goal,
    status: MessageStatus.Complete,
    content,
  };
  if (previous) {
    if (!isGoalActivity(previous)) return conflict;
    const decision = compareGoalCards(previous, card);
    if (decision === 'conflict') return conflict;
    if (decision === 'ignore') return state;
  } else if (
    messages.some(
      m =>
        isGoalActivity(m) && m.content.goal_id === content.goal_id && m.content.goal_version === content.goal_version,
    )
  )
    return conflict;

  const updated = messages.slice();
  if (index < 0) updated.push(card);
  else updated[index] = card;
  if (!explicit) return { ...state, messages: updated };

  if (content.goal_status === 'cancelled' && content.reason !== 'revised') return removeGoal(state);
  // 普通任务组独立保留，显式目标只向组件提供当前版本。旧版用户原文始终留在对话中。
  const next = index < 0 ? updated.filter(m => m === card || !isGoalActivity(m) || !m.content.goal_content) : updated;
  return { ...state, runId: live.runId, messages: next };
}

export function resolveGoalCard(messages: readonly Message[]): GoalActivityMessage | undefined {
  const card = latestGoalActivity(messages);
  if (card && card.content.goal_status !== 'completed' && card.content.goal_status !== 'cancelled') return card;
}

/** 刷新只恢复已有的完整活动。历史用户标记和执行 ID 都不能产生一张目标卡。 */
export function restoreGoalSession(
  sessionCode: string,
  history: readonly Message[],
  runId?: string,
): GoalSnapshotState {
  const latest = latestGoalActivity(history);
  const messages = history.filter(message => {
    if (message.role !== MessageRole.Activity || message.activityType !== MessageContentType.Goal) return true;
    return isGoalActivity(message) && validSnapshot(message.content) && (!message.content.goal_content || message === latest);
  });
  return { sessionCode, messages, runId: latest && messages.includes(latest) ? runId : undefined };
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
