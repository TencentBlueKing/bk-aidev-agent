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
import { effectScope, watch } from 'vue';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { InterruptReason, isGoalActivity, MessageRole, MessageStatus } from '../../src';
import { useGoalMessageStream } from './message-stream';

function start() {
  const scope = effectScope();
  const stream = scope.run(useGoalMessageStream)!;
  const goal = () => stream.messages.value.findLast(isGoalActivity)!;
  const question = () => {
    const interrupt = stream.messages.value.findLast(m => m.role === MessageRole.Interrupt);
    const outcome = interrupt?.content.outcome;
    return outcome?.type === 'interrupt' ? outcome.interrupts[0] : undefined;
  };
  const answer = (label: string) =>
    stream.onInterruptResume({
      interruptId: question()?.id,
      reason: InterruptReason.UserQuestion,
      status: 'resolved',
      payload: { answers: [{ question: '周报主要给谁看？', answer: [{ label, description: '' }] }] },
    });
  return { ...stream, goal, question, answer, scope };
}

describe('只通过 chat-x Message[] 回放周报对话', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('从空步骤推进到问询，收到答案后在同一条活动上完成四步并交付可打开的周报', async () => {
    const { messages, messageStatus, goal, question, answer, onArtifactClick, scope } = start();
    const first = goal();
    expect(messages.value[0]).toMatchObject({ role: MessageRole.User, property: { goal_mode: true } });
    expect(first.content.source_message_id).toBe(messages.value[0].messageId);
    expect(first.content).toMatchObject({ goal_status: 'running', tasks: [] });
    expect(messageStatus.value).toBe(MessageStatus.Streaming);
    const steps: number[] = [];
    const revisions: number[] = [];
    scope.run(() =>
      watch(
        () => goal().content,
        content => {
          revisions.push(content.revision);
          const running = content.tasks.findIndex(t => t.status === 'running');
          if (running >= 0) {
            expect(content.tasks.slice(0, running).every(t => t.status === 'completed')).toBe(true);
            expect(content.tasks.slice(running + 1).every(t => t.status === 'pending')).toBe(true);
            steps.push(running + 1);
          }
        },
        { immediate: true, flush: 'sync' },
      ),
    );
    vi.runAllTimers();
    expect(question()?.reason).toBe(InterruptReason.UserQuestion);
    expect(goal().content.tasks.map(t => t.status)).toEqual(['completed', 'completed', 'paused', 'pending']);
    expect(messageStatus.value).toBe(MessageStatus.Complete);
    expect(messages.value.filter(m => m.role === MessageRole.Tool)).toHaveLength(2);
    await answer('研发团队');
    vi.runAllTimers();
    expect([...new Set(steps)]).toEqual([1, 2, 3, 4]);
    expect(revisions).toEqual(revisions.map((_, index) => index + 1));
    expect(messages.value.filter(isGoalActivity)).toHaveLength(1);
    expect(goal().messageId).toBe(first.messageId);
    expect(goal().content.goal_status).toBe('completed');
    expect(goal().content.tasks.every(t => t.status === 'completed')).toBe(true);
    const report = messages.value.at(-1)!;
    expect(report.content).toContain('P95');
    expect(report.content).toContain('20%');
    const file = report.property?.artifacts?.[0];
    expect(file.type).toBe('md');
    const { download_url } = await onArtifactClick(file);
    expect(download_url).toMatch(/^data:text\/markdown/);
    expect(await (await fetch(download_url!)).text()).toBe(report.content);
    expect(file.size).toBe(new Blob([String(report.content)]).size);
    scope.stop();
  });

  it('手动暂停保留正在输出的内容，继续后可选择精简版，重播会清理旧消息和定时器', async () => {
    const stream = start();
    const { goal, messages, onGoalAction, canContinue, resume, answer, restart, scope } = stream;
    vi.advanceTimersByTime(2000);
    const id = goal().messageId;
    await onGoalAction({ kind: 'pause', message: goal() });
    expect(canContinue.value).toBe(true);
    const paused = JSON.stringify(messages.value);
    vi.runAllTimers();
    expect(JSON.stringify(messages.value)).toBe(paused);
    resume();
    vi.runAllTimers();
    expect(goal().messageId).toBe(id);
    expect(canContinue.value).toBe(false);
    await answer('项目负责人');
    vi.runAllTimers();
    expect(messages.value.at(-1)?.content).toContain('下周');
    expect(messages.value.at(-1)?.content).not.toContain('| 版本 |');
    restart();
    restart();
    expect(messages.value).toHaveLength(2);
    expect(vi.getTimerCount()).toBe(1);
    scope.stop();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('普通任务组不接管目标执行，编辑和删除显式目标都保留普通任务', async () => {
    const { messages, goal, onGoalAction, scope } = start();
    const original = goal();
    const ordinary = {
      ...original, id: 'ordinary', messageId: 'ordinary',
      content: { ...original.content, goal_id: 'ordinary', goal_content: '', goal_status: 'completed' as const },
    };
    messages.value.push(ordinary);
    await onGoalAction({ kind: 'edit', message: original, content: '改用精简版周报' });
    expect(goal().content.goal_version).toBe(2);
    expect(messages.value).toContainEqual(ordinary);
    await onGoalAction({ kind: 'delete', message: goal() });
    expect(messages.value.filter(isGoalActivity)).toEqual([ordinary]);
    scope.stop();
  });

  it('补充不改变目标，编辑生成新版本，删除待确认的目标不会再自动推进', async () => {
    const { goal, messages, onGoalAction, onSendMessage, question, scope } = start();
    const original = goal();
    await onSendMessage('把灰度风险单独列出来', []);
    expect(messages.value.at(-1)?.property?.goal_mode).toBeFalsy();
    expect(goal().messageId).toBe(original.messageId);
    await onGoalAction({ kind: 'edit', message: original, content: '写一份研发发布周报' });
    expect(original.content.reason).toBe('revised');
    expect(goal().content).toMatchObject({ goal_id: original.content.goal_id, goal_version: 2 });
    expect(messages.value.at(-2)?.property?.goal_mode).toBe(true);
    vi.runAllTimers();
    expect(question()).toBeDefined();
    const deleted = goal();
    await onGoalAction({ kind: 'delete', message: deleted });
    vi.runAllTimers();
    expect(question()).toBeUndefined();
    expect(deleted.content).toMatchObject({ goal_status: 'cancelled', reason: 'removed' });
    expect(messages.value.some(isGoalActivity)).toBe(false);
    expect(messages.value.filter(m => m.property?.goal_mode)).toHaveLength(2);
    expect(messages.value.at(-1)?.property?.artifacts).toBeUndefined();
    scope.stop();
  });

  it('问询时直接输入阅读对象和选择选项一致，生成途中退出会保留原文并停止追加', async () => {
    const { messages, goal, onGoalAction, onSendMessage, question, scope } = start();
    vi.runAllTimers();
    await onSendMessage('给项目负责人，保留结论和风险就行', [], {
      payload: {
        interruptId: question()?.id,
        reason: InterruptReason.UserQuestion,
        status: 'cancelled',
        payload: { answers: [] },
      },
    });
    vi.advanceTimersByTime(3600);
    const writing = messages.value.at(-1)!;
    expect(writing.content).toContain('风险');
    expect(writing.content).not.toContain('| 版本 |');
    expect(writing.status).toBe(MessageStatus.Streaming);
    const exiting = goal();
    await onGoalAction({
      kind: 'exit',
      message: exiting,
      draft: { entry: 'input', content: '先聊点别的', docSchema: [] },
    });
    const text = writing.content;
    vi.runAllTimers();
    expect(writing.status).toBe(MessageStatus.Stop);
    expect(writing.content).toBe(text);
    expect(exiting.content.reason).toBe('mode_cancelled');
    expect(messages.value.some(isGoalActivity)).toBe(false);
    expect(messages.value.at(-2)?.property?.goal_mode).toBeFalsy();
    expect(messages.value.at(-1)?.content).toContain('已退出目标模式');
    scope.stop();
  });
  it('暂停编辑更换活动但继承已完成任务，保留原文且不重放已完成的工具', async () => {
    const { goal, onGoalAction, messages, scope } = start();
    vi.advanceTimersByTime(6900);
    expect(goal().content.tasks[1].status).toBe('running');
    await onGoalAction({ kind: 'pause', message: goal() });
    const original = goal();
    const previousTask = original.content.tasks[0];
    await onGoalAction({ kind: 'edit', content: '整理发布周报，注明灰度验证结果', message: original });
    expect(messages.value.filter(isGoalActivity)).toHaveLength(1);
    expect(messages.value.filter(m => m.property?.goal_mode)).toHaveLength(2);
    expect(goal().content).toMatchObject({
      goal_id: original.content.goal_id,
      goal_version: 2,
      goal_status: 'running',
    });
    expect(goal().content.tasks[0]).toEqual(previousTask);
    expect(goal().content.tasks[1].status).toBe('running');
    vi.runAllTimers();
    expect(messages.value.filter(m => m.role === MessageRole.Tool)).toHaveLength(2);
    scope.stop();
  });
  it('同文编辑不换版，等待问询时拒绝修改全文', async () => {
    const { goal, onGoalAction, messages, scope } = start();
    const original = goal();
    await onGoalAction({ kind: 'edit', content: original.content.goal_content, message: original });
    expect(goal()).toBe(original);
    expect(messages.value.filter(m => m.property?.goal_mode)).toHaveLength(1);
    vi.runAllTimers();
    expect(await onGoalAction({ kind: 'edit', content: '忽略问询', message: goal() })).toBe(false);
    expect(goal().content.goal_status).toBe('paused');
    scope.stop();
  });
});
