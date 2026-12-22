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

import * as goal from './requests';

import type { GoalRequest } from './protocol';

const start: GoalRequest = {
  kind: 'start',
  sessionCode: 's1',
  goal_mode: 'enable',
  draft: {
    entry: 'input',
    content: '整理周报',
    docSchema: [],
    shortcut: { name: '生成报告', id: 'report' },
    cite: '本周提交',
  },
};
const control = { sessionCode: 's1', goal_id: 'g1', expected_goal_version: 2, command_id: 'c1' };

describe('目标操作到 v3.3 报文', () => {
  it('暂停编辑先保存目标全文，再按原目标、版本和执行启动，不重复提交输入', () => {
    const binding = { goal_id: 'g1', expected_goal_version: 2, previous_run_id: 'r1' };
    const next = { ...start, edit: binding };
    const request = goal.buildGoalRequests(next);
    expect(request.save).toMatchObject({ content: '整理周报', property: { goal_mode: true } });
    expect(request.execute).toEqual({
      session_code: 's1',
      execute_kwargs: { ...binding, stream: true, stream_mode: 'start', persist_input: false, goal_mode: 'enable' },
    });
    expect(goal.buildGoalRequests({ ...next, savedMessageId: 'u2' })).toEqual({ execute: request.execute });
  });
  it('暂停或失败后的普通发送使用默认 keep，不带目标标记或恢复操作', () => {
    const request = goal.buildGoalRequests({ ...start, goal_mode: undefined });
    expect(request.save?.property).not.toHaveProperty('goal_mode');
    expect(request.execute?.execute_kwargs).toEqual({ stream: true, stream_mode: 'start', persist_input: false });
    expect(request.execute?.execute_kwargs).not.toHaveProperty('goal_mode');
  });
  it('首次创建保留展示属性，启动时不重复发送输入', () => {
    const requests = goal.buildGoalRequests(start, { property: { artifacts: [] } });
    expect(requests).toEqual({
      save: {
        session_code: 's1',
        role: 'user',
        status: 'complete',
        content: '整理周报',
        property: {
          goal_mode: true,
          docSchema: [],
          artifacts: [],
          extra: { command: 'report', context: [], cite: '本周提交' },
        },
      },
      execute: {
        session_code: 's1',
        execute_kwargs: { stream: true, stream_mode: 'start', persist_input: false, goal_mode: 'enable' },
      },
    });
  });
  it.each([null, 'medium'] as const)('模型和思考深度 %s 保留在执行请求顶层', reasoningEffort => {
    if (start.kind !== 'start') throw new Error('expected start');
    const requests = goal.buildGoalRequests({ ...start, draft: { ...start.draft, model: 'hy3', reasoningEffort } });
    expect(requests.execute).toEqual({
      session_code: 's1',
      model: 'hy3',
      reasoning_effort: reasoningEffort,
      execute_kwargs: { stream: true, stream_mode: 'start', persist_input: false, goal_mode: 'enable' },
    });
  });
  it('已保存的消息重试只生成启动参数，退出模式不带目标标记', () => {
    expect(goal.buildGoalRequests({ ...start, savedMessageId: 'u1' })).not.toHaveProperty('save');
    const exit = goal.buildGoalRequests({ ...start, goal_mode: 'cancel' });
    expect(exit).not.toHaveProperty('save.property.goal_mode');
    expect(exit).toHaveProperty('execute.execute_kwargs.goal_mode', 'cancel');
  });
  it('新会话从回调获得 session_code，快捷指令表单保留标签与结构化值', () => {
    const form: GoalRequest = {
      ...start,
      sessionCode: null,
      draft: {
        entry: 'form',
        shortcut: {
          id: 'f',
          name: '周报',
          components: [{ key: 'channel', type: 'input', name: '渠道' }],
        },
        formModel: { channel: '门户' },
      },
    };
    expect(() => goal.buildGoalRequests(form)).toThrow();
    expect(goal.buildGoalRequests(form, { sessionCode: 's2' })).toMatchObject({
      save: {
        session_code: 's2',
        content: '周报',
        property: {
          goal_mode: true,
          extra: {
            command: 'f',
            context: [{ channel: '门户', context_type: 'input', __key: 'channel', __label: '渠道', __value: '门户' }],
            cite: { type: 'structured', title: '周报', data: [{ key: '渠道', value: '门户' }] },
          },
        },
      },
    });
  });
  it('快捷指令按 ID 还原，表单保留原始字段，展示数据独立转为字符串', () => {
    const form: GoalRequest = {
      kind: 'start',
      goal_mode: 'enable',
      sessionCode: 's1',
      draft: {
        entry: 'form',
        shortcut: {
          id: 'f',
          name: '周报',
          alias: '摘要',
          components: [
            { key: 'count', type: 'number', name: '份数' },
            { key: 'notify', type: 'switcher', name: '通知' },
            { key: 'types', type: 'select', name: '格式' },
          ],
        },
        formModel: { types: ['Word', 'PDF'], count: 2, notify: false },
      },
    };
    const extra = goal.buildGoalRequests(form).save?.property.extra;
    expect(extra?.command).toBe('f');
    expect(extra?.context).toMatchObject([
      { count: 2, context_type: 'number' },
      { notify: false, context_type: 'switcher' },
      { types: ['Word', 'PDF'], context_type: 'select' },
    ]);
    expect(extra?.cite).toMatchObject({
      title: '摘要',
      data: [
        { key: '份数', value: '2' },
        { key: '通知', value: 'false' },
        { key: '格式', value: 'Word,PDF' },
      ],
    });
  });
  it.each(['enable', 'cancel'] as const)('执行中 %s 只生成 steer', goal_mode => {
    expect(
      goal.buildGoalRequests({
        kind: 'steer',
        sessionCode: 's1',
        goal_id: 'g1',
        message_id: 'in2',
        goal_mode,
        input: '整理周报并导出 PDF',
      }),
    ).toEqual({
      steer: {
        session_code: 's1',
        message_id: 'in2',
        input: '整理周报并导出 PDF',
        goal_id: 'g1',
        execute_kwargs: { stream: true, stream_mode: 'start', persist_input: true, goal_mode },
      },
    });
  });
  it.each(['pause_goal', 'cancel_goal'] as const)('%s 绑定版本、运行和命令 ID', action => {
    expect(goal.buildGoalRequests({ ...control, kind: 'stop', action, run_id: 'r1' })).toEqual({
      stop: { action, session_code: 's1', command_id: 'c1', goal_id: 'g1', expected_goal_version: 2, run_id: 'r1' },
    });
  });
  it.each(['retry', 'continue'] as const)('%s 不能混入 goal_mode、resume 或新输入', goal_action => {
    expect(goal.buildGoalRequests({ ...control, kind: 'recover', goal_action, previous_run_id: 'r1' })).toEqual({
      execute: {
        session_code: 's1',
        execute_kwargs: {
          stream: true,
          stream_mode: 'start',
          persist_input: false,
          goal_action,
          previous_run_id: 'r1',
          command_id: 'c1',
          goal_id: 'g1',
          expected_goal_version: 2,
        },
      },
    });
  });
});
