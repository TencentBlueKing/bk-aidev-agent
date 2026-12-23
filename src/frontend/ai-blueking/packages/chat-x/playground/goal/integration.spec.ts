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
import { nextTick } from 'vue';

import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import ChatContainer from '../../src/components/chat-container/chat-container.vue';
import { tagSchemaToMessageString } from '../../src/components/chat-input/ai-slash-input/constants';
import ChatInput from '../../src/components/chat-input/chat-input.vue';
import { InputMenu } from '../../src/components/chat-input/input-menu';
import GoalDemo from '../goal-demo.vue';

enableAutoUnmount(afterEach);

/** 同时挂载示例和真实组件，验证从用户交互到使用方回填消息的完整链路。 */
function setup() {
  const wrapper = mount(GoalDemo, { attachTo: document.body });
  const chat = wrapper.getComponent(ChatContainer);
  const input = wrapper.getComponent(ChatInput);
  const control = (text: string) => {
    const button = wrapper.findAll('.goal-controls button').find(item => item.text() === text);
    if (!button) throw new Error(`没有找到示例按钮 ${text}`);
    return button.trigger('click');
  };
  const readDraft = () => {
    const value = input.props('modelValue');
    return typeof value === 'string' ? value : tagSchemaToMessageString(value);
  };
  const typeDraft = async (content: string, plain = false) => {
    input.vm.$emit('update:modelValue', plain ? content : [[{ type: 'text', text: content }]], []);
    await nextTick();
    expect(readDraft()).toBe(content);
  };
  return { wrapper, chat, input, control, typeDraft, readDraft };
}

describe('目标模式示例接入', () => {
  it.each([false, true])('输入区停止会暂停当前步骤，继续后仍为原目标，末尾存在补充消息为 %s', async supplement => {
    const { wrapper, chat, input, control, typeDraft } = setup();
    if (supplement) {
      await typeDraft('保留原有表格');
      expect(await input.vm.triggerSendMessage()).toBe(true);
      await control('采纳最早一条 (1)');
      await flushPromises();
    }
    const original = wrapper.get('.ai-goal-text').text();
    const originalId = chat.props('messages')[1].messageId;
    const icon = input.get('[aria-label="暂停目标"] svg path');
    await icon.trigger('pointerdown');
    await icon.trigger('mousedown');
    await icon.trigger('pointerup');
    await icon.trigger('mouseup');
    await icon.trigger('click');
    await flushPromises();
    expect(wrapper.get('.goal-controls pre').text()).toContain('"action": "pause_goal"');
    expect(wrapper.get('.ai-goal-text').text()).toBe(original);
    expect(chat.emitted('stopStreaming')).toBeUndefined();
    expect(wrapper.text()).not.toContain('目标记录 · 已取消');
    expect(wrapper.get('.ai-goal-bar').text()).toContain('已暂停');
    expect(wrapper.get('.ai-goal-progress').text()).toContain('第 2 / 4 步');
    expect(wrapper.find('.ai-loading-message').exists()).toBe(false);
    expect(wrapper.findAll('.ai-scroll-btn').some(button => button.text() === '停止生成' && button.isVisible())).toBe(
      false,
    );
    expect(chat.props('messages')[1].content).toMatchObject({
      goal_status: 'paused',
      tasks: [{ status: 'completed' }, { status: 'paused' }, { status: 'pending' }, { status: 'pending' }],
    });
    await control('继续');
    await flushPromises();
    expect(wrapper.get('.ai-goal-text').text()).toBe(original);
    expect(chat.props('messages')[1]).toMatchObject({ messageId: originalId, content: { goal_status: 'running' } });
    expect(wrapper.get('.goal-controls pre').text()).toContain('"goal_action": "continue"');
  });

  it('补充消息被采纳后暂停再删除，保留补充且不重新出现停止或加载提示', async () => {
    const { wrapper, input, control, typeDraft } = setup();
    await typeDraft('保留原有表格');
    expect(await input.vm.triggerSendMessage()).toBe(true);
    await control('采纳最早一条 (1)');
    await wrapper.get('.ai-scroll-btn').trigger('click');
    await flushPromises();
    expect(wrapper.get('.ai-goal-bar').text()).toContain('已暂停');
    await wrapper.get('.ai-goal-delete').trigger('click');
    await wrapper.get('.ai-goal-confirm .ai-goal-primary').trigger('click');
    await flushPromises();
    expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
    expect(wrapper.get('.ai-message-container').text()).toContain('保留原有表格');
    expect(wrapper.find('.ai-loading-message').exists()).toBe(false);
    expect(input.get('.send-message-icon').attributes('aria-label')).toBe('发送');
  });

  it('运行中的目标尚无步骤时保留目标栏，不推测规划状态或步数', async () => {
    const { wrapper, chat, control } = setup();
    await control('暂无步骤');
    expect(chat.props('messages')[1].content).toMatchObject({ goal_status: 'running', tasks: [] });
    expect(wrapper.get('.ai-goal-bar').text()).toContain('进行中的目标');
    expect(wrapper.text()).not.toContain('正在规划下一步');
    expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
    expect(wrapper.find('.ai-goal-progress').exists()).toBe(false);
  });

  it('点击「停止生成」暂停同一个目标，继续后仍在原步骤', async () => {
    const { wrapper, chat, control } = setup();
    const stop = wrapper.findAll('.ai-scroll-btn').find(item => item.text() === '停止生成');
    expect(stop?.isVisible()).toBe(true);
    const original = wrapper.get('.ai-goal-text').text();
    await stop?.trigger('click');
    await flushPromises();
    expect(chat.emitted('stopStreaming')).toBeUndefined();
    expect(wrapper.get('.goal-controls pre').text()).toContain('"action": "pause_goal"');
    expect(wrapper.get('.ai-goal-bar').text()).toContain('已暂停');
    expect(wrapper.get('.ai-goal-text').text()).toBe(original);
    expect(wrapper.get('.ai-goal-progress').text()).toContain('第 2 / 4 步');
    expect(wrapper.find('[role="alertdialog"]').exists()).toBe(false);
    expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
    await control('继续');
    await flushPromises();
    expect(wrapper.get('.ai-goal-text').text()).toBe(original);
    expect(wrapper.get('.ai-goal-progress').text()).toContain('第 2 / 4 步');
    expect(wrapper.get('.ai-goal-bar').text()).toContain('进行中的目标');
  });

  it('编辑目标时点击停止生成暂停本次执行，保留未保存的编辑稿', async () => {
    const { wrapper } = setup();
    await wrapper.get('.ai-goal-edit').trigger('click');
    const field = wrapper.get<HTMLTextAreaElement>('.ai-goal-editor textarea');
    await field.setValue('草稿内容');
    await wrapper.get('.ai-scroll-btn').trigger('click');
    await flushPromises();
    expect(wrapper.get('.goal-controls pre').text()).toContain('"action": "pause_goal"');
    expect(wrapper.get('.ai-goal-bar').text()).toContain('已暂停');
    expect(field.element.value).toBe('草稿内容');
    expect(wrapper.get('.ai-goal-editor .ai-goal-primary').attributes('disabled')).toBeUndefined();
    await wrapper.get('.ai-goal-editor .ai-goal-primary').trigger('click');
    await flushPromises();
    expect(wrapper.get('.ai-goal-text').text()).toBe('草稿内容');
    expect(wrapper.get('.goal-controls pre').text()).toContain('"previous_run_id"');
    expect(wrapper.findAll('.ai-user-message .ai-goal-badge')).toHaveLength(2);
  });

  it('普通停止回调与迟到的停止事件不能取消已暂停的原卡', async () => {
    const { wrapper, chat } = setup();
    const stopSending = chat.props('onStopSending')!;
    await stopSending();
    await flushPromises();
    expect(wrapper.get('.ai-goal-bar').text()).toContain('已暂停');
    const paused = wrapper.get('.goal-controls pre').text();
    expect(paused).toContain('"action": "pause_goal"');
    await stopSending();
    chat.vm.$emit('stopStreaming');
    await flushPromises();
    expect(wrapper.get('.goal-controls pre').text()).toBe(paused);
    expect(wrapper.get('.ai-goal-progress').text()).toContain('第 2 / 4 步');
    expect(wrapper.get('.ai-goal-bar').text()).toContain('已暂停');
  });

  it('标准过程栏用示例请求和交付消息的时间计算耗时', async ({ onTestFinished }) => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(1800000000000);
    onTestFinished(() => {
      now.mockRestore();
    });
    const { wrapper, control } = setup();
    now.mockReturnValue(1800000006500);
    await control('完成');
    expect(wrapper.get('.ai-message-process-header-text').text()).toBe('已完成，耗时 6s');
  });
  it('完成自动收起，继续普通对话时保留交付结果和历史目标标识', async () => {
    const { wrapper, control, chat, input, typeDraft } = setup();
    await control('完成');
    expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
    expect(wrapper.find('.ai-goal-tag').exists()).toBe(false);
    expect(wrapper.find('.ai-goal-progress').exists()).toBe(false);
    expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
    expect(wrapper.get('.ai-message-container').text()).toContain('周报已整理完成');
    await typeDraft('这周有哪些变更？');
    expect(await input.vm.triggerSendMessage()).toBe(true);
    await flushPromises();
    expect(wrapper.get('.ai-goal-content').text()).toContain('普通对话任务');
    chat.vm.$emit('stopStreaming');
    await flushPromises();
    expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
    expect(wrapper.findAll('.ai-user-message .ai-goal-badge')).toHaveLength(1);
    expect(wrapper.get('.ai-message-container').text()).toContain('周报已整理完成');
    expect(wrapper.get('.goal-controls pre').text()).not.toContain('"action": "cancel_goal"');
  });
  it('刷新后立即恢复完整快照和原进度，接管和历史同步不覆盖编辑草稿', async () => {
    const { wrapper, control, chat } = setup();
    const original = chat.props('messages')[1];
    await control('刷新会话');
    expect(chat.props('messages')[1]).toEqual(original);
    expect(wrapper.get('.ai-goal-text').text()).toContain('Word 周报');
    expect(wrapper.get('.ai-goal-progress').text()).toContain('第 2 / 4 步');
    expect(wrapper.text()).not.toContain('正在规划下一步');
    await wrapper.get('.ai-goal-edit').trigger('click');
    await wrapper.get('.ai-goal-editor textarea').setValue('继续修改');
    await control('接管当前执行');
    await control('同步消息历史');
    await flushPromises();
    expect(wrapper.get<HTMLTextAreaElement>('.ai-goal-editor textarea').element.value).toBe('继续修改');
    expect(wrapper.get('.ai-goal-progress').text()).toContain('第 2 / 4 步');
    expect(chat.props('messages')).toHaveLength(2);
    await wrapper.get('.ai-goal-editor-cancel').trigger('click');
    await wrapper.get('[aria-label="暂停目标"]').trigger('click');
    await flushPromises();
    await control('刷新会话');
    await wrapper.get('.ai-goal-edit').trigger('click');
    await wrapper.get('.ai-goal-editor textarea').setValue('整理灰度验证数据并导出 PDF');
    await wrapper.get('.ai-goal-editor .ai-goal-primary').trigger('click');
    await flushPromises();
    const { request, snapshot } = JSON.parse(wrapper.get('.goal-controls pre').text());
    expect(request.save.property.goal_mode).toBe(true);
    expect(request.execute.execute_kwargs).toMatchObject({
      expected_goal_version: 1,
      previous_run_id: expect.any(String),
    });
    expect(snapshot.content).toMatchObject({ goal_version: 2, revision: 1 });
    expect(snapshot.content.tasks).toHaveLength(4);
    expect(snapshot.content).not.toHaveProperty('run_id');
    expect(wrapper.findAll('.ai-user-message .ai-goal-badge')).toHaveLength(2);
  });
  it('编辑遇到旧执行结束，补发后接管旧卡仍展示新版和已有进度', async () => {
    const { wrapper, control } = setup();
    const readState = () => JSON.parse(wrapper.get('.goal-controls pre').text());
    const previous = readState();
    const text = '汇总本周发布记录并补充灰度验证结论';
    await wrapper.get('select[aria-label="模拟回执"]').setValue('ended');
    await wrapper.get('.ai-goal-edit').trigger('click');
    await wrapper.get('.ai-goal-editor textarea').setValue(text);
    await wrapper.get('.ai-goal-editor .ai-goal-primary').trigger('click');
    await flushPromises();
    const next = readState();
    expect(next.snapshot.content).toMatchObject({ goal_id: previous.snapshot.content.goal_id, goal_version: 2, goal_content: text });
    expect(next.runId).not.toBe(previous.runId);
    await control('接管并回放旧卡');
    expect(readState().snapshot).toEqual(next.snapshot);
    expect(wrapper.get('.ai-goal-text').text()).toBe(text);
    expect(wrapper.get('.ai-goal-progress').text()).toContain('第 2 / 4 步');
    await control('完成');
    await control('刷新会话');
    expect(readState().snapshot.content).toMatchObject({ goal_version: 2, goal_status: 'completed', revision: 2 });
    expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
    expect(wrapper.findAll('.ai-user-message .ai-goal-badge')).toHaveLength(2);
  });
  it('暂停已受理时等回执，暂停后仍需单独确认删除', async () => {
    const { wrapper, input, control } = setup();
    await wrapper.get('select[aria-label="模拟回执"]').setValue('accepted');
    await wrapper.get('.ai-scroll-btn').trigger('click');
    await flushPromises();
    const request = wrapper.get('.goal-controls pre').text();
    expect(request).toContain('"action": "pause_goal"');
    expect(wrapper.get('.goal-preview .goal-notice').text()).toContain('确认停止生效');
    expect(wrapper.get('.ai-goal-bar').text()).toContain('进行中的目标');
    await input.get('.send-message-icon').trigger('click');
    expect(wrapper.get('.goal-controls pre').text()).toBe(request);
    await control('确认停止生效');
    await flushPromises();
    expect(wrapper.find('.goal-notice').exists()).toBe(false);
    expect(wrapper.get('.ai-goal-bar').text()).toContain('已暂停');
    await wrapper.get('select[aria-label="模拟回执"]').setValue('normal');
    await wrapper.get('.ai-goal-delete').trigger('click');
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('确认删除目标');
    await wrapper.get('.ai-goal-confirm .ai-goal-primary').trigger('click');
    await flushPromises();
    expect(wrapper.get('.goal-controls pre').text()).toContain('"action": "cancel_goal"');
    expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
  });

  it('退出后展示普通回复，不残留目标栏、停止按钮或等待提示', async () => {
    const { wrapper, chat, input, control, typeDraft } = setup();
    expect(chat.props()).not.toHaveProperty('goal');
    await wrapper.get('.ai-goal-tag button').trigger('click');
    await typeDraft('转成普通问答');
    expect(await input.vm.triggerSendMessage()).toBe(true);
    await flushPromises();
    const pending = wrapper.findAll('.ai-user-message').at(-1)!;
    expect(pending.text()).toContain('转成普通问答');
    expect(pending.find('.ai-user-message-loading').exists()).toBe(true);
    expect(pending.find('.ai-goal-badge').exists()).toBe(false);
    await control('采纳最早一条 (1)');
    await flushPromises();
    expect(wrapper.text()).toContain('已退出目标模式');
    expect(wrapper.find('.ai-user-message-loading').exists()).toBe(false);
    expect(wrapper.findAll('.ai-user-message').filter(row => row.text().includes('转成普通问答'))).toHaveLength(1);
    expect(wrapper.findAll('.ai-user-message .ai-goal-badge')).toHaveLength(1);
    expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
    expect(wrapper.find('.ai-loading-message').exists()).toBe(false);
    expect(wrapper.findAll('.ai-scroll-btn').some(button => button.text() === '停止生成' && button.isVisible())).toBe(
      false,
    );
  });

  it.each([false, true])('切换时使用方确认停止后回填新目标并清空草稿，字符串回填为 %s', async plain => {
    const { wrapper, input, control, typeDraft, readDraft } = setup();
    await wrapper.get('select[aria-label="模拟回执"]').setValue('accepted');
    input.getComponent(InputMenu).vm.$emit('select', { type: 'goal', id: '__built_in_goal__', name: '目标' });
    await typeDraft('整理下月迭代计划', plain);
    const sent = input.vm.triggerSendMessage();
    await nextTick();
    await wrapper.get('.ai-goal-confirm .ai-goal-primary').trigger('click');
    await flushPromises();
    expect(wrapper.get('.ai-goal-text').text()).toContain('Word 周报');
    expect(readDraft()).toBe('整理下月迭代计划');
    await control('确认停止生效');
    expect(await sent).toBe(true);
    await flushPromises();
    expect(wrapper.get('.ai-goal-text').text()).toBe('整理下月迭代计划');
    expect(wrapper.findAll('.ai-user-message .ai-goal-badge')).toHaveLength(2);
    expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
    expect(wrapper.text()).not.toContain('正在规划下一步');
    expect(readDraft()).toBe('');
    await control('接管并回放旧卡');
    expect(wrapper.get('.ai-goal-text').text()).toBe('整理下月迭代计划');
  });
});
