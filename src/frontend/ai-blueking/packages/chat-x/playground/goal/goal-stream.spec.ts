import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ChatContainer, isGoalActivity, MessageRole } from '../../src';
import GoalStream from './goal-stream.vue';

describe('目标对话示例', () => {
  beforeEach(() => { vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] }); });
  afterEach(() => { vi.useRealTimers(); });

  it('直接挂载聊天，暂停、继续、填写问询、交付和重新演示无需调试面板', async () => {
    const wrapper = mount(GoalStream, { attachTo: document.body });
    try {
      const chat = () => wrapper.getComponent(ChatContainer);
      const messages = () => chat().props('messages');
      expect(wrapper.find('.goal-controls').exists()).toBe(false);
      expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
      expect(wrapper.get('.ai-goal-planning').text()).toContain('正在规划下一步');
      await vi.advanceTimersByTimeAsync(2000);
      expect(wrapper.get('.ai-goal-progress').text()).toContain('第 1 / 4 步');
      await wrapper.get('[aria-label="暂停目标"]').trigger('click');
      await flushPromises();
      expect(wrapper.get('.ai-goal-bar').text()).toContain('已暂停');
      expect(wrapper.text()).not.toContain('正在调用');
      await wrapper.get('.resume').trigger('click');
      await vi.advanceTimersByTimeAsync(12000);
      expect(wrapper.get('.ai-goal-progress').text()).toContain('第 3 / 4 步');
      expect(wrapper.get('.ai-goal-bar').text()).toContain('待确认');
      expect(wrapper.find('.resume').exists()).toBe(false);
      expect(wrapper.get('.ai-user-question-card').text()).toContain('周报主要给谁看');
      expect(messages().filter(m => m.role === MessageRole.Tool)).toHaveLength(2);
      await wrapper.get('.ai-user-question-card__skip').trigger('click');
      await vi.advanceTimersByTimeAsync(15000);
      expect(wrapper.get('.ai-goal-bar').text()).toContain('已完成');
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
      expect(wrapper.get('.ai-goal-bar').text()).toContain('已完成');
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
