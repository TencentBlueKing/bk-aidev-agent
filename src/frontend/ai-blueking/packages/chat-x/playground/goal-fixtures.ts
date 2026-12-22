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
import { reactive } from 'vue';

import isEqual from 'lodash/isEqual';

import {
  APPROVAL_STATUS,
  InterruptReason,
  InterruptResumeOperation,
  MessageContentType,
  MessageRole,
  MessageStatus,
} from '../src/ag-ui/types';
import { isGoalActivity } from '../src/composables/goal/goal-message';
import { type DemoSession, createGoalConsumer } from './goal/consumer';
import {
  mergeGoalHistory,
  mergeGoalUserEcho,
  reduceGoalSnapshot,
  resolveGoalCard,
  restoreGoalSession,
} from './goal/messages';
import { buildGoalRequests } from './goal/requests';

import type {
  GoalContent,
  GoalStatus,
  GoalTask,
  Interrupt,
  InterruptMessage,
  OnInterruptResume,
  UserMessage,
} from '../src/ag-ui/types';
import type { ChatInputProps } from '../src/components/chat-input/chat-input.vue';
import type { SteerPendingItem } from '../src/components/chat-input/steer-pending-list';
import type { GoalActivitySnapshot, GoalReceipt, GoalSteer, GoalStop, SendRequest } from './goal/protocol';

interface DemoState extends DemoSession {
  lastRequest?: unknown;
  pending: (SteerPendingItem & { content: string; mode?: GoalSteer['goal_mode'] })[];
  response: 'accepted' | 'conflict' | 'ended' | 'failStart' | 'normal' | 'unknown';
  stop?: GoalStop;
}
type Scene = 'approval' | 'completed' | 'failed' | 'long' | 'planning' | 'question' | 'replan' | 'running';

/** 只在 Playground 模拟宿主。把 HTTP 回执和后续活动分开推进，便于验证不同的到达次序。 */
export function createGoalDemo(sessionCode: string) {
  const state = reactive<DemoState>({
    goal: { sessionCode, activeRunId: null, goalInfo: null },
    messages: [],
    pending: [],
    response: 'normal',
  });
  let index = 0;
  // 模拟后端的缓存与页面分开，刷新后必须通过 attach / 恢复执行才能拿回任务列表。
  let firstFrame: GoalActivitySnapshot | undefined;
  let latestFrame: GoalActivitySnapshot | undefined;
  const stops = new Map<string, { request: GoalStop; result: GoalReceipt }>();
  const edits = new Map<string, { applied: boolean; request: GoalSteer }>();
  const id = (prefix: string) => prefix + ++index;
  const current = () => resolveGoalCard(state.messages, state.goal.goalInfo);
  const snapshot = () => {
    const message = current();
    if (message && isGoalActivity(message)) return message;
  };
  function update(event: GoalActivitySnapshot, sourceMessageId?: string, previousRunId?: string) {
    const next = reduceGoalSnapshot({ ...state.goal, messages: state.messages }, event, {
      sessionCode,
      runId: state.goal.activeRunId ?? state.goal.goalInfo?.run_id ?? id('ordinary-run'),
      sourceMessageId,
      previousRunId,
    });
    if (next.conflict) {
      state.notice = '任务快照冲突，请重新同步';
      return;
    }
    if (next.messages === state.messages) return;
    state.messages = next.messages;
    state.goal.goalInfo = next.goalInfo;
    state.goal.retired = next.retired;
    state.goal.revising = next.revising;
    if (event.content.goal_content) latestFrame = next.goalInfo ? event : undefined;
  }
  function refresh() {
    state.messages = restoreGoalSession(sessionCode, state.messages, state.goal.goalInfo).messages;
  }
  function syncHistory() {
    const history = restoreGoalSession(sessionCode, state.messages).messages;
    state.messages = mergeGoalHistory(state.messages, history);
  }
  function frame(content: GoalContent, messageId = id('m')): GoalActivitySnapshot {
    return { type: 'ACTIVITY_SNAPSHOT', activityType: 'GOAL', messageId, replace: true, content };
  }
  function user(content: UserMessage['content'], property?: UserMessage['property'], input_id?: string) {
    const messageId = id('u');
    state.messages = mergeGoalUserEcho(
      state.messages,
      {
        role: MessageRole.User,
        createdAt: Date.now(),
        status: MessageStatus.Complete,
        id: messageId,
        messageId,
        content,
        property,
      },
      { input_id, message: { property } },
    );
    return messageId;
  }
  function assistant(content: string) {
    const messageId = id('a');
    state.messages.push({
      role: MessageRole.Assistant,
      createdAt: Date.now(),
      id: messageId,
      messageId,
      status: MessageStatus.Complete,
      content,
    });
  }
  function start(input: string, source_message_id: string, previous?: GoalContent) {
    const previousRunId = state.goal.goalInfo?.run_id;
    state.goal.activeRunId ??= id('run');
    const first = frame({
      goal_id: previous?.goal_id ?? id('g'),
      goal_version: (previous?.goal_version ?? 0) + 1,
      revision: 1,
      source_message_id,
      goal_content: input,
      goal_status: 'running',
      tasks: previous?.tasks.map(task => (task.status === 'paused' ? { ...task, status: 'running' } : task)) ?? [],
    });
    firstFrame ??= first;
    update(first, source_message_id, previousRunId);
  }

  // 普通消息激活、手动继续和重试沿用原始任务卡，新的 run_id 来自新执行。
  function restartExecution() {
    const previous = latestFrame!;
    const previousRunId = state.goal.goalInfo?.run_id;
    state.goal.activeRunId = id('run');
    const tasks = previous.content.tasks.map(
      (task): GoalTask =>
        task.status === 'paused' || task.status === 'failed' ? { ...task, status: 'running' } : task,
    );
    update(
      frame(
        {
          ...previous.content,
          goal_status: 'running',
          tasks,
          revision: previous.content.revision + 1,
        },
        previous.messageId,
      ),
      undefined,
      previousRunId,
    );
    return state.goal.activeRunId;
  }

  function interrupt(approval: boolean) {
    const item: Interrupt = approval
      ? {
          id: id('approval'),
          reason: InterruptReason.AIDevToolApproval,
          toolCallId: id('t'),
          metadata: {
            ticket: {
              approvers: ['蓝鲸体验用户'],
              title: '确认导出周报到共享目录',
              sn: 'GOAL-001',
              status: APPROVAL_STATUS.PENDING,
              submit_time: '2026-12-22 10:00',
              url: '#',
            },
          },
        }
      : {
          id: id('question'),
          reason: InterruptReason.UserQuestion,
          toolCallId: id('t'),
          metadata: {
            questions: [
              {
                header: '交付格式',
                question: '周报要导出为什么格式？',
                options: [
                  { label: 'Word', description: '可继续编辑' },
                  { label: 'PDF', description: '适合分享' },
                ],
              },
            ],
          },
        };
    state.messages.push({
      id: item.id,
      messageId: item.id,
      role: MessageRole.Interrupt,
      status: MessageStatus.Complete,
      content: { runId: state.goal.goalInfo?.run_id, outcome: { type: 'interrupt', interrupts: [item] } },
    });
  }
  const waiting = () =>
    state.messages.findLast(
      (m): m is InterruptMessage =>
        m.role === MessageRole.Interrupt &&
        m.content.outcome?.type === 'interrupt' &&
        m.content.runId === state.goal.goalInfo?.run_id,
    );

  function show(scene: Scene) {
    const card = latestFrame;
    if (!card || !current()) return;
    const open = waiting();
    if (open) open.content.outcome = { type: 'success' };
    const paused = scene === 'question' || scene === 'approval';
    const status: GoalStatus = paused ? 'paused' : scene === 'failed' || scene === 'completed' ? scene : 'running';
    const previousRunId = state.goal.goalInfo?.run_id;
    if (status === 'running' && !state.goal.activeRunId) state.goal.activeRunId = id('run');
    const subjects = [
      '汇总本周发布记录和变更范围',
      '核对数据，确认周报的交付格式',
      '撰写摘要并补充两个案例',
      '逐项检查并导出文件',
    ];
    if (scene === 'replan') subjects.splice(2, 0, '补充灰度验证结果');
    if (scene === 'long') subjects.splice(1, 0, ...Array.from({ length: 26 }, (_, i) => `核对第 ${i + 1} 批发布记录`));
    const currentIndex = scene === 'long' ? 23 : 1;
    const tasks: GoalTask[] =
      scene === 'planning'
        ? []
        : subjects.map((subject, i) => ({
            subject,
            description: subject,
            task_id: `step-${subject}`,
            status: i < currentIndex || status === 'completed' ? 'completed' : i === currentIndex ? status : 'pending',
          }));
    update(
      frame(
        { ...card.content, goal_status: status, tasks, revision: card.content.revision + 1 },
        String(card.messageId),
      ),
      undefined,
      previousRunId,
    );
    if (paused) interrupt(scene === 'approval');
    state.goal.activeRunId = status === 'running' ? (state.goal.goalInfo?.run_id ?? null) : null;
    if (status === 'completed') {
      assistant('周报已整理完成。发布记录、变更范围和验证结果均已核对。');
    }
  }

  function end(status: 'cancelled' | 'paused', reason?: GoalContent['reason']) {
    const card = latestFrame!;
    const tasks = card.content.tasks.map((task): GoalTask => {
      if (
        task.status === 'completed' ||
        task.status === 'skipped' ||
        task.status === 'failed' ||
        (status === 'paused' && task.status === 'pending')
      )
        return task;
      return { ...task, status };
    });
    if (reason !== 'revised') {
      const open = waiting();
      if (open) open.content.outcome = { type: 'success' };
      state.goal.activeRunId = null;
      state.pending = [];
    }
    update(
      frame(
        { ...card.content, goal_status: status, reason, tasks, revision: card.content.revision + 1 },
        card.messageId,
      ),
    );
    if (reason === 'mode_cancelled') assistant('已退出目标模式，接下来按普通对话处理。');
  }

  function completeStop(stop: GoalStop): GoalReceipt {
    // 先前已受理的输入仍按入队顺序执行，同一 Run 内的换版不会使已入队的停止失效。
    deliverAll();
    state.stop = undefined;
    const info = state.goal.goalInfo;
    if (info?.goal_id !== stop.goal_id || info.run_id !== stop.run_id) {
      return { status: 'rejected', code: '409', message: '目标已变化，请重新确认' };
    }
    const goal_status = stop.action === 'pause_goal' ? 'paused' : 'cancelled';
    end(goal_status, goal_status === 'cancelled' ? 'removed' : undefined);
    const result: GoalReceipt = {
      status: 'applied',
      session_code: sessionCode,
      command_id: stop.command_id,
      goal_id: stop.goal_id,
      goal_version: info.goal_version,
      goal_status,
    };
    stops.set(stop.command_id, { request: stop, result });
    return result;
  }

  function settleStop() {
    if (!state.stop) return;
    completeStop(state.stop);
    return consumer.recheckStop();
  }
  function deliverAll() {
    while (state.pending.length) deliver();
  }
  function deliver() {
    const item = state.pending.shift();
    const previous = latestFrame?.content;
    if (!item || !previous) return;
    state.notice = '';
    const edit = edits.get(item.messageId);
    if (edit) edit.applied = true;
    if (item.mode === 'enable') {
      if (item.content === previous.goal_content) return;
      end('cancelled', 'revised');
      const source = user(item.content, { goal_mode: true }, item.messageId);
      start(item.content, source, previous);
    } else {
      user(item.content, undefined, item.messageId);
      if (item.mode === 'cancel') end('cancelled', 'mode_cancelled');
    }
  }

  const act: SendRequest = async action => {
    const requests = buildGoalRequests(action, { sessionCode });
    state.lastRequest = requests;
    const conflict = { status: 'rejected', code: '409', message: '目标已变更，请重试' } as const;
    if (state.response === 'conflict' || action.sessionCode !== sessionCode) return conflict;
    const info = state.goal.goalInfo;
    if (action.kind === 'start') {
      if (waiting() || state.goal.activeRunId) return conflict;
      const { draft, edit } = action;
      if (
        edit &&
        (info?.goal_status !== 'paused' ||
          info.goal_id !== edit.goal_id ||
          info.goal_version !== edit.expected_goal_version ||
          info.run_id !== edit.previous_run_id)
      )
        return conflict;
      const content = draft.entry === 'input' ? draft.content : draft.shortcut.name;
      const input =
        typeof content === 'string'
          ? content
          : content.map(part => (part.type === MessageContentType.Text ? part.text : part.filename)).join(' ');
      const savedMessageId = action.savedMessageId ?? user(content, requests.save?.property);
      if (state.response === 'failStart') {
        return { status: 'rejected', message: '消息已保存，启动失败', savedMessageId };
      }
      if (action.goal_mode === 'enable') {
        if (edit && input === info?.goal_content) restartExecution();
        else start(input, savedMessageId, edit ? latestFrame?.content : undefined);
      } else if (action.goal_mode === 'cancel' && current()) {
        end('cancelled', 'mode_cancelled');
      } else if (info?.goal_status === 'paused' || info?.goal_status === 'failed') {
        restartExecution();
      } else {
        update(
          frame({
            goal_id: id('ordinary'),
            goal_content: '',
            goal_status: 'completed',
            goal_version: 1,
            revision: 1,
            source_message_id: savedMessageId,
            tasks: [{ task_id: id('t'), subject: '整理资料', description: '普通对话任务', status: 'completed' }],
          }),
        );
      }
      return { status: 'started', sessionCode, savedMessageId };
    }
    if (action.kind === 'stop') {
      const saved = stops.get(action.command_id);
      if (saved) return isEqual(saved.request, action) ? saved.result : conflict;
      if (
        info?.goal_id !== action.goal_id ||
        info.goal_version !== action.expected_goal_version ||
        info.run_id !== action.run_id ||
        !current()
      )
        return conflict;
      state.stop = action;
      if (state.response === 'unknown') return { status: 'unknown', code: '503', message: '停止结果待确认' };
      if (state.response === 'accepted') {
        return {
          status: 'accepted',
          session_code: sessionCode,
          goal_id: action.goal_id,
          command_id: action.command_id,
        };
      }
      return completeStop(action);
    }
    if (action.kind === 'steer') {
      const saved = edits.get(action.message_id);
      const keys = { session_code: sessionCode, message_id: action.message_id };
      if (saved && !isEqual(action, saved.request)) return conflict;
      if (saved?.applied) return { ...keys, status: 'applied' };
      if (info?.goal_id !== action.goal_id || !state.goal.activeRunId || waiting()) return conflict;
      if (state.response === 'ended') {
        end('paused');
        return { status: 'rejected', code: 'STEER_RUN_ENDED', message: '原执行已结束' };
      }
      if (
        action.goal_mode === 'enable' &&
        action.input === info.goal_content &&
        !state.pending.some(item => item.mode === 'enable')
      )
        return { ...keys, status: 'unchanged' };
      if (!saved) {
        edits.set(action.message_id, { request: action, applied: false });
        state.pending.push({
          messageId: action.message_id,
          content: action.input,
          mode: action.goal_mode,
          property: action.goal_mode === 'enable' ? { goal_mode: true } : undefined,
        });
      }
      if (state.response === 'unknown') return { status: 'unknown', code: '503', message: '投递结果待确认' };
      return { status: 'published', ...keys };
    }
    if (
      info?.goal_id !== action.goal_id ||
      info.goal_version !== action.expected_goal_version ||
      info.run_id !== action.previous_run_id ||
      waiting() ||
      state.goal.activeRunId ||
      info.goal_status !== (action.goal_action === 'continue' ? 'paused' : 'failed')
    )
      return conflict;
    return { status: 'resumed', runId: restartExecution(), command_id: action.command_id };
  };

  const resume: OnInterruptResume = payload => {
    const open = waiting();
    if (!open || open.content.outcome?.type !== 'interrupt') return;
    const item = open.content.outcome.interrupts[0];
    if ('interruptId' in payload) open.content.result = payload;
    else if (item.reason === InterruptReason.AIDevToolApproval && item.metadata?.ticket) {
      const status =
        payload.operation === InterruptResumeOperation.ApprovalCancel
          ? APPROVAL_STATUS.CANCELLED
          : APPROVAL_STATUS.APPROVED;
      open.content.result = {
        reason: InterruptReason.AIDevToolApproval,
        interruptId: item.id,
        status: 'resolved',
        payload: { metadata: { ticket: { ...item.metadata.ticket, status } } },
      };
    }
    state.lastRequest = {
      session_code: sessionCode,
      execute_kwargs: {
        stream: true,
        persist_input: false,
        stream_mode: 'start',
        resume: open.content.result,
      },
    };
    open.content.outcome = { type: 'success' };
    restartExecution();
  };
  const send: NonNullable<ChatInputProps['onSendMessage']> = async (content, docSchema, options) => {
    if (options?.payload) return resume(options.payload, options.interrupt);
    if (state.stop || waiting()) return;
    state.notice = '';
    if (state.goal.activeRunId && current()) {
      if (typeof content !== 'string') {
        state.notice = '执行中请使用文本补充';
        return;
      }
      const messageId = id('in');
      state.lastRequest = {
        session_code: sessionCode,
        message_id: messageId,
        input: content,
        execute_kwargs: { stream: true, persist_input: true, stream_mode: 'start' },
      };
      state.pending.push({ messageId, content });
    } else {
      await act({ kind: 'start', draft: { entry: 'input', content, docSchema }, sessionCode });
    }
  };
  function replay(cached = true) {
    if (!state.goal.activeRunId) return;
    state.lastRequest = {
      session_code: sessionCode,
      execute_kwargs: { stream: true, persist_input: false, stream_mode: 'attach' },
    };
    const event = cached ? firstFrame : latestFrame;
    if (event) update(event);
  }
  const consumer = createGoalConsumer(state, act);
  // 两个入口都只暂停当前执行，迟到的停止事件不能覆盖已暂停或已完成的目标。
  async function stop() {
    if (state.stop) return;
    if (state.goal.goalInfo) {
      if (state.goal.activeRunId) await consumer.pause();
      return;
    }
    state.lastRequest = { session_code: sessionCode };
  }
  return {
    state,
    current,
    snapshot,
    refresh,
    syncHistory,
    act,
    send,
    resume,
    deliver,
    deliverAll,
    settleStop,
    replay,
    show,
    stop,
    waiting,
    onGoalAction: consumer.onGoalAction,
    pause: consumer.pause,
    recover: consumer.recover,
  };
}
