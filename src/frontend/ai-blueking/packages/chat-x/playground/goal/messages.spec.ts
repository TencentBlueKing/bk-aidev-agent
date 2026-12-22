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
import { describe, expect, it } from 'vitest';

import { InterruptReason, MessageRole, MessageStatus } from '../../src/ag-ui/types';
import * as goal from './messages';

import type { GoalContent, GoalStepStatus, Message } from '../../src/ag-ui/types';
import type { GoalActivitySnapshot, GoalInfo } from './protocol';

const info: GoalInfo = { goal_id: 'g1', goal_version: 1, message_id: 'm1', run_id: 'r1' };
const content = (statuses: GoalStepStatus[], changes: Partial<GoalContent> = {}): GoalContent => ({
  goal_id: 'g1',
  goal_version: 1,
  source_message_id: 'u1',
  goal_content: '整理周报',
  goal_status: 'running',
  revision: 1,
  tasks: statuses.map((status, i) => ({
    task_id: ['9~a', '10~b', '2~c', '1~d'][i],
    subject: `步骤${i}`,
    description: '详情',
    status,
  })),
  ...changes,
});
const snapshot = (changes: Partial<GoalContent> = {}, messageId = 'm1'): GoalActivitySnapshot => ({
  type: 'ACTIVITY_SNAPSHOT',
  activityType: 'GOAL',
  messageId,
  replace: true,
  content: content(['running'], changes),
});
const live = { sessionCode: 's1', runId: 'r1' };
const empty = { sessionCode: 's1', goalInfo: null, messages: [] as Message[] };

describe('示例会话中断', () => {
  it('只将本版当前运行未解决的问询映射为待确认', () => {
    const card = { role: MessageRole.Activity, id: 'm1', status: MessageStatus.Complete, ...snapshot() } as Message;
    const ask = (runId: string): Message => ({
      id: 'i',
      messageId: 'i',
      role: MessageRole.Interrupt,
      status: MessageStatus.Complete,
      content: {
        runId,
        outcome: {
          type: 'interrupt',
          interrupts: [{ id: 'q', reason: InterruptReason.UserQuestion, toolCallId: 't' }],
        },
      },
    });
    const answer: Message = {
      id: 'a',
      messageId: 'a',
      role: MessageRole.Interrupt,
      status: MessageStatus.Complete,
      content: {
        runId: 'r1',
        outcome: { type: 'success' },
        result: {
          reason: InterruptReason.UserQuestion,
          interruptId: 'q',
          status: 'resolved',
          payload: { answers: [] },
        },
      },
    };
    expect(goal.getGoalInterrupts([ask('r1'), card, ask('old')], info)).toHaveLength(0);
    expect(goal.getGoalInterrupts([card, ask('r1')], info)).toHaveLength(1);
    expect(goal.getGoalInterrupts([card, ask('r1'), answer], info)).toHaveLength(0);
    expect(goal.getGoalInterrupts([card, ask('r1'), answer, ask('r1')], info)).toHaveLength(0);
  });
});

describe('GOAL 快照与当前指针', () => {
  const first = () => goal.reduceGoalSnapshot(empty, snapshot(), { ...live, sourceMessageId: 'u1' });
  it('只通过可信实时来源新建当前目标，普通任务与历史回放均不能复活指针', () => {
    expect(first().goalInfo).toEqual(info);
    expect(goal.reduceGoalSnapshot(empty, snapshot(), live).goalInfo).toBeNull();
    expect(
      goal.reduceGoalSnapshot(empty, snapshot({ goal_content: '' }), { ...live, sourceMessageId: 'u1' }).goalInfo,
    ).toBeNull();
    expect(goal.reduceGoalSnapshot(empty, snapshot(), { ...live, sessionCode: 's2' }).messages).toEqual([]);
  });
  it('交付完成后保留原卡，可按新的实际来源开启下一目标，不接受旧版本正文漂移', () => {
    const base = first();
    const conflict = goal.reduceGoalSnapshot(base, snapshot({ goal_content: '未更新版本的正文', revision: 3 }), live);
    expect(conflict.conflict).toBe(true);
    const completed = goal.reduceGoalSnapshot(
      base,
      snapshot({ revision: 3, tasks: [], goal_status: 'completed' }),
      live,
    );
    expect(completed.goalInfo).toEqual(info);
    const removed = goal.reduceGoalSnapshot(
      completed,
      snapshot({ revision: 4, tasks: [], goal_status: 'cancelled', reason: 'removed' }),
      live,
    );
    expect(removed.goalInfo).toBeNull();
    const created = goal.reduceGoalSnapshot(removed, snapshot({ goal_id: 'g2', source_message_id: 'u2' }, 'm2'), {
      ...live,
      sourceMessageId: 'u2',
      runId: 'r2',
    });
    expect(created.messages.map(m => m.messageId)).toEqual(['m1', 'm2']);
    expect(created.goalInfo?.message_id).toBe('m2');
  });
  it('历史补齐记录主键与创建时间时保持组件 uid，旧内容不能覆盖进度', () => {
    const base = first();
    base.messages[0].uid = 'stable';
    const advanced = goal.reduceGoalSnapshot(base, snapshot({ revision: 5 }), live);
    const restored = goal.reduceGoalSnapshot(advanced, {
      session_code: 's1',
      role: 'activity',
      message_id: 'm1',
      activity_type: 'GOAL',
      status: 'complete',
      content: snapshot().content,
      id: 81,
      created_at: '2026-12-21',
    });
    expect(restored.messages[0]).toMatchObject({
      id: 81,
      uid: 'stable',
      createdAt: '2026-12-21',
      content: { revision: 5 },
    });
  });
  it('历史缺卡、空指针、版本冲突都不能错误展示旧卡', () => {
    const state = first();
    expect(goal.resolveGoalCard(state.messages, null).card).toBeUndefined();
    expect(goal.resolveGoalCard(state.messages, info).card?.content.goal_content).toBe('整理周报');
    expect(goal.resolveGoalCard(state.messages, { ...info, message_id: 'm2' }).reason).toBe('missing-card');
    expect(goal.resolveGoalCard(state.messages, { ...info, goal_id: 'g2' }).reason).toBe('conflict');
  });
  it('同卡 revision 增加才可原位整表替换，允许清空任务，保留 uid', () => {
    const state = first();
    state.messages[0].uid = 'stable';
    const next = goal.reduceGoalSnapshot(state, snapshot({ revision: 3, tasks: [] }), live);
    expect(state.messages[0].content).toMatchObject({ revision: 1 });
    expect(next.messages).toMatchObject([{ uid: 'stable', content: { revision: 3, tasks: [] } }]);
    expect(goal.reduceGoalSnapshot(next, snapshot(), live).messages).toBe(next.messages);
    expect(goal.reduceGoalSnapshot(next, snapshot({ revision: 3, tasks: [] }), live).messages).toBe(next.messages);
    expect(goal.reduceGoalSnapshot(next, snapshot({ revision: 3 }), live).conflict).toBe(true);
    expect(goal.reduceGoalSnapshot(next, snapshot({}, 'other'), live).conflict).toBe(true);
  });
  it('编辑封存 m1 后等待 m2，m1 迟到的更高修订不能夺回当前栏', () => {
    const old = goal.reduceGoalSnapshot(
      first(),
      snapshot({ revision: 4, goal_status: 'cancelled', reason: 'revised' }),
      live,
    );
    expect(goal.resolveGoalCard(old.messages, old.goalInfo).reason).toBe('transition');
    const newer = goal.reduceGoalSnapshot(old, snapshot({ goal_version: 2, source_message_id: 'u2' }, 'm2'), live);
    const late = goal.reduceGoalSnapshot(newer, snapshot({ revision: 5, goal_status: 'cancelled' }), live);
    expect(late.messages.map(m => m.messageId)).toEqual(['m1', 'm2']);
    expect(late.goalInfo).toEqual({ ...info, goal_version: 2, message_id: 'm2' });
    expect(goal.resolveGoalCard(late.messages, info).reason).toBe('conflict');
  });
  it('停止回执和历史沿用相同校验，取消后旧流回放保持无目标', () => {
    const record = {
      session_code: 's1',
      role: 'activity',
      message_id: 'm1',
      activity_type: 'GOAL',
      status: 'complete',
      content: content(['cancelled'], { revision: 2, goal_status: 'cancelled' }),
    } as const;
    const cancelled = goal.reduceGoalSnapshot(first(), record);
    expect(cancelled.goalInfo).toBeNull();
    expect(goal.reduceGoalSnapshot(cancelled, snapshot(), { ...live, sourceMessageId: 'u1' }).goalInfo).toBeNull();
    expect(goal.reduceGoalSnapshot(empty, { ...record, session_code: 'other' }).messages).toHaveLength(0);
  });
  it('不接收增量、非法序号、重复任务 ID 和同卡跨版本数据', () => {
    const state = first();
    const tasks = content(['running']).tasks;
    for (const event of [
      { ...snapshot(), replace: false },
      snapshot({ revision: 0 }),
      snapshot({ goal_version: 2 }),
      snapshot({ tasks: [...tasks, ...tasks] }),
      snapshot({ tasks: [{ ...tasks[0], subject: '' }] }),
    ]) {
      const result = goal.reduceGoalSnapshot(state, event as GoalActivitySnapshot, live);
      expect(result.conflict).toBe(true);
      expect(result.messages).toBe(state.messages);
    }
  });
});

describe('用户消息回显', () => {
  it('请求键只用于消掉待处理项，按实际用户 ID 合并同一条消息的重放和文本更新', () => {
    const user = (id: string, text: string) =>
      ({
        messageId: id,
        id,
        role: MessageRole.User,
        status: MessageStatus.Complete,
        content: text,
        property: { docSchema: [] },
      }) as const;
    let list: Message[] = [];
    for (const key of ['in4', 'in3', 'in2', 'in1']) {
      const echo = { input_id: key, message: { property: { goal_mode: key === 'in3' } } };
      const id = key.replace('in', 'u');
      list = goal.mergeGoalUserEcho(list, { ...user(id, '补'), property: { docSchema: [] } }, echo);
      list = goal.mergeGoalUserEcho(list, { ...user(id, '补充'), property: undefined });
    }
    expect(list.map(item => item.messageId)).toEqual(['u4', 'u3', 'u2', 'u1']);
    expect(list[1]).toMatchObject({ inputId: 'in3', content: '补充', property: { goal_mode: true, docSchema: [] } });
    expect(list.filter(item => item.property?.goal_mode)).toHaveLength(1);
  });
});
