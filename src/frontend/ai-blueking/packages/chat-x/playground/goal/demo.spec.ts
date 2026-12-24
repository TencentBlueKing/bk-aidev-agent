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

import { type GoalActivityMessage, InterruptReason, MessageContentType, MessageRole, MessageStatus } from '../../src/ag-ui/types';
import { createGoalDemo } from '../goal-fixtures';
import { createGoalConsumer } from './consumer';
import { resolveGoalCard } from './messages';

import type { GoalRequest, GoalStart } from './protocol';

const draft: GoalStart = {
  kind: 'start',
  sessionCode: 's1',
  goal_mode: 'enable',
  draft: { entry: 'input', content: '汇总本周发布情况', docSchema: [] },
};

describe('控制回执与消息独立到达', () => {
  const session = (goal_status: 'running' | 'paused') => {
    const card: GoalActivityMessage = {
      id: 'm2', messageId: 'm2', role: MessageRole.Activity, activityType: MessageContentType.Goal,
      status: MessageStatus.Complete,
      content: {
        goal_id: 'g1', goal_version: 2, source_message_id: 'u2', goal_status, goal_content: '交付 PDF',
        revision: 7, tasks: [{ task_id: 'step', subject: '导出 PDF', description: '导出 PDF', status: goal_status }],
      },
    };
    return { messages: [card], goal: { runId: 'r1', activeRunId: goal_status === 'running' ? 'r1' : null, sessionCode: 's1' } };
  };
  it('停止结果未知时同键同参重试，单独的成功回执不改写最后一份完整快照', async () => {
    const state = session('running');
    const original = state.messages[0];
    const calls: GoalRequest[] = [];
    const consumer = createGoalConsumer(state, async request => {
      calls.push(request);
      if (request.kind !== 'stop') throw new Error('错误的请求类型');
      if (calls.length === 1) return { status: 'unknown', message: '未确认' };
      return { session_code: 's1', command_id: request.command_id, status: 'applied', goal_status: 'paused', goal_version: 2, goal_id: 'g1' };
    });
    const pending = consumer.pause();
    await Promise.resolve();
    expect(resolveGoalCard(state.messages)?.content.goal_status).toBe('running');
    await consumer.recheckStop();
    expect(await pending).toBe(true);
    expect(calls).toHaveLength(2);
    expect(calls[0]).toEqual(calls[1]);
    expect(state.goal.activeRunId).toBeNull();
    expect(state.messages[0]).toBe(original);
    expect(original.content).toMatchObject({ goal_status: 'running', revision: 7 });
    expect(await consumer.recover('continue')).toBe(false);
  });
  it('手动继续在 503 后复用原键，接受 JSON applied，状态等待快照更新', async () => {
    const state = session('paused');
    const calls: GoalRequest[] = [];
    const consumer = createGoalConsumer(state, async request => {
      calls.push(request);
      if (request.kind !== 'recover') throw new Error('错误的请求类型');
      if (calls.length === 1) return { status: 'unknown', message: '未确认' };
      return { command_id: request.command_id, status: 'applied', goal_version: 2, goal_id: 'g1' };
    });
    expect(await consumer.recover('continue')).toBe(false);
    expect(await consumer.recover('continue')).toBe(true);
    expect(calls).toHaveLength(2);
    expect(calls[0]).toEqual(calls[1]);
    expect(resolveGoalCard(state.messages)?.content.goal_status).toBe('paused');
    // JSON 回执已确认恢复，但下一次会话同步还未到达，重复点击也不能创建第二个命令。
    expect(await consumer.recover('continue')).toBe(true);
    expect(calls.at(-1)).toEqual(calls[0]);
    state.goal.runId = 'r2';
    expect(await consumer.recover('continue')).toBe(true);
    expect(calls.at(-1)).not.toEqual(calls[0]);
    expect(calls.at(-1)).toMatchObject({ previous_run_id: 'r2' });
  });
  it('连续点击继续时复用同一命令，只有明确拒绝后才允许生成新的命令', async () => {
    const state = session('paused');
    const commands: string[] = [];
    const consumer = createGoalConsumer(state, async request => {
      if (request.kind !== 'recover') throw new Error('错误的请求类型');
      commands.push(request.command_id);
      return { status: 'rejected', message: '检查点不可用' };
    });
    await Promise.all([consumer.recover('continue'), consumer.recover('continue')]);
    expect(new Set(commands).size).toBe(1);
    await consumer.recover('continue');
    expect(new Set(commands).size).toBe(2);
  });
});

describe('目标模式 Playground 的受控会话', () => {
  it('启动失败后仅重试执行，再通过接管重放原活动', async () => {
    const demo = createGoalDemo('s1');
    demo.state.response = 'failStart';
    const result = await demo.act(draft);
    if (result.status !== 'rejected') throw new Error('expected failed start');
    expect(demo.current()).toBeUndefined();
    expect(demo.state.goal.runId).toBeUndefined();
    expect(result.savedMessageId).toBeTruthy();
    demo.state.response = 'normal';
    await demo.act({ ...draft, savedMessageId: result.savedMessageId });
    expect(demo.state.messages.filter(m => m.role === MessageRole.User)).toHaveLength(1);
    expect(demo.snapshot()?.content.tasks).toHaveLength(0);
    demo.show('running');
    demo.replay();
    expect(demo.snapshot()?.content.tasks[1].status).toBe('running');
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
    const info = demo.current()!.content;
    const runId = demo.state.goal.runId!;
    await demo.send('补充案例', []);
    await demo.send('补充案例', []);
    expect(demo.state.pending).toHaveLength(2);
    expect(demo.state.pending.every(item => !item.property?.goal_mode)).toBe(true);
    demo.deliverAll();
    expect(demo.current()?.content).toEqual(info);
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
    const resumed = demo.current()!.content;
    expect(demo.state.goal.runId).not.toBe(runId);
    expect(resumed).toEqual({ ...info, revision: info.revision + 2 });
    await demo.act({
      kind: 'steer',
      sessionCode: 's1',
      goal_id: info.goal_id,
      goal_mode: 'enable',
      input: '改为 PDF',
      message_id: 'in3',
    });
    expect(demo.current()?.content).toEqual(resumed);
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
    const tasks = demo.snapshot()?.content.tasks ?? [];
    expect(tasks).toHaveLength(30);
    expect(tasks.filter(step => step.status === 'running')).toHaveLength(1);
    expect(tasks[23].status).toBe('running');
    expect(tasks.slice(24).every(step => step.status === 'pending')).toBe(true);
  });
  it('连续修改按入队顺序换版，同键重试不重放或覆盖后续编辑', async () => {
    const demo = createGoalDemo('s1');
    await demo.act(draft);
    const request = {
      kind: 'steer', sessionCode: 's1', goal_id: demo.current()!.content.goal_id,
      goal_mode: 'enable', input: '先改为 PDF', message_id: 'edit-1',
    } as const;
    await demo.act(request);
    await demo.act({ ...request, input: '再改为 HTML', message_id: 'edit-2' });
    expect(demo.current()?.content.goal_version).toBe(1);
    demo.deliverAll();
    expect(demo.current()?.content).toMatchObject({ goal_version: 3, goal_content: '再改为 HTML' });
    expect(await demo.act(request)).toEqual({ session_code: 's1', message_id: 'edit-1', status: 'applied' });
    expect(await demo.act({ ...request, input: '换成其他正文' })).toMatchObject({ status: 'rejected' });
    expect(demo.state.pending).toHaveLength(0);
    expect(demo.state.messages.filter(m => m.role === MessageRole.User).map(m => m.content)).toEqual([
      '汇总本周发布情况', '先改为 PDF', '再改为 HTML',
    ]);
    expect(demo.current()?.content.goal_version).toBe(3);
  });
  it('删除 202 在原请求确认前保留完整快照，生效后清理目标卡，原键重试只返回结果', async () => {
    const demo = createGoalDemo('s1');
    await demo.act(draft);
    const info = demo.current()!.content;
    const runId = demo.state.goal.runId!;
    demo.state.response = 'accepted';
    const request = {
      kind: 'stop',
      sessionCode: 's1',
      command_id: 'c1',
      action: 'cancel_goal',
      expected_goal_version: 1,
      goal_id: info.goal_id,
      run_id: runId,
    } as const;
    const receipt = await demo.act(request);
    expect(receipt).toEqual({ status: 'accepted', session_code: 's1', goal_id: info.goal_id, command_id: 'c1' });
    expect(demo.current()?.content).toEqual(info);
    demo.settleStop();
    expect(demo.current()).toBeUndefined();
    expect(demo.state.goal.runId).toBeUndefined();
    expect(demo.state.messages.map(m => m.role)).toEqual([MessageRole.User]);
    expect(await demo.act(request)).toEqual({
      status: 'applied', command_id: 'c1', session_code: 's1', goal_id: info.goal_id, goal_version: 1, goal_status: 'cancelled',
    });
    expect(await demo.act({ ...request, action: 'pause_goal' })).toMatchObject({ status: 'rejected' });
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
    demo.deliver();
    expect(demo.state.pending[0].messageId).not.toBe(id);
    expect(demo.state.messages.at(-2)?.property?.goal_mode).toBe(true);
    demo.deliver();
    expect(demo.state.pending).toHaveLength(0);
    expect(demo.state.messages.at(-1)?.property?.goal_mode).toBeUndefined();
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
    expect(demo.state.messages).toHaveLength(3);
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
    expect(demo.state.messages).toHaveLength(3);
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
  it('先编辑后暂停沿用控制命令，以生效的新版本为准', async () => {
    const demo = await running();
    const message = demo.current()!;
    await demo.onGoalAction({ kind: 'edit', message, content: '新版本' });
    demo.state.response = 'accepted';
    const result = demo.pause();
    await Promise.resolve();
    const original = demo.state.lastRequest;
    demo.settleStop();
    expect(await result).toBe(true);
    expect(demo.state.lastRequest).toEqual(original);
    expect(demo.current()?.content).toMatchObject({ goal_content: '新版本', goal_version: 2, goal_status: 'paused' });
    expect(demo.state.pending).toHaveLength(0);
  });
  it('暂停后重载，编辑保存新用户气泡，绑定旧执行启动新版并继承步骤', async () => {
    const demo = await running();
    const before = demo.snapshot()!;
    await demo.pause();
    const paused = demo.current()!.content;
    const runId = demo.state.goal.runId!;
    demo.refresh();
    const message = demo.current()!;
    expect(message.content).toEqual(paused);
    expect(message.content.tasks[1].status).toBe('paused');
    expect(await demo.onGoalAction({ kind: 'edit', message, content: '改为 PDF' })).toBe(true);
    expect(demo.state.lastRequest).toMatchObject({
      save: { content: '改为 PDF', property: { goal_mode: true } },
      execute: { execute_kwargs: {
        stream_mode: 'start', persist_input: false, goal_mode: 'enable', goal_id: paused.goal_id,
        expected_goal_version: 1, previous_run_id: runId,
      } },
    });
    expect(demo.state.goal.runId).not.toBe(runId);
    expect(demo.snapshot()?.content).toMatchObject({ goal_id: paused.goal_id, goal_version: 2, goal_status: 'running', tasks: before.content.tasks });
    expect(demo.state.messages.filter(m => m.property?.goal_mode)).toHaveLength(2);
    expect(demo.state.messages.filter(m => m.role === MessageRole.Activity)).toHaveLength(1);
  });
  it('暂停后相同全文不换版，继续原任务，保留来源和卡片标识', async () => {
    const demo = await running();
    const message = demo.current()!;
    await demo.pause();
    expect(await demo.onGoalAction({ kind: 'edit', message: demo.current()!, content: message.content.goal_content })).toBe(true);
    expect(demo.current()?.messageId).toBe(message.messageId);
    expect(demo.current()?.content).toMatchObject({ goal_version: 1, source_message_id: message.content.source_message_id, goal_status: 'running' });
  });
  it.each(['paused', 'failed'] as const)('%s 刷新后普通发送仍激活同一目标，恢复到原步骤', async status => {
    const demo = await running();
    const previous = demo.snapshot()!;
    if (status === 'paused') await demo.pause();
    else demo.show('failed');
    const info = demo.current()!.content;
    const runId = demo.state.goal.runId!;
    demo.refresh();
    expect(demo.snapshot()?.content).toEqual(info);
    expect(demo.current()?.content.goal_status).toBe(status);
    await demo.send('为什么失败了', []);
    expect(demo.state.lastRequest).toMatchObject({ execute: { execute_kwargs: { stream_mode: 'start', persist_input: false } } });
    expect(demo.state.lastRequest).not.toHaveProperty('execute.execute_kwargs.goal_mode');
    expect(demo.state.lastRequest).not.toHaveProperty('save.property.goal_mode');
    expect(demo.current()?.content).toEqual({ ...previous.content, revision: info.revision + 1 });
    expect(demo.state.goal.runId).not.toBe(runId);
    expect(demo.current()?.messageId).toBe(previous.messageId);
    expect(demo.snapshot()?.content.tasks).toEqual(previous.content.tasks);
  });
  it('完成后保留完整快照并允许新建，回放旧流不覆盖新目标', async () => {
    const demo = await running();
    const first = demo.current()!.content.goal_id;
    demo.show('completed');
    demo.refresh();
    expect(demo.current()).toBeUndefined();
    expect(demo.snapshot()?.content.goal_status).toBe('completed');
    expect(await demo.onGoalAction({ kind: 'create', draft: draft.draft })).toBe(true);
    demo.replay();
    expect(demo.current()?.content.goal_id).not.toBe(first);
    expect(demo.current()?.content.goal_version).toBe(1);
  });
  it.each(['approval', 'question'] as const)('%s 刷新后不允许编辑或普通消息绕过中断', async scene => {
    const demo = await running();
    demo.show(scene);
    demo.refresh();
    const message = demo.current()!;
    const count = demo.state.messages.length;
    expect(await demo.onGoalAction({ kind: 'edit', message, content: '改为 PDF' })).toBe(false);
    await demo.send('继续', []);
    expect(demo.state.messages).toHaveLength(count);
    expect(demo.snapshot()?.content.goal_status).toBe('paused');
    expect(demo.waiting()).toBeDefined();
  });
  it('只有 STEER_RUN_ENDED 且同一目标已安全暂停时，才补发绑定后的编辑', async () => {
    const demo = await running();
    const runId = demo.state.goal.runId!;
    demo.state.response = 'conflict';
    expect(await demo.onGoalAction({ kind: 'edit', message: demo.current()!, content: '先不改' })).toBe(false);
    expect(demo.state.messages.filter(m => m.role === MessageRole.User)).toHaveLength(1);
    demo.state.response = 'ended';
    expect(await demo.onGoalAction({ kind: 'edit', message: demo.current()!, content: '修改稿' })).toBe(true);
    expect(demo.state.lastRequest).toMatchObject({ execute: { execute_kwargs: { previous_run_id: runId } } });
    expect(demo.current()?.content).toMatchObject({ goal_version: 2, goal_content: '修改稿' });
  });
  it('暂停并继续长计划时保留原消息、目标版本和第 24 步，只更换执行 ID', async () => {
    const demo = await running();
    demo.show('long');
    const message = demo.snapshot()!;
    const info = message.content;
    const runId = demo.state.goal.runId!;
    expect(await demo.onGoalAction({ kind: 'pause', message })).toBe(true);
    expect(demo.state.lastRequest).toMatchObject({
      stop: {
        action: 'pause_goal',
        goal_id: info.goal_id,
        expected_goal_version: info.goal_version,
        run_id: runId,
        command_id: expect.any(String),
      },
    });
    expect(demo.current()?.content).toMatchObject({ goal_status: 'paused', revision: info.revision + 1 });
    expect(demo.state.goal.activeRunId).toBeNull();
    expect(demo.snapshot()?.content.tasks[23].status).toBe('paused');
    expect(await demo.recover('continue')).toBe(true);
    expect(demo.current()?.messageId).toBe(message.messageId);
    expect(demo.snapshot()?.content.tasks).toEqual(message.content.tasks);
    expect(demo.state.goal.activeRunId).not.toBe(runId);
    expect(demo.current()?.content).toEqual({ ...info, revision: info.revision + 2 });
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
