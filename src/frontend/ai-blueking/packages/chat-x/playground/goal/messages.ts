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
import { isGoalActivity, isGoalContent, isGoalInfo, isGoalMessage } from '../../src/composables/goal/goal-message';

import type {
  GoalActivityMessage,
  GoalContent,
  GoalInfoMessage,
  GoalMessage,
  Interrupt,
  Message,
  UserMessage,
} from '../../src/ag-ui/types';
import type { GoalActivitySnapshot, GoalInfo } from './protocol';

type EchoMessage = UserMessage & { inputId?: string };
const validText = (text: unknown) => typeof text === 'string' && text.trim().length > 0;

const positive = (n: number) => Number.isSafeInteger(n) && n > 0;
const reasons = new Set(['revised', 'removed', 'mode_cancelled']);

export interface GoalSnapshotState {
  goalInfo: GoalInfo | null;
  messages: Message[];
  /** 已经退出、删除的目标不允许由缓存重放恢复。随会话释放。 */
  retired?: ReadonlySet<string>;
  revising?: boolean;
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

/** 成功回执只能确认目标状态。若暂停快照尚未到达，先展示摘要，不能把旧进度冒充暂停快照。 */
export function applyGoalStop(state: GoalSnapshotState, status: 'cancelled' | 'paused'): GoalSnapshotState {
  const info = state.goalInfo;
  if (!info || (status === 'paused' && info.goal_status === status)) return state;
  const history = state.messages.filter(m => !isGoalMessage(m) || !m.content.goal_content);
  if (status === 'cancelled') {
    return {
      ...state,
      goalInfo: null,
      messages: history,
      revising: false,
      retired: new Set(state.retired).add(info.goal_id),
    };
  }
  const goalInfo = { ...info, goal_status: status };
  return { ...state, goalInfo, messages: [...history, summaryMessage(state.sessionCode, goalInfo)] };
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
    if (message.role === MessageRole.User && String(message.messageId) === info.source_message_id) break;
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

/** 首尾 MESSAGES_SNAPSHOT 只替换聊天记录。临时任务跟随来源消息，历史中没有来源时放在末尾。 */
export function mergeGoalHistory(messages: Message[], history: Message[]) {
  const bySource = new Map<string, GoalMessage[]>();
  for (const activity of messages.filter(isGoalMessage)) {
    const source = activity.content.source_message_id;
    const group = bySource.get(source) ?? [];
    group.push(activity);
    bySource.set(source, group);
  }
  const next: Message[] = [];
  for (const message of history) {
    if (isGoalMessage(message)) continue;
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
  const { goalInfo: info, messages } = state;
  const { content, messageId } = frame;
  const conflict = { ...state, conflict: true } as const;
  if (
    frame.type !== 'ACTIVITY_SNAPSHOT' ||
    frame.activityType !== 'GOAL' ||
    frame.replace !== true ||
    !validText(messageId) ||
    !validSnapshot(content)
  )
    return conflict;

  const explicit = content.goal_content !== '';
  if (explicit) {
    if (state.retired?.has(content.goal_id)) return state;
    if (info?.goal_id !== content.goal_id) {
      if (
        active(info) ||
        content.goal_version !== 1 ||
        content.goal_status !== 'running' ||
        live.sourceMessageId !== content.source_message_id
      )
        return state;
    } else {
      if (!active(info) || content.goal_version < info.goal_version) return state;
      const stopped = info.goal_status === 'paused' || info.goal_status === 'failed';
      // 只有摘要时没有 revision 可比较。旧流结束前的 running 不能撤销已确认的暂停或失败。
      if (live.runId === info.run_id) {
        if (stopped && content.goal_status === 'running') return state;
      } else if (!stopped || live.previousRunId !== info.run_id) return state;
      if (content.goal_version === info.goal_version) {
        if (state.revising) return state;
        if (content.goal_content !== info.goal_content || content.source_message_id !== info.source_message_id)
          return conflict;
      }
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

  // 普通任务组可以独立保留。显式目标只向组件提供当前版本，旧版用户原文始终留在对话中。
  const withoutGoal = messages.filter(m => !isGoalMessage(m) || !m.content.goal_content);
  if (content.goal_status === 'cancelled') {
    if (content.reason === 'revised' && info) {
      return { ...state, messages: [...withoutGoal, summaryMessage(state.sessionCode, info)], revising: true };
    }
    return applyGoalStop(state, 'cancelled');
  }
  return {
    ...state,
    goalInfo: toInfo(content, live.runId),
    messages: index < 0 ? [...withoutGoal, card] : updated,
    revising: false,
  };
}

export function resolveGoalCard(messages: readonly Message[], info?: GoalInfo | null): GoalMessage | undefined {
  if (!active(info)) return;
  return messages.findLast(
    (message): message is GoalMessage =>
      isGoalMessage(message) &&
      message.content.goal_id === info.goal_id &&
      message.content.goal_version === info.goal_version &&
      message.content.source_message_id === info.source_message_id &&
      message.content.goal_content === info.goal_content &&
      message.content.goal_status === info.goal_status,
  );
}

/** 冷启动只使用详情和历史。来源气泡可能已经被截断，不能据此推断有无目标。 */
export function restoreGoalSession(
  sessionCode: string,
  history: Message[],
  detail?: GoalInfo | null,
): GoalSnapshotState {
  const messages = history.filter(message => !isGoalMessage(message));
  const goalInfo = isGoalInfo(detail) ? detail : null;
  if (active(goalInfo)) messages.push(summaryMessage(sessionCode, goalInfo));
  return { sessionCode, messages, goalInfo };
}

function active(info?: GoalInfo | null): info is GoalInfo {
  return !!info && info.goal_status !== 'completed' && info.goal_status !== 'cancelled';
}

function summaryMessage(sessionCode: string, info: GoalInfo): GoalInfoMessage {
  const id = `summary:${sessionCode}:${info.goal_id}:${info.goal_version}`;
  return {
    id,
    messageId: id,
    role: MessageRole.Activity,
    activityType: MessageContentType.Goal,
    status: MessageStatus.Complete,
    content: info,
  };
}

function toInfo(content: GoalContent, run_id: string): GoalInfo {
  const { goal_id, goal_version, goal_content, goal_status, source_message_id } = content;
  return { goal_id, goal_version, goal_content, goal_status, source_message_id, run_id };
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
