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

import {
  APPROVAL_STATUS,
  InterruptReason,
  InterruptResumeOperation,
  MessageContentType,
  MessageRole,
  MessageStatus,
} from '../src/ag-ui/types';
import { type DemoSession, createGoalConsumer } from './goal/consumer';
import { mergeGoalUserEcho, reduceGoalSnapshot, resolveGoalCard } from './goal/messages';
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
import type { GoalActivityRecord, GoalActivitySnapshot, GoalControl, GoalSteer, SendRequest } from './goal/protocol';

interface DemoState extends DemoSession {
  lastRequest?: unknown;
  pending: (SteerPendingItem & { content: string; mode?: GoalSteer['goal_mode'] })[];
  response: 'accepted' | 'conflict' | 'failStart' | 'normal' | 'unknown';
  stop?: Stop;
}
type Scene = 'approval' | 'completed' | 'failed' | 'long' | 'planning' | 'question' | 'replan' | 'running';
type Stop = Extract<GoalControl, { kind: 'stop' }>;

/** 只在 Playground 模拟宿主。把 HTTP 回执和后续活动分开推进，便于验证不同的到达次序。 */
export function createGoalDemo(sessionCode: string) {
  const state = reactive<DemoState>({
    goal: { sessionCode, activeRunId: null, goalInfo: null },
    messages: [],
    pending: [],
    response: 'normal',
  });
  let index = 0;
  let firstFrame: GoalActivitySnapshot | undefined;
  const id = (prefix: string) => prefix + ++index;
  const current = () => resolveGoalCard(state.messages, state.goal.goalInfo).card;
  function update(frame: GoalActivityRecord | GoalActivitySnapshot, sourceMessageId?: string) {
    const next = reduceGoalSnapshot({ sessionCode, goalInfo: state.goal.goalInfo, messages: state.messages }, frame, {
      sessionCode,
      runId: state.goal.activeRunId ?? state.goal.goalInfo?.run_id ?? '',
      sourceMessageId,
    });
    state.messages = next.messages;
    state.goal.goalInfo = next.goalInfo ?? null;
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
      id: messageId,
      messageId,
      status: MessageStatus.Complete,
      content,
    });
  }
  function start(input: string, source_message_id: string, previous?: GoalContent) {
    state.goal.activeRunId ??= id('run');
    const first = frame({
      goal_id: previous?.goal_id ?? id('g'),
      goal_version: (previous?.goal_version ?? 0) + 1,
      revision: 1,
      source_message_id,
      goal_content: input,
      goal_status: 'running',
      tasks: previous?.tasks.filter(item => item.status === 'completed') ?? [],
    });
    firstFrame ??= first;
    update(first, source_message_id);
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
    const card = current();
    if (!card) return;
    const open = waiting();
    if (open) open.content.outcome = { type: 'success' };
    const paused = scene === 'question' || scene === 'approval';
    const status: GoalStatus = paused ? 'paused' : scene === 'failed' || scene === 'completed' ? scene : 'running';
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
    );
    if (paused) interrupt(scene === 'approval');
    state.goal.activeRunId = status === 'running' ? (state.goal.goalInfo?.run_id ?? null) : null;
    if (status === 'completed') {
      assistant('周报已整理完成。发布记录、变更范围和验证结果均已核对。');
    }
  }

  function end(status: 'cancelled' | 'paused', reason?: GoalContent['reason']): GoalActivityRecord {
    const card = current()!;
    const tasks = card.content.tasks.map((item): GoalTask => {
      if (
        item.status === 'completed' ||
        item.status === 'skipped' ||
        (status === 'paused' && item.status === 'pending')
      )
        return item;
      return { ...item, status };
    });
    const record: GoalActivityRecord = {
      session_code: sessionCode,
      message_id: String(card.messageId),
      role: 'activity',
      activity_type: 'GOAL',
      status: 'complete',
      content: { ...card.content, goal_status: status, reason, tasks, revision: card.content.revision + 1 },
    };
    if (reason !== 'revised') {
      const open = waiting();
      if (open) open.content.outcome = { type: 'success' };
      state.goal.activeRunId = null;
      state.pending = [];
    }
    update(record);
    if (reason === 'mode_cancelled') assistant('已退出目标模式，接下来按普通对话处理。');
    return record;
  }

  function settleStop() {
    const stop = state.stop;
    if (!stop) return;
    state.stop = undefined;
    const card = current();
    if (
      card?.content.goal_id !== stop.goal_id ||
      card.content.goal_version !== stop.expected_goal_version ||
      state.goal.goalInfo?.run_id !== stop.run_id
    ) {
      state.goal.commandResults = [
        {
          command_id: stop.command_id,
          status: 'rejected',
          goal_id: stop.goal_id,
          code: '409',
          message: '目标已变化，请重新确认',
        },
      ];
      consumer.receiveCommand(state.goal.commandResults[0]);
      return;
    }
    const activity = stop.action === 'pause_goal' ? end('paused') : end('cancelled', 'removed');
    state.goal.commandResults = [
      {
        command_id: stop.command_id,
        status: 'applied',
        goal_id: stop.goal_id,
        goal_version: stop.expected_goal_version,
        message_id: activity.message_id,
      },
    ];
    consumer.receiveCommand(state.goal.commandResults[0]);
    return activity;
  }
  function deliver(last = false) {
    const item = last ? state.pending.pop() : state.pending.shift();
    const previous = current()?.content;
    if (!item || !previous) return;
    state.notice = '';
    if (item.mode === 'enable') {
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
    if (state.response === 'conflict') return { status: 'rejected', code: '409', message: '目标已变更，请重试' };
    if (action.kind === 'start') {
      const { draft } = action;
      const content = draft.entry === 'input' ? draft.content : draft.shortcut.name;
      const input =
        typeof content === 'string'
          ? content
          : content.map(part => (part.type === MessageContentType.Text ? part.text : part.filename)).join(' ');
      const savedMessageId = action.savedMessageId ?? user(content, requests.save?.property);
      if (state.response === 'failStart')
        return { status: 'rejected', message: '消息已保存，启动失败', savedMessageId };
      if (action.goal_mode === 'enable') start(input, savedMessageId);
      else if (current()) end('cancelled', 'mode_cancelled');
      return { status: 'started', sessionCode, savedMessageId };
    }
    const card = current();
    if (action.goal_id !== card?.content.goal_id) return { status: 'rejected', code: '409', message: '目标已变化' };
    if (action.kind === 'steer') {
      const unchanged =
        action.goal_mode === 'enable' &&
        action.input === card.content.goal_content &&
        !state.pending.some(item => item.mode === 'enable');
      if (!unchanged && !state.pending.some(item => item.messageId === action.message_id)) {
        state.pending.push({
          messageId: action.message_id,
          content: action.input,
          mode: action.goal_mode,
          // 切换会话会重建容器，待采纳项也要保留展示标记。
          property: action.goal_mode === 'enable' ? { goal_mode: true } : undefined,
        });
      }
      if (state.response === 'unknown') return { status: 'unknown', code: '503', message: '投递结果待确认' };
      return {
        status: unchanged ? 'unchanged' : 'published',
        session_code: sessionCode,
        message_id: action.message_id,
      };
    }
    if (action.kind === 'stop') {
      state.stop = action;
      if (state.response === 'unknown') return { status: 'unknown', code: '503', message: '停止结果待确认' };
      if (state.response === 'accepted') return { status: 'accepted', command_id: action.command_id };
      return { status: 'applied', command_id: action.command_id, activity: settleStop()! };
    }
    const runId = id('run');
    state.goal.goalInfo!.run_id = runId;
    state.goal.activeRunId = runId;
    // 继续或重试只恢复被中断的步骤，沿用暂停前的计划和活动消息。
    const previous = action.goal_action === 'continue' ? 'paused' : 'failed';
    const tasks = card.content.tasks.map(
      (item): GoalTask => (item.status === previous ? { ...item, status: 'running' } : item),
    );
    update(
      frame(
        { ...card.content, goal_status: 'running', tasks, revision: card.content.revision + 1 },
        String(card.messageId),
      ),
    );
    return { status: 'resumed', runId, command_id: action.command_id };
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
    show('running');
  };
  const send: NonNullable<ChatInputProps['onSendMessage']> = async (content, docSchema, options) => {
    if (options?.payload) return resume(options.payload, options.interrupt);
    if (state.stop) return;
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
      const source = user(content, { docSchema });
      update(
        frame({
          goal_id: id('ordinary'),
          goal_content: '',
          goal_status: 'completed',
          goal_version: 1,
          revision: 1,
          source_message_id: source,
          tasks: [{ task_id: id('t'), subject: '整理资料', description: '普通对话任务', status: 'completed' }],
        }),
      );
    }
  };
  function replay() {
    state.lastRequest = {
      session_code: sessionCode,
      execute_kwargs: { stream: true, persist_input: false, stream_mode: 'attach' },
    };
    if (firstFrame) update(firstFrame);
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
    act,
    send,
    resume,
    deliver,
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
