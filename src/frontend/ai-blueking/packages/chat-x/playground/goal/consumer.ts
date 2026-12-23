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

import { type GoalContent, type Message, MessageRole } from '../../src/ag-ui/types';
import { type GoalSnapshotState, getGoalInterrupts, removeGoal, resolveGoalCard } from './messages';

import type { GoalAction, GoalDraft } from '../../src/types';
import type { GoalEditBinding, GoalReceipt, GoalRecover, GoalSteer, GoalStop, SendRequest } from './protocol';

export interface DemoSession {
  messages: Message[];
  notice?: string;
  goal: Omit<GoalSnapshotState, 'messages'> & { activeRunId: null | string };
}

const requestId = () =>
  globalThis.crypto?.randomUUID?.() ?? `goal-${Date.now()}-${Math.random().toString(36).slice(2)}`;

/** 每个示例会话有独立的请求和重试状态。ChatContainer 无需知道运行 ID、保存顺序或命令回执。 */
export function createGoalConsumer(state: DemoSession, send: SendRequest, waitForRunEnd?: (runId: string) => Promise<void>) {
  const { goal } = state;
  const { sessionCode } = goal;
  const current = () => resolveGoalCard(state.messages);
  let saved: undefined | { draft: GoalDraft; edit?: GoalEditBinding; id: string; mode: 'cancel' | 'enable' };
  let retry: GoalSteer | undefined;
  let recovery: GoalRecover | undefined;
  let waiting: undefined | { request: GoalStop; resolve: (applied: boolean) => void };

  function reject(message: string) {
    state.notice = message;
    return false;
  }
  function failed(result: GoalReceipt) {
    return reject('message' in result ? result.message : '目标发生变化，请刷新消息后重试');
  }

  async function start(draft: GoalDraft, mode: 'cancel' | 'enable', edit?: GoalEditBinding) {
    const savedMessageId = saved?.mode === mode && isEqual(saved.draft, draft) && isEqual(saved.edit, edit) ? saved.id : undefined;
    if (savedMessageId && state.messages.findLast(m => m.role === MessageRole.User)?.messageId !== savedMessageId) {
      return reject('发起消息已变化，请重新选择目标');
    }
    const result = await send({ kind: 'start', sessionCode, draft, goal_mode: mode, savedMessageId, edit });
    saved = undefined;
    if (result.status === 'started' && result.sessionCode === sessionCode) return true;
    if ('savedMessageId' in result && result.savedMessageId) saved = { draft, mode, edit, id: result.savedMessageId };
    return failed(result);
  }

  // 收尾阶段只有 STEER_RUN_ENDED 可以有序补发。等待后重新核对当前会话、目标、版本和执行。
  async function editPaused(info: GoalContent, runId: string, input: string) {
    const latest = current()?.content;
    if (!input.trim() || goal.activeRunId || goal.sessionCode !== sessionCode ||
        latest?.goal_status !== 'paused' || latest.goal_id !== info.goal_id ||
        latest.goal_version !== info.goal_version || goal.runId !== runId ||
        getGoalInterrupts(state.messages, latest.source_message_id, runId).length) return reject('暂停状态已变化，请重新确认');
    return start({ entry: 'input', content: input, docSchema: [] }, 'enable', {
      goal_id: info.goal_id, expected_goal_version: info.goal_version, previous_run_id: runId,
    });
  }

  async function steer(info: GoalContent, runId: string, input: string, mode: 'cancel' | 'enable') {
    if (goal.activeRunId !== runId || !input.trim()) return reject('当前目标不可修改');
    const request: GoalSteer =
      retry?.goal_id === info.goal_id && retry.input === input && retry.goal_mode === mode
        ? retry
        : { kind: 'steer', sessionCode, goal_id: info.goal_id, goal_mode: mode, message_id: requestId(), input };
    const result = await send(request);
    retry = result.status === 'unknown' ? request : undefined;
    if (mode === 'enable' && result.status === 'rejected' && result.code === 'STEER_RUN_ENDED') {
      if (goal.activeRunId === runId) await waitForRunEnd?.(runId);
      return editPaused(info, runId, input);
    }
    if ('message_id' in result && result.message_id === request.message_id && result.session_code === sessionCode) return true;
    return failed(result);
  }

  function pendingStop(request: GoalStop, result: GoalReceipt) {
    return result.status === 'unknown' || (result.status === 'accepted' && result.command_id === request.command_id &&
      result.session_code === sessionCode && result.goal_id === request.goal_id);
  }

  function finishStop(request: GoalStop, result: GoalReceipt) {
    if (result.status !== 'applied' || !('goal_status' in result) ||
        result.command_id !== request.command_id || result.session_code !== sessionCode ||
        result.goal_id !== request.goal_id || result.goal_version < request.expected_goal_version ||
        result.goal_status !== (request.action === 'pause_goal' ? 'paused' : 'cancelled')) return failed(result);
    const info = current()?.content;
    const { runId } = goal;
    // 先入队的编辑可能已经换版。只允许同一执行的回执更新当前会话。
    if (info && (info.goal_id !== result.goal_id || runId !== request.run_id ||
        info.goal_version > result.goal_version)) return reject('目标已变化，请重新确认');
    if (result.goal_status === 'paused' && info?.goal_version !== result.goal_version) {
      return reject('任务已暂停，请刷新会话获取最新目标');
    }
    if (info) {
      // 暂停回执只确认执行已停止，等真实活动更新步骤、修订号和目标状态。
      if (result.goal_status === 'cancelled') {
        const next = removeGoal({ ...goal, messages: state.messages });
        goal.runId = next.runId;
        goal.retired = next.retired;
        state.messages = next.messages;
      }
      goal.activeRunId = null;
    }
    state.notice = '';
    return true;
  }

  // 示范把收到 202 / 503 的请求原样投回 stop/。示例用按钮控制重发时间，线上按退避策略调度。
  async function recheckStop() {
    const pending = waiting;
    if (!pending) return;
    const result = await send(pending.request);
    if (waiting !== pending || pendingStop(pending.request, result)) return;
    waiting = undefined;
    pending.resolve(finishStop(pending.request, result));
  }

  async function stop(info: GoalContent, runId: string, action: GoalStop['action']) {
    const request: GoalStop = {
      kind: 'stop', sessionCode, action, command_id: requestId(),
      goal_id: info.goal_id, expected_goal_version: info.goal_version, run_id: runId,
    };
    const result = await send(request);
    if (!pendingStop(request, result)) return finishStop(request, result);
    state.notice = '等待停止结果，请点击「确认停止生效」';
    return new Promise<boolean>(resolve => { waiting = { request, resolve }; });
  }

  async function onGoalAction(action: GoalAction): Promise<boolean> {
    if (waiting) return false;
    state.notice = '';
    const card = current();
    const info = card?.content;
    const { runId } = goal;
    if (action.kind === 'create') {
      if (info || goal.activeRunId) return reject('当前会话有正在执行的任务');
      return start(action.draft, 'enable');
    }
    const { message } = action;
    if (
      !info ||
      !runId ||
      card.messageId !== message.messageId ||
      info.source_message_id !== message.content.source_message_id ||
      info.goal_id !== message.content.goal_id ||
      info.goal_version !== message.content.goal_version ||
      (goal.activeRunId && goal.activeRunId !== runId)
    )
      return reject('目标已变化，请重新确认');
    if (action.kind === 'delete') return stop(info, runId, 'cancel_goal');
    if (getGoalInterrupts(state.messages, info.source_message_id, runId).length) return reject('请先处理当前问询或审批');
    if (action.kind === 'pause') {
      if (goal.activeRunId !== runId || card.content.goal_status !== 'running') return false;
      return stop(info, runId, 'pause_goal');
    }
    if (action.kind === 'edit') {
      if (info.goal_status === 'paused' && !goal.activeRunId) return editPaused(info, runId, action.content);
      if (info.goal_status !== 'running' && info.goal_status !== 'paused') return false;
      return steer(info, runId, action.content, 'enable');
    }
    if (action.kind === 'exit') {
      if (!goal.activeRunId) return start(action.draft, 'cancel');
      if (action.draft.entry !== 'input' || typeof action.draft.content !== 'string')
        return reject('执行中请使用文本补充');
      return steer(info, runId, action.draft.content, 'cancel');
    }
    if (action.kind !== 'switch' || !(await stop(info, runId, 'cancel_goal')) || current() || goal.activeRunId)
      return false;
    const started = await start(action.draft, 'enable');
    if (!started) state.notice = `原目标已停止，新目标未启动。${state.notice}`;
    return started;
  }

  function pause() {
    const card = current();
    return card ? onGoalAction({ kind: 'pause', message: card }) : false;
  }

  async function recover(action: 'continue' | 'retry') {
    const info = current()?.content;
    const { runId } = goal;
    if (waiting || !info || !runId || goal.activeRunId || getGoalInterrupts(state.messages, info.source_message_id, runId).length) return false;
    if (info.goal_status !== (action === 'continue' ? 'paused' : 'failed')) return false;
    state.notice = '';
    const request: GoalRecover = recovery?.goal_id === info.goal_id && recovery.expected_goal_version === info.goal_version &&
      recovery.previous_run_id === runId && recovery.goal_action === action ? recovery : {
        kind: 'recover', sessionCode, command_id: requestId(), goal_action: action,
        goal_id: info.goal_id, expected_goal_version: info.goal_version, previous_run_id: runId,
      };
    // 在发送前就固定命令。JSON applied 不携带新 Run，等新执行的快照更新绑定后再换键。
    recovery = request;
    const result = await send(request);
    if (result.status === 'rejected' && recovery === request) recovery = undefined;
    if ('command_id' in result && result.command_id === request.command_id) {
      if (result.status === 'resumed') return true;
      if (result.status === 'applied' && !('goal_status' in result) &&
          result.goal_id === info.goal_id && result.goal_version === info.goal_version) return true;
    }
    return failed(result);
  }

  return { onGoalAction, pause, recover, recheckStop };
}
