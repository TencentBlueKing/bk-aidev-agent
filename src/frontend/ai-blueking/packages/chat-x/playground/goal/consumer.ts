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

import { type Message, MessageRole } from '../../src/ag-ui/types';
import { getGoalInterrupts, resolveGoalCard } from './messages';

import type { GoalAction, GoalDraft } from '../../src/types';
import type { GoalCommand, GoalInfo, GoalReceipt, GoalSteer, SendRequest } from './protocol';

export interface DemoSession {
  messages: Message[];
  notice?: string;
  goal: {
    activeRunId: null | string;
    commandResults?: GoalCommand[];
    goalInfo: GoalInfo | null;
    sessionCode: string;
  };
}

const requestId = () =>
  globalThis.crypto?.randomUUID?.() ?? `goal-${Date.now()}-${Math.random().toString(36).slice(2)}`;

/** 每个示例会话有独立的请求和重试状态。ChatContainer 无需知道运行 ID、保存顺序或命令回执。 */
export function createGoalConsumer(state: DemoSession, send: SendRequest) {
  const { goal } = state;
  const { sessionCode } = goal;
  let saved: undefined | { draft: GoalDraft; id: string; mode: 'cancel' | 'enable' };
  let retry: GoalSteer | undefined;
  let waiting: undefined | { id: string; resolve: (applied: boolean) => void; target: GoalInfo };

  function reject(message: string) {
    state.notice = message;
    return false;
  }
  function failed(result: GoalReceipt) {
    return reject('message' in result ? result.message : '目标发生变化，请刷新消息后重试');
  }

  async function start(draft: GoalDraft, mode: 'cancel' | 'enable') {
    const savedMessageId = saved?.mode === mode && isEqual(saved.draft, draft) ? saved.id : undefined;
    if (savedMessageId && state.messages.findLast(m => m.role === MessageRole.User)?.messageId !== savedMessageId) {
      return reject('发起消息已变化，请重新选择目标');
    }
    const result = await send({ kind: 'start', sessionCode, draft, goal_mode: mode, savedMessageId });
    saved = undefined;
    if (result.status === 'started' && result.sessionCode === sessionCode) return true;
    if ('savedMessageId' in result && result.savedMessageId) saved = { draft, mode, id: result.savedMessageId };
    return failed(result);
  }

  async function steer(info: GoalInfo, input: string, mode: 'cancel' | 'enable') {
    if (goal.activeRunId !== info.run_id || !input.trim()) return reject('当前目标不可修改');
    const request: GoalSteer =
      retry?.goal_id === info.goal_id && retry.input === input && retry.goal_mode === mode
        ? retry
        : { kind: 'steer', sessionCode, goal_id: info.goal_id, goal_mode: mode, message_id: requestId(), input };
    const result = await send(request);
    retry = result.status === 'unknown' ? request : undefined;
    if (
      (result.status === 'published' || result.status === 'unchanged') &&
      result.message_id === request.message_id &&
      result.session_code === sessionCode
    )
      return true;
    return failed(result);
  }

  // 202 只代表已受理。此处由模拟回查通知，确认原命令作用于原卡后才允许下一次启动。
  function receiveCommand(command: GoalCommand) {
    if (waiting?.id !== command.command_id || command.goal_id !== waiting.target.goal_id) return;
    if (command.status !== 'applied' && command.status !== 'rejected') return;
    const { target, resolve } = waiting;
    waiting = undefined;
    state.notice = command.status === 'rejected' ? command.message : '';
    resolve(
      command.status === 'applied' &&
        command.goal_version === target.goal_version &&
        command.message_id === target.message_id,
    );
  }

  async function stop(info: GoalInfo, action: 'cancel_goal' | 'pause_goal') {
    const command_id = requestId();
    const result = await send({
      kind: 'stop',
      sessionCode,
      action,
      command_id,
      goal_id: info.goal_id,
      expected_goal_version: info.goal_version,
      run_id: info.run_id,
    });
    if (result.status === 'applied' && result.command_id === command_id) {
      const record = result.activity;
      return (
        record.session_code === sessionCode &&
        record.message_id === info.message_id &&
        record.content.goal_id === info.goal_id &&
        record.content.goal_version === info.goal_version &&
        record.content.goal_status === (action === 'pause_goal' ? 'paused' : 'cancelled')
      );
    }
    if (result.status === 'unknown' || (result.status === 'accepted' && result.command_id === command_id)) {
      state.notice = '等待停止结果，请点击「确认停止生效」';
      return new Promise<boolean>(resolve => {
        waiting = { id: command_id, target: info, resolve };
        goal.commandResults?.forEach(receiveCommand);
      });
    }
    return failed(result);
  }

  async function onGoalAction(action: GoalAction): Promise<boolean> {
    if (waiting) return false;
    state.notice = '';
    const info = goal.goalInfo;
    if (action.kind === 'create') {
      if (info || goal.activeRunId) return reject('当前会话有正在执行的任务');
      return start(action.draft, 'enable');
    }
    const { message } = action;
    const { card, reason } = resolveGoalCard(state.messages, info);
    if (
      !info ||
      !card ||
      reason ||
      info.message_id !== String(message.messageId) ||
      info.goal_id !== message.content.goal_id ||
      info.goal_version !== message.content.goal_version ||
      (goal.activeRunId && goal.activeRunId !== info.run_id)
    )
      return reject('目标已变化，请重新确认');
    if (action.kind === 'delete') return stop(info, 'cancel_goal');
    if (getGoalInterrupts(state.messages, info).length) return reject('请先处理当前问询或审批');
    if (action.kind === 'pause') {
      if (goal.activeRunId !== info.run_id || card.content.goal_status !== 'running') return false;
      return stop(info, 'pause_goal');
    }
    if (action.kind === 'edit') return steer(info, action.content, 'enable');
    if (action.kind === 'exit') {
      if (!goal.activeRunId) return start(action.draft, 'cancel');
      if (action.draft.entry !== 'input' || typeof action.draft.content !== 'string')
        return reject('执行中请使用文本补充');
      return steer(info, action.draft.content, 'cancel');
    }
    if (action.kind !== 'switch' || !(await stop(info, 'cancel_goal')) || goal.goalInfo || goal.activeRunId)
      return false;
    const started = await start(action.draft, 'enable');
    if (!started) state.notice = `原目标已停止，新目标未启动。${state.notice}`;
    return started;
  }

  function pause() {
    const { card } = resolveGoalCard(state.messages, goal.goalInfo);
    return card ? onGoalAction({ kind: 'pause', message: card }) : false;
  }

  async function recover(action: 'continue' | 'retry') {
    const info = goal.goalInfo;
    if (waiting || !info || goal.activeRunId || getGoalInterrupts(state.messages, info).length) return false;
    const { card } = resolveGoalCard(state.messages, info);
    if (card?.content.goal_status !== (action === 'continue' ? 'paused' : 'failed')) return false;
    state.notice = '';
    const command_id = requestId();
    const result = await send({
      kind: 'recover',
      goal_action: action,
      sessionCode,
      command_id,
      goal_id: info.goal_id,
      expected_goal_version: info.goal_version,
      previous_run_id: info.run_id,
    });
    return (result.status === 'resumed' && result.command_id === command_id) || failed(result);
  }

  return { onGoalAction, pause, recover, receiveCommand };
}
