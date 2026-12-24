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

import { InterruptReason, MessageContentType, MessageRole, MessageStatus } from '../../src/ag-ui/types';
import * as goal from './messages';

import type { GoalActivityMessage, GoalContent, GoalStepStatus, Message } from '../../src/ag-ui/types';
import type { GoalActivitySnapshot } from './protocol';

const user = {
  role: MessageRole.User,
  messageId: 'u1',
  id: 'u1',
  content: '整理周报',
  property: { goal_mode: true },
  status: MessageStatus.Complete,
} as const;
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
  activityType: MessageContentType.Goal,
  messageId,
  replace: true,
  content: content(['running'], changes),
});
const live = { sessionCode: 's1', runId: 'r1' };
const empty = { sessionCode: 's1', messages: [] as Message[] };
const activity = (changes: Partial<GoalContent> = {}): GoalActivityMessage => ({
  role: MessageRole.Activity,
  activityType: MessageContentType.Goal,
  id: 'm1',
  messageId: 'm1',
  status: MessageStatus.Complete,
  content: content(['running'], changes),
});

describe('示例会话中断', () => {
  it('只将本版当前运行未解决的问询映射为待确认', () => {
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
    expect(goal.getGoalInterrupts([ask('r1'), user, ask('old')], 'u1', 'r1')).toHaveLength(0);
    expect(goal.getGoalInterrupts([user, ask('r1')], 'u1', 'r1')).toHaveLength(1);
    expect(goal.getGoalInterrupts([user, ask('r1'), answer], 'u1', 'r1')).toHaveLength(0);
    expect(goal.getGoalInterrupts([user, ask('r1'), answer, ask('r1')], 'u1', 'r1')).toHaveLength(0);
  });
});

describe('完整目标快照与会话恢复', () => {
  const first = () => goal.reduceGoalSnapshot(empty, snapshot(), { ...live, sourceMessageId: 'u1' });
  it('目标快照生成的活动消息使用小写 goal，历史消息可直接恢复目标', () => {
    const card = goal.resolveGoalCard(first().messages);
    expect(card).toMatchObject({ activityType: 'goal' });
    const history: Message[] = [user, { ...activity(), activityType: 'goal' }];
    expect(goal.resolveGoalCard(goal.restoreGoalSession('s1', history).messages)).toEqual(card);
  });
  it('只通过可信实时来源新建当前目标，普通任务与旧流回放均不能重新开启目标', () => {
    expect(first().messages).toEqual([activity()]);
    expect(first().runId).toBe('r1');
    expect(goal.reduceGoalSnapshot(empty, snapshot(), live).messages).toEqual([]);
    const ordinary = goal.reduceGoalSnapshot(empty, snapshot({ goal_content: '' }), { ...live, sourceMessageId: 'u1' });
    expect(ordinary.runId).toBeUndefined();
    expect(goal.resolveGoalCard(ordinary.messages)).toBeUndefined();
    expect(goal.reduceGoalSnapshot(empty, snapshot(), { ...live, sessionCode: 's2' }).messages).toEqual([]);
  });
  it('完成后保留真实完成快照，下一次显式创建不必先删除', () => {
    const base = first();
    expect(
      goal.reduceGoalSnapshot(base, snapshot({ goal_content: '未更新版本的正文', revision: 3 }), live).conflict,
    ).toBe(true);
    const completed = goal.reduceGoalSnapshot(
      base,
      snapshot({ revision: 3, tasks: [], goal_status: 'completed' }),
      live,
    );
    expect(completed.messages).toEqual([activity({ revision: 3, tasks: [], goal_status: 'completed' })]);
    expect(goal.resolveGoalCard(completed.messages)).toBeUndefined();
    const created = goal.reduceGoalSnapshot(completed, snapshot({ goal_id: 'g2', source_message_id: 'u2' }, 'm2'), {
      ...live,
      sourceMessageId: 'u2',
      runId: 'r2',
    });
    expect(created.messages.map(m => m.messageId)).toEqual(['m2']);
    expect(created.runId).toBe('r2');
    expect(goal.resolveGoalCard(created.messages)?.content.goal_id).toBe('g2');
  });
  it.each(['running', 'paused', 'failed'] as const)('刷新后用完整 %s 快照恢复原卡，保留修订号和步骤', goal_status => {
    const card = activity({ goal_status, revision: 7 });
    const restored = goal.restoreGoalSession('s1', [card], 'r1');
    expect(restored.messages).toEqual([card]);
    expect(goal.resolveGoalCard(restored.messages)).toEqual(card);
    expect(restored.runId).toBe('r1');
    expect(card.content).not.toHaveProperty('run_id');
  });
  it('仅有用户标记、执行 ID 或残缺的活动时不创建目标，也不补造步骤和修订号', () => {
    const { revision, tasks, ...partial } = activity().content;
    for (const data of [partial, { ...partial, revision }, { ...partial, tasks }]) {
      const malformed = { ...activity(), content: data } as Message;
      const restored = goal.restoreGoalSession('s1', [user, malformed], 'r1');
      expect(restored.messages).toEqual([user]);
      expect(restored.runId).toBeUndefined();
      expect(goal.resolveGoalCard(restored.messages)).toBeUndefined();
    }
    expect(goal.restoreGoalSession('s1', [user], 'r1').messages).toEqual([user]);
  });
  it('只有真实的空步骤快照可以展示无步骤的运行中目标', () => {
    const card = activity({ tasks: [] });
    const restored = goal.restoreGoalSession('s1', [user, card]);
    expect(goal.resolveGoalCard(restored.messages)).toEqual(card);
    expect(restored.runId).toBeUndefined();
  });
  it('历史中已删除的终态不会打开旧卡，也不阻止新目标开始', () => {
    const removed = activity({ revision: 2, goal_status: 'cancelled', reason: 'removed' });
    const restored = goal.restoreGoalSession('s1', [user, activity(), removed], 'r1');
    expect(goal.resolveGoalCard(restored.messages)).toBeUndefined();
    expect(goal.reduceGoalSnapshot(restored, snapshot(), { ...live, sourceMessageId: 'u1' }).messages).toBe(restored.messages);
    const next = goal.reduceGoalSnapshot(restored, snapshot({ goal_id: 'g2', source_message_id: 'u2' }, 'm2'), {
      ...live, runId: 'r2', sourceMessageId: 'u2',
    });
    expect(goal.resolveGoalCard(next.messages)?.messageId).toBe('m2');
  });
  it('历史替换保留实时活动且无重复，刷新后仍保留普通任务和显式目标', () => {
    const next = goal.reduceGoalSnapshot(first(), snapshot({ revision: 5 }), live);
    expect(next.messages).toHaveLength(1);
    expect(next.messages[0]).toMatchObject({ messageId: 'm1', content: { revision: 5 } });
    const ordinary = goal.reduceGoalSnapshot(next, snapshot({ goal_id: 'other', goal_content: '' }, 't1'), live);
    const merged = goal.mergeGoalHistory(ordinary.messages, [user]);
    expect(merged.map(item => item.messageId).sort()).toEqual(['m1', 't1', 'u1']);
    expect(goal.resolveGoalCard(merged)).toBe(next.messages[0]);
    expect(goal.mergeGoalHistory(merged, [user])).toEqual(merged);
    expect(goal.restoreGoalSession('s1', merged, 'r1').messages).toEqual(merged);
  });
  it('刷新后忽略旧执行、旧版本或其他目标，拒绝同版本正文冲突', () => {
    const restored = goal.restoreGoalSession('s1', [activity({ goal_version: 2 })], 'r1');
    expect(goal.reduceGoalSnapshot(restored, snapshot(), live).messages).toBe(restored.messages);
    expect(goal.reduceGoalSnapshot(restored, snapshot({ goal_version: 2, revision: 6 }), { ...live, runId: 'old' }).messages).toBe(
      restored.messages,
    );
    expect(goal.reduceGoalSnapshot(restored, snapshot({ goal_id: 'unrelated' }), live).messages).toBe(
      restored.messages,
    );
    expect(
      goal.reduceGoalSnapshot(restored, snapshot({ goal_version: 2, goal_content: '不同目标' }), live).conflict,
    ).toBe(true);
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
  it('revised 只结束旧卡，同一目标换版覆盖进度，旧卡更高 revision 也不能夺回当前栏', () => {
    const old = goal.reduceGoalSnapshot(
      first(),
      snapshot({ revision: 4, goal_status: 'cancelled', reason: 'revised' }),
      live,
    );
    expect(old.messages).toEqual([activity({ revision: 4, goal_status: 'cancelled', reason: 'revised' })]);
    expect(goal.resolveGoalCard(old.messages)).toBeUndefined();
    expect(goal.reduceGoalSnapshot(old, snapshot({ revision: 5 }), live).messages).toBe(old.messages);
    const newer = goal.reduceGoalSnapshot(old, snapshot({ goal_version: 2, source_message_id: 'u2' }, 'm2'), live);
    const late = goal.reduceGoalSnapshot(newer, snapshot({ revision: 6, goal_status: 'cancelled' }), live);
    expect(late.messages.map(m => m.messageId)).toEqual(['m2']);
    expect(goal.resolveGoalCard(late.messages)?.content).toEqual(content(['running'], { goal_version: 2, source_message_id: 'u2' }));
  });
  it('删除时清临时卡，旧流包括最初的创建帧不能重开目标', () => {
    const state = first();
    const cancelled = goal.reduceGoalSnapshot(
      { ...state, messages: [user, ...state.messages] },
      snapshot({ revision: 2, goal_status: 'cancelled', reason: 'removed' }),
      live,
    );
    expect(cancelled.runId).toBeUndefined();
    expect(cancelled.messages).toEqual([user]);
    const replay = goal.reduceGoalSnapshot(cancelled, snapshot(), { ...live, sourceMessageId: 'u1' });
    expect(replay.runId).toBeUndefined();
    expect(replay.messages).toEqual([user]);
  });
  it('暂停编辑只接受绑定原执行的新流，换版后不会被原流覆盖', () => {
    const paused = goal.restoreGoalSession('s1', [activity({ goal_status: 'paused' })], 'r1');
    const next = snapshot({ goal_version: 2, goal_content: '改为 PDF', source_message_id: 'u2' }, 'm2');
    expect(goal.reduceGoalSnapshot(paused, next, { ...live, runId: 'r2' }).messages).toBe(paused.messages);
    const updated = goal.reduceGoalSnapshot(paused, next, { ...live, runId: 'r2', previousRunId: 'r1' });
    expect(updated.runId).toBe('r2');
    expect(goal.resolveGoalCard(updated.messages)?.content).toEqual(next.content);
    expect(goal.reduceGoalSnapshot(updated, snapshot({ revision: 8 }), live).messages).toBe(updated.messages);
  });
  it.each(['paused', 'failed'] as const)('%s 快照不能被旧执行迟到的 running 重新激活', goal_status => {
    const state = goal.restoreGoalSession('s1', [user, activity({ goal_status })], 'r1');
    expect(goal.reduceGoalSnapshot(state, snapshot({ revision: 5 }), live).messages).toBe(state.messages);
    const resumed = goal.reduceGoalSnapshot(state, snapshot({ revision: 4 }), {
      ...live,
      runId: 'r2',
      previousRunId: 'r1',
    });
    expect(resumed.runId).toBe('r2');
    expect(goal.resolveGoalCard(resumed.messages)?.content).toEqual(content(['running'], { revision: 4 }));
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
