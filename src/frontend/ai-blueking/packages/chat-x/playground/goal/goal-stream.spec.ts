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
import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ChatContainer, isGoalActivity, MessageRole } from '../../src';
import GoalStream from './goal-stream.vue';

describe('目标对话示例', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('使用标准过程栏展示整轮状态和耗时，完成后仍可展开工具调用和问询', async () => {
    const wrapper = mount(GoalStream, { attachTo: document.body });
    try {
      const header = () => wrapper.get('.ai-message-process-header');
      const status = () => header().get('.ai-message-process-header-text').text();
      // 只有目标快照时不额外显示过程栏，首条工具调用到达后再显示。
      expect(wrapper.find('.ai-message-process-header').exists()).toBe(false);
      await vi.advanceTimersByTimeAsync(2000);
      expect(status()).toBe('处理中');
      await wrapper.get('[aria-label="暂停目标"]').trigger('click');
      await flushPromises();
      expect(status()).toContain('已暂停');
      await wrapper.get('.resume').trigger('click');
      await vi.advanceTimersByTimeAsync(12000);
      expect(status()).toContain('待确认');
      await wrapper.get('.ai-user-question-option').trigger('click');
      await wrapper.get('.ai-user-question-card__complete').trigger('click');
      await flushPromises();
      expect(status()).toBe('处理中');
      await vi.advanceTimersByTimeAsync(1500);
      const writingAt = Date.now();
      await vi.advanceTimersByTimeAsync(13500);
      const messages = wrapper.getComponent(ChatContainer).props('messages');
      const deliveredAt = Number(messages.at(-1)?.createdAt);
      expect(deliveredAt).toBeGreaterThan(writingAt);
      const seconds = Math.floor((deliveredAt - Number(messages[0].createdAt)) / 1000);
      expect(status()).toBe(`已完成，耗时 ${seconds}s`);
      expect(wrapper.find('.ai-artifact-file-card').exists()).toBe(true);
      expect(wrapper.text()).not.toContain('list_releases');
      await header().trigger('click');
      expect(wrapper.text()).toContain('list_releases');
      expect(wrapper.text()).toContain('get_export_metrics');
      expect(wrapper.get('.ai-user-question-answered').text()).toContain('研发团队');
      expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
    } finally {
      wrapper.unmount();
    }
  });

  it('直接挂载聊天，暂停、继续、填写问询、交付和重新演示无需调试面板', async () => {
    const wrapper = mount(GoalStream, { attachTo: document.body });
    try {
      const chat = () => wrapper.getComponent(ChatContainer);
      const messages = () => chat().props('messages');
      expect(wrapper.find('.goal-controls').exists()).toBe(false);
      expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
      expect(wrapper.get('.ai-goal-bar').text()).toContain('进行中的目标');
      expect(wrapper.text()).not.toContain('正在规划下一步');
      expect(wrapper.find('.ai-goal-progress').exists()).toBe(false);
      await vi.advanceTimersByTimeAsync(2000);
      expect(wrapper.get('.ai-goal-progress').text()).toContain('第 1 / 4 步');
      await wrapper.get('[aria-label="暂停目标"]').trigger('click');
      await flushPromises();
      expect(wrapper.get('.ai-goal-bar').text()).toContain('已暂停');
      expect(wrapper.text()).not.toContain('正在调用');
      await wrapper.get('header .resume').trigger('click');
      await vi.advanceTimersByTimeAsync(12000);
      expect(wrapper.get('.ai-goal-progress').text()).toContain('第 3 / 4 步');
      expect(wrapper.get('.ai-goal-bar').text()).toContain('待确认');
      expect(wrapper.find('.resume').exists()).toBe(false);
      expect(wrapper.get('.ai-user-question-card').text()).toContain('周报主要给谁看');
      expect(messages().filter(m => m.role === MessageRole.Tool)).toHaveLength(2);
      await wrapper.get('.ai-user-question-card__skip').trigger('click');
      await vi.advanceTimersByTimeAsync(15000);
      expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
      expect(wrapper.find('.ai-goal-tag').exists()).toBe(false);
      expect(wrapper.find('.ai-user-message .ai-goal-badge').exists()).toBe(true);
      expect(messages().filter(isGoalActivity)).toHaveLength(1);
      expect(wrapper.get('.ai-artifact-file-card-name').text()).toContain('发布周报');
      expect(wrapper.find('.ai-goal-progress').exists()).toBe(false);
      expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
      await wrapper.get('.replay').trigger('click');
      expect(messages()).toHaveLength(2);
      expect(wrapper.find('.ai-artifact-file-card-name').exists()).toBe(false);
    } finally {
      wrapper.unmount();
    }
  });

  it('问询直接展示两个阅读对象，选择负责人后原生回显答案并交付精简版', async () => {
    const wrapper = mount(GoalStream, { attachTo: document.body });
    try {
      await vi.advanceTimersByTimeAsync(12000);
      const options = wrapper.findAll('.ai-user-question-option');
      expect(options[0].text()).toContain('研发团队');
      expect(options[1].text()).toContain('项目负责人');
      await options[1].trigger('click');
      await wrapper.get('.ai-user-question-card__complete').trigger('click');
      await flushPromises();
      expect(wrapper.get('.ai-user-question-answered').text()).toContain('项目负责人');
      expect(wrapper.get('.ai-goal-progress').text()).toContain('第 4 / 4 步');
      await vi.advanceTimersByTimeAsync(13000);
      expect(wrapper.find('.ai-user-question-card').exists()).toBe(false);
      expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
      const report = wrapper.getComponent(ChatContainer).props('messages').at(-1)!;
      expect(report.content).toContain('0.32%');
      expect(report.content).not.toContain('P95');
      await wrapper.get('.ai-artifact-file-card').trigger('click');
      await flushPromises();
      expect(wrapper.find('.ai-file-artifact-panel').exists()).toBe(true);
      expect(wrapper.get('.ai-artifact-markdown-preview').text()).toContain('0.32%');
    } finally {
      wrapper.unmount();
    }
  });
});
