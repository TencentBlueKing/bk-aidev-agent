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

import { InterruptReason, MessageRole } from '../../src/ag-ui/types';
import { createGoalDemo } from '../goal-fixtures';

import type { GoalStart } from './protocol';

const draft: GoalStart = {
  kind: 'start',
  sessionCode: 's1',
  goal_mode: 'enable',
  draft: { entry: 'input', content: '汇总本周发布情况', docSchema: [] },
};

describe('目标模式 Playground 的受控会话', () => {
  it('启动失败后仅重试执行，再通过接管重放原活动', async () => {
    const demo = createGoalDemo('s1');
    demo.state.response = 'failStart';
    const result = await demo.act(draft);
    if (result.status !== 'rejected') throw new Error('expected failed start');
    expect(demo.state.goal.goalInfo).toBeNull();
    expect(result.savedMessageId).toBeTruthy();
    demo.state.response = 'normal';
    await demo.act({ ...draft, savedMessageId: result.savedMessageId });
    expect(demo.state.messages.filter(m => m.role === MessageRole.User)).toHaveLength(1);
    expect(demo.current()?.content.tasks).toHaveLength(0);
    demo.show('running');
    demo.replay();
    expect(demo.current()?.content.tasks[1].status).toBe('running');
    expect(demo.state.lastRequest).toEqual({
      session_code: 's1',
      execute_kwargs: {
        stream: true,
        persist_input: false,
        stream_mode: 'attach',
      },
    });
  });
  it('两次同文普通补充独立采纳，问询恢复不换目标，全文编辑才换版', async () => {
    const demo = createGoalDemo('s1');
    await demo.act(draft);
    demo.show('running');
    const info = demo.state.goal.goalInfo!;
    await demo.send('补充案例', []);
    await demo.send('补充案例', []);
    expect(demo.state.pending).toHaveLength(2);
    expect(demo.state.pending.every(item => !item.property?.goal_mode)).toBe(true);
    demo.deliver(true);
    demo.deliver();
    expect(demo.state.goal.goalInfo).toEqual(info);
    demo.show('question');
    demo.resume({
      interruptId: 'question',
      reason: InterruptReason.UserQuestion,
      status: 'resolved',
      payload: { answers: [] },
    });
    expect(demo.state.lastRequest).toHaveProperty('execute_kwargs.resume');
    expect(demo.state.lastRequest).not.toHaveProperty('execute_kwargs.goal_mode');
    expect(demo.current()?.content.goal_status).toBe('running');
    await demo.act({
      kind: 'steer',
      sessionCode: 's1',
      goal_id: info.goal_id,
      goal_mode: 'enable',
      input: '改为 PDF',
      message_id: 'in3',
    });
    expect(demo.state.goal.goalInfo).toEqual(info);
    expect(demo.state.pending[0]).toMatchObject({ messageId: 'in3', property: { goal_mode: true } });
    demo.deliver();
    expect(
      demo.state.messages.find(m => m.role === MessageRole.User && 'inputId' in m && m.inputId === 'in3')?.property
        ?.goal_mode,
    ).toBe(true);
    expect(demo.current()?.content).toMatchObject({ goal_id: info.goal_id, goal_content: '改为 PDF', goal_version: 2 });
    expect(demo.state.messages.filter(m => m.role === MessageRole.User)).toHaveLength(4);
  });
  it('长计划只高亮一个当前步骤，后续步骤保持待执行', async () => {
    const demo = createGoalDemo('s1');
    await demo.act(draft);
    demo.show('long');
    const tasks = demo.current()?.content.tasks ?? [];
    expect(tasks).toHaveLength(30);
    expect(tasks.filter(step => step.status === 'running')).toHaveLength(1);
    expect(tasks[23].status).toBe('running');
    expect(tasks.slice(24).every(step => step.status === 'pending')).toBe(true);
  });
  it('删除 202 在查询生效前不清指针，确认后仅移除当前目标', async () => {
    const demo = createGoalDemo('s1');
    await demo.act(draft);
    const info = demo.state.goal.goalInfo!;
    demo.state.response = 'accepted';
    const receipt = await demo.act({
      kind: 'stop',
      sessionCode: 's1',
      command_id: 'c1',
      action: 'cancel_goal',
      expected_goal_version: 1,
      goal_id: info.goal_id,
      run_id: info.run_id,
    });
    expect(receipt).toEqual({ status: 'accepted', command_id: 'c1' });
    expect(demo.state.goal.goalInfo).toEqual(info);
    demo.settleStop();
    expect(demo.state.goal.goalInfo).toBeNull();
    expect(demo.state.messages.some(m => m.messageId === info.message_id)).toBe(true);
    expect(demo.state.goal.commandResults?.[0]).toMatchObject({ status: 'applied', command_id: 'c1' });
  });
});

describe('使用方处理组件操作', () => {
  const running = async () => {
    const demo = createGoalDemo('s1');
    await demo.onGoalAction({ kind: 'create', draft: draft.draft });
    demo.show('running');
    return demo;
  };
  it('新建失败保留已保存的消息，重试不重复保存', async () => {
    const demo = createGoalDemo('s1');
    demo.state.response = 'failStart';
    expect(await demo.onGoalAction({ kind: 'create', draft: draft.draft })).toBe(false);
    expect(demo.state.messages).toHaveLength(1);
    demo.state.response = 'normal';
    expect(await demo.onGoalAction({ kind: 'create', draft: draft.draft })).toBe(true);
    expect(demo.state.lastRequest).not.toHaveProperty('save');
    expect(demo.state.messages.filter(m => m.role === MessageRole.User)).toHaveLength(1);
    expect(demo.current()?.content.goal_content).toBe('汇总本周发布情况');
  });
  it('保存后有其他用户输入，不对错误来源执行重试', async () => {
    const demo = createGoalDemo('s1');
    demo.state.response = 'failStart';
    await demo.onGoalAction({ kind: 'create', draft: draft.draft });
    await demo.send('另一条输入', []);
    demo.state.response = 'normal';
    expect(await demo.onGoalAction({ kind: 'create', draft: draft.draft })).toBe(false);
    expect(demo.current()).toBeUndefined();
  });
  it('执行中编辑使用引导通道，未知结果用原请求键重试，按使用方提供的标记回显', async () => {
    const demo = await running();
    const message = demo.current()!;
    demo.state.response = 'unknown';
    expect(await demo.onGoalAction({ kind: 'edit', message, content: '导出 PDF' })).toBe(false);
    const id = demo.state.pending[0].messageId;
    expect(demo.state.lastRequest).toMatchObject({
      steer: { message_id: id, execute_kwargs: { goal_mode: 'enable' } },
    });
    demo.state.response = 'normal';
    expect(await demo.onGoalAction({ kind: 'edit', message, content: '导出 PDF' })).toBe(true);
    expect(demo.state.pending).toHaveLength(1);
    expect(demo.state.pending[0].property?.goal_mode).toBe(true);
    await demo.send('导出 PDF', []);
    demo.deliver(true);
    expect(demo.state.pending[0].messageId).toBe(id);
    expect(demo.state.messages.at(-1)?.property?.goal_mode).toBeUndefined();
    demo.deliver();
    expect(demo.state.pending).toHaveLength(0);
    expect(demo.state.messages.at(-2)?.property?.goal_mode).toBe(true);
    expect(demo.current()?.content).toMatchObject({ goal_version: 2, goal_content: '导出 PDF' });
    expect(await demo.onGoalAction({ kind: 'delete', message })).toBe(false);
    expect(demo.current()?.content.goal_version).toBe(2);
  });
  it.each(['accepted', 'unknown'] as const)('切换收到 %s 后，只有旧卡停止生效才创建新目标', async response => {
    const demo = await running();
    const message = demo.current()!;
    demo.state.response = response;
    const switching = demo.onGoalAction({
      kind: 'switch',
      message,
      draft: { entry: 'input', content: '新目标', docSchema: [] },
    });
    await Promise.resolve();
    expect(demo.state.lastRequest).toHaveProperty('stop.action', 'cancel_goal');
    expect(demo.current()).toBe(message);
    expect(await demo.onGoalAction({ kind: 'delete', message })).toBe(false);
    expect(demo.state.messages).toHaveLength(2);
    demo.settleStop();
    expect(await switching).toBe(true);
    expect(demo.current()?.content.goal_content).toBe('新目标');
    expect(demo.current()?.content.goal_id).not.toBe(message.content.goal_id);
    expect(demo.state.messages).toHaveLength(4);
  });
  it('409 保留当前目标和输入，旧目标终止后启动失败可直接重试创建', async () => {
    const demo = await running();
    const message = demo.current()!;
    demo.state.response = 'conflict';
    expect(await demo.onGoalAction({ kind: 'delete', message })).toBe(false);
    expect(demo.current()).toBe(message);
    demo.state.response = 'failStart';
    expect(await demo.onGoalAction({ kind: 'switch', draft: draft.draft, message })).toBe(false);
    expect(demo.current()).toBeUndefined();
    demo.state.response = 'normal';
    expect(await demo.onGoalAction({ kind: 'create', draft: draft.draft })).toBe(true);
    expect(demo.state.lastRequest).not.toHaveProperty('save');
    expect(demo.state.messages).toHaveLength(4);
  });
  it('关闭目标后随输入退出，执行中和暂停时使用不同的请求', async () => {
    const demo = await running();
    expect(await demo.onGoalAction({ kind: 'exit', draft: draft.draft, message: demo.current()! })).toBe(true);
    expect(demo.state.lastRequest).toHaveProperty('steer.execute_kwargs.goal_mode', 'cancel');
    expect(demo.state.pending[0].property?.goal_mode).toBeUndefined();
    demo.deliver();
    expect(demo.current()).toBeUndefined();
    expect(demo.state.messages.at(-1)?.role).toBe(MessageRole.Assistant);
    const paused = await running();
    expect(await paused.pause()).toBe(true);
    expect(await paused.onGoalAction({ kind: 'exit', draft: draft.draft, message: paused.current()! })).toBe(true);
    expect(paused.state.lastRequest).toHaveProperty('execute.execute_kwargs.goal_mode', 'cancel');
    expect(paused.current()).toBeUndefined();
    expect(paused.state.messages.at(-1)?.role).toBe(MessageRole.Assistant);
  });
  it('停止等待期间目标版本已变化，不取消新卡或启动下一目标', async () => {
    const demo = await running();
    const message = demo.current()!;
    await demo.onGoalAction({ kind: 'edit', message, content: '新版本' });
    demo.state.response = 'accepted';
    const result = demo.onGoalAction({ kind: 'switch', message, draft: draft.draft });
    await Promise.resolve();
    demo.deliver();
    demo.settleStop();
    expect(await result).toBe(false);
    expect(demo.current()?.content.goal_content).toBe('新版本');
    expect(demo.state.notice).toContain('目标已变化');
  });
  it('暂停并继续长计划时保留原消息、目标版本和第 24 步，只更换执行 ID', async () => {
    const demo = await running();
    demo.show('long');
    const message = demo.current()!;
    const info = { ...demo.state.goal.goalInfo! };
    expect(await demo.onGoalAction({ kind: 'pause', message })).toBe(true);
    expect(demo.state.lastRequest).toMatchObject({
      stop: {
        action: 'pause_goal',
        goal_id: info.goal_id,
        expected_goal_version: info.goal_version,
        run_id: info.run_id,
        command_id: expect.any(String),
      },
    });
    expect(demo.state.goal.goalInfo).toEqual(info);
    expect(demo.state.goal.activeRunId).toBeNull();
    expect(demo.current()?.content.tasks[23].status).toBe('paused');
    expect(await demo.recover('continue')).toBe(true);
    expect(demo.current()?.messageId).toBe(message.messageId);
    expect(demo.current()?.content.tasks).toEqual(message.content.tasks);
    expect(demo.state.goal.activeRunId).not.toBe(info.run_id);
    expect(demo.state.goal.goalInfo).toEqual({ ...info, run_id: demo.state.goal.activeRunId });
  });
  it('暂停被拒绝时保留原执行，不再发出取消或普通停止', async () => {
    const demo = await running();
    const message = demo.current()!;
    const runId = demo.state.goal.activeRunId;
    demo.state.response = 'conflict';
    expect(await demo.onGoalAction({ kind: 'pause', message })).toBe(false);
    expect(demo.state.lastRequest).toHaveProperty('stop.action', 'pause_goal');
    expect(demo.current()).toEqual(message);
    expect(demo.state.goal.activeRunId).toBe(runId);
    expect(demo.state.stop).toBeUndefined();
  });
  it('暂停、继续、重试在使用方处理，问询不能被手动恢复绕过', async () => {
    const demo = await running();
    demo.show('question');
    expect(await demo.recover('continue')).toBe(false);
    demo.show('running');
    const previous = demo.state.goal.activeRunId;
    expect(await demo.pause()).toBe(true);
    expect(demo.current()?.content.goal_status).toBe('paused');
    expect(await demo.recover('continue')).toBe(true);
    expect(demo.state.goal.activeRunId).not.toBe(previous);
    demo.show('failed');
    expect(await demo.recover('continue')).toBe(false);
    expect(await demo.recover('retry')).toBe(true);
    expect(demo.state.lastRequest).toHaveProperty('execute.execute_kwargs.goal_action', 'retry');
    expect(demo.current()?.content.goal_status).toBe('running');
  });
});
