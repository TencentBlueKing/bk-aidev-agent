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
import { Tippy } from 'vue-tippy';

import { APPROVAL_STATUS, InterruptReason, MessageContentType, MessageRole, MessageStatus } from '../../ag-ui/types';
import { RenderMode } from '../../common';
import { MessageToolsStatus } from '../../types';
import ShortcutRender from '../ai-shortcut/shortcut-render/shortcut-render.vue';
import ChatContainer from '../chat-container/chat-container.vue';
import ChatInput from '../chat-input/chat-input.vue';
import { InputMenu } from '../chat-input/input-menu';
import {
  resolveProcessCollapseIndex,
  shouldShowMessageProcess,
} from '../chat-message/message-process/message-process-status';
import MessageRender from '../chat-message/message-render/message-render.vue';
import GoalProgress from './goal-progress.vue';

import type { GoalActivityMessage, Message, UserMessage } from '../../ag-ui/types';
import type { OnGoalAction, Shortcut } from '../../types';

enableAutoUnmount(afterEach);
const user: UserMessage = {
  id: 'u1',
  messageId: 'u1',
  role: MessageRole.User,
  status: MessageStatus.Complete,
  content: '整理周报',
  property: { goal_mode: true },
};
function makeCard(paused = false): GoalActivityMessage {
  return {
    messageId: 'm1',
    id: 'm1',
    role: MessageRole.Activity,
    status: MessageStatus.Complete,
    activityType: MessageContentType.Goal,
    content: {
      goal_id: 'g1',
      goal_version: 1,
      revision: 2,
      source_message_id: 'u1',
      goal_content: '整理周报',
      goal_status: paused ? 'paused' : 'running',
      tasks: ['汇总数据', '核对数据', '撰写周报', '导出文件'].map((subject, i) => ({
        task_id: String(i + 1),
        subject,
        description: subject,
        status: i === 0 ? 'completed' : i === 1 ? (paused ? 'paused' : 'running') : 'pending',
      })),
    },
  };
}
const shortcut: Shortcut = { id: 'report', name: '生成报告' };
function setup(active = true, extra: Record<string, unknown> = {}) {
  const onGoalAction = vi.fn<OnGoalAction>(async () => true);
  const onSendMessage = vi.fn(async () => {});
  const messages: Message[] = active ? [{ ...user }, makeCard()] : [];
  const wrapper = mount(ChatContainer, {
    attachTo: document.body,
    props: {
      modelValue: '新草稿',
      messages,
      onGoalAction,
      onSendMessage,
      features: { sessionSteer: true },
      messageStatus: active ? MessageStatus.Streaming : MessageStatus.Complete,
      messageToolsStatus: MessageToolsStatus.Hidden,
      ...extra,
    },
  });
  const chooseGoal = async () => {
    wrapper.getComponent(InputMenu).vm.$emit('select', { id: '__built_in_goal__', name: '目标', type: 'goal' });
    await nextTick();
  };
  return { wrapper, onGoalAction, onSendMessage, chooseGoal };
}

describe('目标消息渲染', () => {
  it('只为有布尔标记的用户气泡展示目标，保留原正文', async () => {
    const wrapper = mount(MessageRender, { props: { message: user, messageToolsStatus: MessageToolsStatus.Hidden } });
    expect(wrapper.find('.ai-goal-badge').exists()).toBe(true);
    expect(wrapper.text()).toContain('整理周报');
    await wrapper.setProps({ message: { ...user, property: {} } });
    expect(wrapper.find('.ai-goal-badge').exists()).toBe(false);
  });
  it('用户气泡的等待状态由单条消息控制，关闭后保留正文和目标标记', async () => {
    const wrapper = mount(MessageRender, { props: { message: { ...user, loading: true } } });
    expect(wrapper.get('.ai-user-message').attributes('aria-busy')).toBe('true');
    expect(wrapper.get('.ai-user-message-loading').attributes('aria-label')).toBe('处理中');
    expect(wrapper.find('.ai-user-message-tools').exists()).toBe(false);
    await wrapper.setProps({ message: { ...user, loading: false } });
    expect(wrapper.find('.ai-user-message-loading').exists()).toBe(false);
    expect(wrapper.find('.ai-user-message-tools').exists()).toBe(true);
    expect(wrapper.get('.ai-user-message-content').text()).toBe('整理周报');
    expect(wrapper.get('.ai-goal-badge').text()).toBe('目标');
  });
  it('普通任务组展示步骤，不能触发目标操作，状态取自活动正文', () => {
    const message = makeCard();
    message.content.goal_content = '';
    const wrapper = mount(MessageRender, { props: { message } });
    expect(wrapper.text()).toContain('执行中');
    expect(wrapper.findAll('.ai-goal-task')).toHaveLength(4);
    expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
  });
  it('渲染无需判断后台修订顺序，缺少可渲染内容的活动安全跳过', async () => {
    const message = makeCard();
    message.content.revision = 0;
    const wrapper = mount(MessageRender, { props: { message } });
    expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
    expect(wrapper.text()).not.toContain('目标记录');
    await wrapper.setProps({
      message: { ...message, content: { ...message.content, tasks: null } } as unknown as Message,
    });
    expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
  });
  it('任务卡在过程折叠时仍保留，单独一张卡不显示额外完成结论', () => {
    const messages: Message[] = [
      makeCard(),
      { role: MessageRole.Assistant, messageId: 'a1', id: 'a1', content: '正文', status: MessageStatus.Complete },
    ];
    expect(resolveProcessCollapseIndex(messages, false)).toBe(1);
    const ordinary = makeCard();
    ordinary.content.goal_content = '';
    expect(resolveProcessCollapseIndex([ordinary, messages[1]], false)).toBe(0);
    expect(shouldShowMessageProcess({ type: MessageRole.Assistant, messages: [makeCard()] })).toBe(false);
  });
});

describe('ChatContainer 目标模式', () => {
  it('只传消息也能看见当前目标和进度，未绑定操作时没有目标入口和编辑按钮', () => {
    const { wrapper } = setup(true, { onGoalAction: undefined });
    expect(wrapper.get('.ai-goal-text').text()).toBe('整理周报');
    expect(wrapper.get('.ai-goal-progress').text()).toContain('第 2 / 4 步');
    expect(wrapper.find('.ai-goal-edit').exists()).toBe(false);
    expect(wrapper.find('.ai-goal-delete').exists()).toBe(false);
    expect(wrapper.find('.ai-add-menu-btn').exists()).toBe(false);
    expect(wrapper.props()).not.toHaveProperty('goal');
  });
  it('使用方传入冻结的目标和用户消息时可以直接渲染', () => {
    const message = makeCard();
    Object.freeze(message.content);
    const messages = [Object.freeze({ ...user }), Object.freeze(message)];
    const { wrapper } = setup(true, { messages });
    expect(wrapper.get('.ai-goal-text').text()).toBe('整理周报');
    expect(wrapper.get('.ai-goal-badge').text()).toBe('目标');
    expect(messages.every(m => m.uid === undefined)).toBe(true);
  });
  it('目标只显示在输入区，消息列表没有目标记录、空白分组和占位消息', () => {
    const { wrapper } = setup();
    const list = wrapper.get('.ai-message-container');
    expect(list.find('.ai-goal-content').exists()).toBe(false);
    expect(list.text()).not.toContain('目标记录');
    expect(list.findAll('.message-group')).toHaveLength(1);
    expect(list.findAll('.ai-message-item')).toHaveLength(1);
    expect(list.find('.ai-loading-message').exists()).toBe(false);
    expect(list.find('.ai-goal-badge').exists()).toBe(true);
    expect(wrapper.get('.ai-goal-progress').text()).toBe('第 2 / 4 步');
    expect(wrapper.get('.ai-goal-text').text()).toBe('整理周报');
  });
  it('目标和回复同组时保留助手正文，不重复显示目标或占用列表位置', () => {
    const { wrapper } = setup(true, {
      messages: [
        user,
        makeCard(),
        { role: MessageRole.Assistant, messageId: 'a', id: 'a', content: '已核对数据', status: MessageStatus.Complete },
      ],
    });
    const list = wrapper.get('.ai-message-container');
    expect(list.text()).toContain('已核对数据');
    expect(list.findAll('.ai-message-item')).toHaveLength(2);
    expect(list.find('.ai-goal-content').exists()).toBe(false);
  });
  it('过程栏按本轮目标区分待审批、已暂停和失败，保留普通消息的状态优先级', async () => {
    const goal = makeCard(true);
    const answer: Message = {
      role: MessageRole.Assistant,
      messageId: 'a',
      id: 'a',
      content: '已核对数据',
      status: MessageStatus.Complete,
    };
    const ticket = (status: APPROVAL_STATUS): Message => ({
      role: MessageRole.Interrupt,
      id: 'i',
      messageId: 'i',
      status: MessageStatus.Complete,
      content: {
        outcome: {
          type: 'interrupt',
          interrupts: [
            {
              id: 'approval',
              toolCallId: 'tool',
              reason: InterruptReason.AIDevToolApproval,
              metadata: { ticket: { status, approvers: [], sn: '1', title: '导出', submit_time: '', url: '' } },
            },
          ],
        },
      },
    });
    const { wrapper } = setup(false, { messages: [user, goal, answer, ticket(APPROVAL_STATUS.PENDING)] });
    const status = () => wrapper.get('.ai-message-process-header-text').text();
    expect(status()).toBe('待确认');
    await wrapper.setProps({ messages: [user, goal, answer, ticket(APPROVAL_STATUS.APPROVED)] });
    expect(status()).toBe('已暂停');
    const failed = { ...goal, content: { ...goal.content, goal_status: 'failed' as const } };
    await wrapper.setProps({ messages: [user, failed, answer] });
    expect(status()).toBe('失败');
    const incomplete = { ...makeCard(), id: 'm2', messageId: 'm2' };
    Reflect.deleteProperty(incomplete.content, 'revision');
    await wrapper.setProps({ messages: [user, failed, answer, incomplete] });
    expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
    expect(status()).toBe('已完成');
    await wrapper.setProps({ messages: [user, goal, { ...answer, status: MessageStatus.Error }] });
    expect(status()).toBe('失败');
    await wrapper.setProps({ messages: [user, { ...goal, content: { ...goal.content, goal_content: '' } }, answer] });
    expect(status()).toBe('已完成');
  });
  it('暂停、失败保留目标，完成或删除时自动收起且不回退到旧目标', async () => {
    const revised = makeCard();
    revised.id = revised.messageId = 'm2';
    revised.content = { ...revised.content, goal_version: 2, goal_content: '改为月报' };
    const messages: Message[] = [user, makeCard(), revised, { ...user, id: 'u2', messageId: 'u2', property: {} }];
    const { wrapper } = setup(true, { messages });
    expect(wrapper.get('.ai-goal-text').text()).toBe('改为月报');
    expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
    for (const goal_status of ['paused', 'failed'] as const) {
      await wrapper.setProps({
        messages: [user, makeCard(), { ...revised, content: { ...revised.content, goal_status } }],
      });
      expect(wrapper.get('.ai-goal-text').text()).toBe('改为月报');
      expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
    }
    for (const goal_status of ['completed', 'cancelled'] as const) {
      await wrapper.setProps({
        messages: [user, makeCard(), { ...revised, content: { ...revised.content, goal_status } }],
      });
      expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
      expect(wrapper.find('.ai-goal-tag').exists()).toBe(false);
      expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
      expect(wrapper.find('.ai-user-message .ai-goal-badge').exists()).toBe(true);
    }
  });
  it('只有目标正文和运行信息时不显示目标栏，收到完整快照后显示进度并支持暂停', async () => {
    const item = makeCard();
    const incomplete = {
      ...item,
      content: {
        goal_id: 'g1',
        goal_version: 1,
        goal_content: '整理周报',
        goal_status: 'running',
        run_id: 'r1',
        source_message_id: 'u1',
      },
    };
    const { wrapper, onGoalAction } = setup(true, { messages: [incomplete], modelValue: '' });
    expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
    expect(wrapper.find('.ai-goal-tag').exists()).toBe(false);
    expect(wrapper.find('.ai-goal-progress').exists()).toBe(false);
    expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
    expect(wrapper.find('[aria-label="暂停目标"]').exists()).toBe(false);

    await wrapper.setProps({ messages: [item] });
    expect(shouldShowMessageProcess({ type: MessageRole.Assistant, messages: [item] })).toBe(false);
    expect(wrapper.get('.ai-goal-text').text()).toBe('整理周报');
    expect(wrapper.get('.ai-goal-progress').text()).toContain('第 2 / 4 步');
    await wrapper.get('[aria-label="暂停目标"]').trigger('click');
    await flushPromises();
    expect(onGoalAction).toHaveBeenCalledExactlyOnceWith({ kind: 'pause', message: item });
  });
  it('仅有历史目标气泡且没有执行时不反推目标，也不显示等待和停止生成', async () => {
    const { wrapper } = setup(false, { messages: [user, { ...user, id: 'u2', messageId: 'u2', content: '改为 PDF' }] });
    expect(wrapper.findAll('.ai-user-message .ai-goal-badge')).toHaveLength(2);
    expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
    expect(wrapper.find('.ai-loading-message').exists()).toBe(false);
    expect(wrapper.findAll('.ai-scroll-btn').some(b => b.isVisible() && b.text() === '停止生成')).toBe(false);
    await wrapper.setProps({ messageStatus: MessageStatus.Pending });
    expect(wrapper.find('.ai-loading-message').exists()).toBe(true);
  });
  it('手动暂停时可编辑，失败时仅允许继续对话或删除', async () => {
    const paused = makeCard(true);
    const { wrapper } = setup(false, { messages: [paused] });
    expect(wrapper.get('.ai-goal-edit').attributes('disabled')).toBeUndefined();
    await wrapper.setProps({ messages: [{ ...paused, content: { ...paused.content, goal_status: 'failed' } }] });
    expect(wrapper.get('.ai-goal-edit').attributes('disabled')).toBeDefined();
    expect(wrapper.get('.ai-goal-delete').attributes('disabled')).toBeUndefined();
  });
  it('没有目标记录的普通对话保留原有等待占位，真实发送状态不受历史影响', async () => {
    const ordinary = { ...user, property: {}, content: '普通提问' };
    const { wrapper } = setup(false, { messages: [ordinary] });
    expect(wrapper.find('.ai-loading-message').exists()).toBe(true);
    await wrapper.setProps({ messages: [user, { ...ordinary, id: 'u2', messageId: 'u2' }] });
    expect(wrapper.find('.ai-loading-message').exists()).toBe(false);
    await wrapper.setProps({ messageStatus: MessageStatus.Pending });
    expect(wrapper.find('.ai-loading-message').exists()).toBe(true);
    await wrapper.setProps({
      messageStatus: MessageStatus.Complete,
      messages: [
        user,
        {
          role: MessageRole.Assistant,
          id: 'a',
          messageId: 'a',
          status: MessageStatus.Complete,
          content: '原目标已交付',
        },
        { ...ordinary, id: 'u3', messageId: 'u3' },
      ],
    });
    expect(wrapper.find('.ai-loading-message').exists()).toBe(true);
  });
  it('普通对话的任务仍显示在消息区，不生成输入区目标栏', () => {
    const tasks = makeCard();
    tasks.content.goal_content = '';
    const { wrapper } = setup(true, { messages: [user, tasks] });
    expect(wrapper.get('.ai-goal-content').text()).toContain('任务步骤');
    expect(wrapper.findAll('.ai-goal-task')).toHaveLength(4);
    expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
  });
  it('使用方更新原卡即可改变进度，组件不缓存或比较 revision', async () => {
    const { wrapper } = setup();
    const updated = makeCard();
    updated.content.revision = 1;
    updated.content.tasks = updated.content.tasks.slice(1);
    await wrapper.setProps({ messages: [user, updated] });
    expect(wrapper.get('.ai-goal-progress').text()).toContain('第 1 / 3 步');
  });
  it('只有目标能力时仍有加号，选择后保留快捷指令、文档和草稿，首发只走目标回调', async () => {
    const { wrapper, chooseGoal, onGoalAction, onSendMessage } = setup(false, {
      selectedShortcut: shortcut,
      shortcuts: [shortcut],
    });
    expect(wrapper.find('.ai-add-menu-btn').exists()).toBe(true);
    await chooseGoal();
    expect(wrapper.find('.ai-goal-tag').exists()).toBe(true);
    expect(wrapper.find('.selected-shortcut-btn').exists()).toBe(true);
    expect(wrapper.emitted('update:modelValue')).toBeUndefined();
    await wrapper.getComponent(ChatInput).vm.triggerSendMessage();
    expect(onSendMessage).not.toHaveBeenCalled();
    expect(onGoalAction.mock.calls[0][0]).toMatchObject({
      kind: 'create',
      draft: { content: '新草稿', shortcut, entry: 'input' },
    });
  });
  it.each([false, true])('表单指令只显示原有标题和关闭按钮，已有目标为 %s', async active => {
    const form: Shortcut = { ...shortcut, components: [{ type: 'text', name: '渠道', key: 'channel' }] };
    const { wrapper, onGoalAction } = setup(active, { selectedShortcut: form, shortcuts: [form] });
    const header = wrapper.get('.ai-shortcut-render-header');
    expect(header.text()).toBe(form.name);
    expect(header.find('.header-close').exists()).toBe(true);
    expect(wrapper.find('.ai-goal-form-add').exists()).toBe(false);
    expect(wrapper.find('.ai-goal-tag').exists()).toBe(false);
    if (!active) {
      wrapper.getComponent(ShortcutRender).vm.$emit('submit', { channel: '门户' });
      await flushPromises();
      expect(wrapper.emitted('shortcutSubmit')).toEqual([[{ channel: '门户' }]]);
    }
    await header.get('.header-close').trigger('click');
    expect(wrapper.emitted('shortcutClose')).toHaveLength(1);
    expect(onGoalAction).not.toHaveBeenCalled();
  });
  it('先选目标再打开表单时隐藏标签，取消恢复原选中态，提交保留目标和表单值', async () => {
    const form: Shortcut = { ...shortcut, components: [{ type: 'text', name: '渠道', key: 'channel' }] };
    const { wrapper, chooseGoal, onGoalAction } = setup(false, {
      shortcuts: [form],
      messageStatus: MessageStatus.Streaming,
      features: { sessionSteer: false },
    });
    await chooseGoal();
    await wrapper.setProps({ selectedShortcut: form });
    expect(wrapper.getComponent(ShortcutRender).props('submitDisabled')).toBe(false);
    expect(wrapper.find('.ai-goal-tag').exists()).toBe(false);
    expect(wrapper.get('.ai-shortcut-render-header').text()).toBe(form.name);
    await wrapper.get('.shortcut-footer button:last-child').trigger('click');
    await wrapper.setProps({ selectedShortcut: null });
    expect(wrapper.find('.ai-goal-tag').isVisible()).toBe(true);
    expect(onGoalAction).not.toHaveBeenCalled();
    await wrapper.setProps({ selectedShortcut: form });
    wrapper.getComponent(ShortcutRender).vm.$emit('submit', { channel: '门户' });
    await flushPromises();
    expect(onGoalAction.mock.calls[0][0]).toMatchObject({
      kind: 'create',
      draft: { entry: 'form', formModel: { channel: '门户' } },
    });
    expect(wrapper.emitted('shortcutSubmit')).toBeUndefined();
  });
  it('临时关闭快捷指令时保留目标表单草稿，并阻止表单和直接提交', async () => {
    const form: Shortcut = { ...shortcut, components: [{ type: 'text', name: '渠道', key: 'channel' }] };
    const { wrapper, chooseGoal, onGoalAction } = setup(false, { shortcuts: [form] });
    await chooseGoal();
    await wrapper.setProps({ selectedShortcut: form });
    const original = wrapper.getComponent(ShortcutRender);
    await original.get('input').setValue('门户');
    expect(original.vm.matchesForm({ channel: '门户' })).toBe(true);
    await wrapper.setProps({ features: { shortcuts: false } });
    expect(wrapper.find('.ai-shortcut-render-header').exists()).toBe(false);
    expect(wrapper.get('.ai-goal-tag').isVisible()).toBe(true);
    original.vm.$emit('submit', { channel: '门户' });
    expect(onGoalAction).not.toHaveBeenCalled();
    expect(wrapper.emitted('shortcutSubmit')).toBeUndefined();
    await wrapper.setProps({ features: { shortcuts: true } });
    expect(wrapper.getComponent(ShortcutRender).vm.matchesForm({ channel: '门户' })).toBe(true);
    await wrapper.setProps({ features: { shortcuts: false }, selectedShortcut: null });
    expect(await wrapper.vm.submitShortcut(shortcut)).toBe(false);
    expect(onGoalAction).not.toHaveBeenCalled();
  });
  it('直接发送为补充，原目标和快捷入口保持，待处理项不复用旧列表', async () => {
    const { wrapper, onSendMessage, onGoalAction } = setup(true, {
      pendingSteers: [
        { messageId: 'in1', content: '补充要求' },
        { messageId: 'in2', content: '补充要求' },
      ],
    });
    expect(wrapper.findAll('.ai-user-message-loading')).toHaveLength(2);
    expect(wrapper.findAll('.ai-user-message-content').map(row => row.text())).toEqual([
      '整理周报',
      '补充要求',
      '补充要求',
    ]);
    expect(wrapper.findAll('.ai-message-turn')).toHaveLength(1);
    expect(wrapper.find('.ai-loading-message').exists()).toBe(false);
    expect(wrapper.find('.ai-steer-pending-list').exists()).toBe(false);
    expect(wrapper.get('.ai-goal-progress').text()).toContain('第 2 / 4 步');
    await wrapper.getComponent(ChatInput).vm.triggerSendMessage();
    expect(onSendMessage).toHaveBeenCalledTimes(1);
    expect(onGoalAction).not.toHaveBeenCalled();
  });
  it('进入目标编辑时载入完整正文，取消后不清理原普通输入', async () => {
    const { wrapper, onGoalAction } = setup();
    expect(wrapper.find('.ai-goal-edit').exists()).toBe(true);
    await wrapper.get('.ai-goal-edit').trigger('click');
    const text = wrapper.get<HTMLTextAreaElement>('.ai-goal-editor textarea');
    expect(text.element.value).toBe('整理周报');
    await text.setValue('临时修改');
    await wrapper.get('.ai-goal-editor-cancel').trigger('click');
    expect(wrapper.find('.ai-goal-editor').exists()).toBe(false);
    expect(wrapper.getComponent(ChatInput).props('modelValue')).toBe('新草稿');
    expect(wrapper.emitted('update:modelValue')).toBeUndefined();
    expect(onGoalAction).not.toHaveBeenCalled();
  });
  it('空计划只保留目标栏，不推测规划文案和步数', () => {
    const card = makeCard();
    card.content.tasks = [];
    const { wrapper } = setup(true, { messages: [user, card] });
    expect(wrapper.text()).not.toContain('正在规划下一步');
    expect(wrapper.find('.ai-goal-progress').exists()).toBe(false);
    expect(wrapper.get('.ai-goal-text').text()).toBe('整理周报');
  });
  it('确认删除只通知一次，直到外部替换消息才收起目标栏', async () => {
    const { wrapper, onGoalAction } = setup();
    await wrapper.get('.ai-goal-delete').trigger('click');
    expect(onGoalAction).not.toHaveBeenCalled();
    await wrapper.get('.ai-goal-confirm .ai-goal-primary').trigger('click');
    await flushPromises();
    expect(onGoalAction).toHaveBeenCalledExactlyOnceWith({ kind: 'delete', message: wrapper.props('messages')[1] });
    expect(wrapper.get('.ai-goal-text').text()).toBe('整理周报');
    const ended = makeCard();
    ended.content.goal_status = 'cancelled';
    ended.content.reason = 'removed';
    await wrapper.setProps({ messages: [user, ended] });
    expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
  });
  it('确认切换只通知一次 switch，拒绝后不清稿也不走普通发送', async () => {
    const { wrapper, chooseGoal, onGoalAction, onSendMessage } = setup(true, { features: { sessionSteer: false } });
    onGoalAction.mockResolvedValueOnce(false);
    await chooseGoal();
    const sent = wrapper.getComponent(ChatInput).vm.triggerSendMessage();
    await nextTick();
    await wrapper.get('.ai-goal-confirm .ai-goal-primary').trigger('click');
    expect(await sent).toBe(false);
    expect(onGoalAction).toHaveBeenCalledExactlyOnceWith({
      kind: 'switch',
      message: wrapper.props('messages')[1],
      draft: expect.objectContaining({ content: '新草稿' }),
    });
    expect(onSendMessage).not.toHaveBeenCalled();
    expect(wrapper.emitted('update:modelValue')).toBeUndefined();
  });
  it.each([MessageStatus.Pending, MessageStatus.Streaming, MessageStatus.Fetching])(
    '%s 时关闭 sessionSteer 仍可编辑并保存目标，普通补充保持禁用',
    async messageStatus => {
      const { wrapper, onGoalAction, onSendMessage } = setup(true, {
        messageStatus,
        features: { sessionSteer: false },
      });
      expect(wrapper.get('.ai-goal-edit').attributes('disabled')).toBeUndefined();
      await wrapper.get('.ai-goal-edit').trigger('click');
      await wrapper.get('.ai-goal-editor textarea').setValue('改为整理月报');
      await wrapper.get('.ai-goal-editor .ai-goal-primary').trigger('click');
      await flushPromises();
      expect(onGoalAction).toHaveBeenCalledExactlyOnceWith({
        kind: 'edit',
        message: wrapper.props('messages')[1],
        content: '改为整理月报',
      });
      expect(wrapper.find('.ai-goal-editor').exists()).toBe(false);
      const input = wrapper.getComponent(ChatInput);
      expect(input.props('modelValue')).toBe('新草稿');
      expect(await input.vm.triggerSendMessage()).toBe(false);
      expect(onSendMessage).not.toHaveBeenCalled();
    },
  );
  it('关闭 sessionSteer 时可显式退出目标，退出请求不走普通发送', async () => {
    const { wrapper, onGoalAction, onSendMessage } = setup(true, { features: { sessionSteer: false } });
    await wrapper.get('.ai-goal-tag button').trigger('click');
    expect(await wrapper.getComponent(ChatInput).vm.triggerSendMessage()).toBe(true);
    expect(onGoalAction.mock.calls[0][0]).toMatchObject({ kind: 'exit', draft: { content: '新草稿' } });
    expect(onSendMessage).not.toHaveBeenCalled();
  });
  it('关闭停止后不能触发目标暂停，仍可编辑目标', async () => {
    const { wrapper, onGoalAction } = setup(true, {
      modelValue: '',
      features: { sessionSteer: false, stopGeneration: false },
    });
    expect(wrapper.get('.ai-goal-edit').attributes('disabled')).toBeUndefined();
    expect(wrapper.find('[aria-label="暂停目标"]').exists()).toBe(false);
    expect(wrapper.findAll('.ai-scroll-btn').some(btn => btn.isVisible() && btn.text() === '停止生成')).toBe(false);
    wrapper.getComponent({ name: 'MessageContainer' }).vm.$emit('stopStreaming');
    expect(onGoalAction).not.toHaveBeenCalled();
    expect(wrapper.emitted('stopStreaming')).toBeUndefined();
    await wrapper.setProps({ features: { sessionSteer: true, stopGeneration: false } });
    expect(wrapper.get('.ai-goal-edit').attributes('disabled')).toBeUndefined();
    expect(wrapper.find('[aria-label="暂停目标"]').exists()).toBe(false);
    await wrapper.setProps({ features: { sessionSteer: false, stopGeneration: true } });
    await wrapper.get('[aria-label="暂停目标"]').trigger('click');
    expect(onGoalAction).toHaveBeenCalledExactlyOnceWith({ kind: 'pause', message: wrapper.props('messages')[1] });
  });
  it('运行时两个停止入口只发暂停意图，目标状态由使用方回填', async () => {
    const onStopSending = vi.fn(async () => {});
    const { wrapper, onGoalAction, onSendMessage } = setup(true, { modelValue: '', onStopSending });
    const stop = wrapper.getComponent(ChatInput).get('.send-message-icon');
    await stop.trigger('click');
    await flushPromises();
    expect(onGoalAction).toHaveBeenCalledExactlyOnceWith({ kind: 'pause', message: wrapper.props('messages')[1] });
    expect(stop.attributes('aria-label')).toBe('暂停目标');
    expect(onStopSending).not.toHaveBeenCalled();
    expect(onSendMessage).not.toHaveBeenCalled();
    expect(wrapper.emitted('stopStreaming')).toBeUndefined();
    expect(wrapper.find('[role="alertdialog"]').exists()).toBe(false);
    expect(wrapper.get('.ai-goal-bar').text()).toContain('进行中的目标');
    const stopGeneration = wrapper.findAll('.ai-scroll-btn').find(button => button.text() === '停止生成');
    expect(stopGeneration?.isVisible()).toBe(true);
    await stopGeneration?.trigger('click');
    await flushPromises();
    expect(wrapper.emitted('stopStreaming')).toBeUndefined();
    expect(onGoalAction).toHaveBeenCalledTimes(2);
    expect(onGoalAction).toHaveBeenLastCalledWith({ kind: 'pause', message: wrapper.props('messages')[1] });
    expect(onStopSending).not.toHaveBeenCalled();
    await wrapper.setProps({ messages: [user, makeCard(true)], messageStatus: MessageStatus.Complete });
    expect(wrapper.get('.ai-goal-bar').text()).toContain('已暂停');
    expect(wrapper.get('.ai-goal-progress').text()).toContain('第 2 / 4 步');
  });
  it('收起目标标签仅影响下一条消息，空输入时仍能用键盘暂停当前目标', async () => {
    const onStopSending = vi.fn(async () => {});
    const { wrapper, onGoalAction } = setup(true, { modelValue: '', onStopSending });
    await wrapper.get('.ai-goal-tag button').trigger('click');
    expect(wrapper.find('.ai-goal-tag').exists()).toBe(false);
    const stop = wrapper.getComponent(ChatInput).get('.send-message-icon');
    expect(stop.attributes('aria-label')).toBe('暂停目标');
    await stop.trigger('keydown', { key: 'Enter' });
    await flushPromises();
    expect(onGoalAction).toHaveBeenCalledExactlyOnceWith({ kind: 'pause', message: wrapper.props('messages')[1] });
    expect(onStopSending).not.toHaveBeenCalled();
    expect(wrapper.emitted('update:modelValue')).toBeUndefined();
  });
  it('目标执行中有输入可补充时，点击发送不会暂停目标', async () => {
    const { wrapper, onSendMessage, onGoalAction } = setup();
    const send = wrapper.getComponent(ChatInput).get('.send-message-icon');
    expect(send.attributes('aria-label')).toBe('发送');
    await send.trigger('click');
    await flushPromises();
    expect(onSendMessage).toHaveBeenCalledTimes(1);
    expect(onGoalAction).not.toHaveBeenCalled();
  });
  it('已暂停的目标只收起补充消息的占位，后续真实请求仍可显示加载', async () => {
    const supplement = { ...user, property: {}, content: '原文补充', messageId: 'u2', id: 'u2' };
    const { wrapper } = setup(true, {
      messages: [user, makeCard(true), supplement],
      modelValue: '',
      messageStatus: MessageStatus.Complete,
    });
    expect(wrapper.text()).toContain('原文补充');
    expect(wrapper.find('.ai-loading-message').exists()).toBe(false);
    await wrapper.setProps({ messageStatus: MessageStatus.Pending });
    expect(wrapper.find('.ai-loading-message').exists()).toBe(true);
    expect(wrapper.getComponent(ChatInput).get('.send-message-icon').attributes('aria-label')).toBe('停止');
  });
  it('暂停请求在途不重复派发，拒绝或者抛错不降级为普通停止', async () => {
    const onStopSending = vi.fn(async () => {});
    const { wrapper, onGoalAction } = setup(true, { modelValue: '', onStopSending, features: { sessionSteer: false } });
    const stop = wrapper.getComponent(ChatInput).get('.send-message-icon');
    const pending = Promise.withResolvers<boolean>();
    onGoalAction.mockReturnValueOnce(pending.promise);
    await stop.trigger('click');
    await wrapper.get('.ai-scroll-btn').trigger('click');
    await stop.trigger('click');
    expect(wrapper.emitted('stopStreaming')).toBeUndefined();
    expect(onGoalAction).toHaveBeenCalledTimes(1);
    pending.resolve(false);
    await flushPromises();
    onGoalAction.mockRejectedValueOnce(new Error('无法暂停'));
    await stop.trigger('click');
    await flushPromises();
    expect(onGoalAction).toHaveBeenCalledTimes(2);
    expect(onStopSending).not.toHaveBeenCalled();
    expect(wrapper.get('.ai-goal-text').text()).toBe('整理周报');
    expect(wrapper.find('[role="alertdialog"]').exists()).toBe(false);
  });
  it('普通任务的停止沿用 onStopSending，不会触发目标暂停', async () => {
    const onStopSending = vi.fn(async () => {});
    const ordinary = makeCard();
    ordinary.content.goal_content = '';
    const { wrapper, onGoalAction } = setup(true, { modelValue: '', messages: [user, ordinary], onStopSending });
    await wrapper.getComponent(ChatInput).get('.send-message-icon').trigger('click');
    expect(onStopSending).toHaveBeenCalledTimes(1);
    await wrapper.get('.ai-scroll-btn').trigger('click');
    expect(wrapper.emitted('stopStreaming')).toHaveLength(1);
    expect(onGoalAction).not.toHaveBeenCalled();
  });
  it('删除气泡跟随目标栏，不随步骤条和退出提示改变锚点', async () => {
    const { wrapper } = setup();
    await wrapper.get('.ai-goal-tag button').trigger('click');
    expect(wrapper.get('.ai-goal-note').text()).toContain('下次发送将退出目标模式');
    await wrapper.get('.ai-goal-delete').trigger('click');
    const dialog = wrapper.get('[role="alertdialog"]').element;
    const bar = wrapper.get('.ai-goal-bar').element;
    expect(bar.contains(dialog)).toBe(true);
    expect(bar.contains(wrapper.get('.ai-goal-progress').element)).toBe(false);
    const card = makeCard();
    card.content.tasks = [];
    await wrapper.setProps({ messages: [user, card] });
    expect(wrapper.find('.ai-goal-progress').exists()).toBe(false);
    expect(wrapper.get('.ai-goal-bar [role="alertdialog"]').element).toBe(dialog);
  });
  it('删除确认使用危险按钮，取消可用键盘操作并将焦点交还删除入口', async () => {
    const { wrapper, onGoalAction } = setup();
    const entry = wrapper.get<HTMLButtonElement>('.ai-goal-delete');
    entry.element.focus();
    await entry.trigger('click');
    const confirm = wrapper.get('[role="alertdialog"]');
    const remove = confirm.get('.ai-goal-primary');
    const cancel = confirm.get('.ai-goal-confirm-cancel');
    expect(remove.classes()).toContain('bk-button-danger');
    expect(cancel.classes()).not.toContain('bk-button-primary');
    expect(document.activeElement).toBe(cancel.element);
    await cancel.trigger('keydown', { key: 'Tab' });
    expect(document.activeElement).toBe(remove.element);
    await remove.trigger('keydown', { key: 'Escape' });
    await flushPromises();
    expect(wrapper.find('[role="alertdialog"]').exists()).toBe(false);
    expect(onGoalAction).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(entry.element);
  });
  it('切换时确认后才可清稿，取消后不发任何请求', async () => {
    const { wrapper, chooseGoal, onGoalAction, onSendMessage } = setup();
    expect(wrapper.find('.ai-goal-tag').exists()).toBe(true);
    await chooseGoal();
    const sent = wrapper.getComponent(ChatInput).vm.triggerSendMessage();
    await nextTick();
    expect(wrapper.text()).toContain('确认切换目标');
    expect(wrapper.get('[role="alertdialog"]').text()).toContain('中断');
    expect(wrapper.get('.ai-goal-confirm .ai-goal-primary').classes()).toContain('bk-button-primary');
    await wrapper.get('.ai-goal-confirm-cancel').trigger('click');
    expect(await sent).toBe(false);
    expect(onGoalAction).not.toHaveBeenCalled();
    expect(onSendMessage).not.toHaveBeenCalled();
    expect(wrapper.emitted('update:modelValue')).toBeUndefined();
  });
  it.each(['paused', 'failed'] as const)('切换 %s 目标时提示替换，不提示中断执行', async status => {
    const card = makeCard(true);
    card.content.goal_status = status;
    const { wrapper, chooseGoal, onGoalAction } = setup(true, {
      messages: [user, card],
      messageStatus: MessageStatus.Complete,
    });
    await chooseGoal();
    const sent = wrapper.getComponent(ChatInput).vm.triggerSendMessage();
    await nextTick();
    const dialog = wrapper.get('[role="alertdialog"]');
    expect(dialog.text()).toContain('替换');
    expect(dialog.text()).not.toMatch(/正在执行|中断/);
    await dialog.get('.ai-goal-primary').trigger('click');
    expect(await sent).toBe(true);
    expect(onGoalAction).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ kind: 'switch', message: card }));
  });
  it('暂停只在当前展示问询时显示待确认，保留第 2 步并禁用修改', async () => {
    const messages: Message[] = [{ ...user }, makeCard(true)];
    const { wrapper } = setup(true, { messages });
    expect(wrapper.find('.ai-goal-bar').exists()).toBe(true);
    expect(wrapper.get('.ai-goal-bar').text()).toContain('已暂停');
    const question: Message = {
      role: MessageRole.Interrupt,
      id: 'i1',
      messageId: 'i1',
      status: MessageStatus.Complete,
      content: {
        runId: 'r1',
        outcome: {
          type: 'interrupt',
          interrupts: [
            {
              id: 'q',
              toolCallId: 't',
              reason: InterruptReason.UserQuestion,
              metadata: { questions: [{ header: '确认', question: '是否继续' }] },
            },
          ],
        },
      },
    };
    await wrapper.setProps({ messages: [...messages, question] });
    expect(wrapper.get('.ai-goal-bar').text()).toContain('待确认');
    expect(wrapper.get('.ai-goal-progress').text()).toContain('第 2 / 4 步');
    expect(wrapper.get('.ai-goal-edit').attributes('disabled')).toBeDefined();
    expect(wrapper.find('.ai-user-question-card').exists()).toBe(true);
    expect(wrapper.find('.ai-message-process.is-enabled').exists()).toBe(false);
  });
  it('键盘可打开加号菜单，编辑区组合输入期间不保存', async () => {
    const { wrapper, onGoalAction } = setup();
    const add = wrapper.get('.ai-add-menu-btn');
    expect(add.attributes('tabindex')).toBe('0');
    await add.trigger('keydown', { key: 'Enter' });
    expect(wrapper.getComponent(InputMenu).props('visible')).toBe(true);
    expect(wrapper.find('.ai-activity-message-title').exists()).toBe(false);
    await wrapper.get('.ai-goal-edit').trigger('click');
    await wrapper
      .get('.ai-goal-editor textarea')
      .trigger('keydown', { key: 'Enter', ctrlKey: true, isComposing: true });
    expect(onGoalAction).not.toHaveBeenCalled();
  });
  it('保留指定的全屏挂载点并滚到长计划当前项，不滚动外部消息区', async () => {
    const root = document.createElement('section');
    const { wrapper } = setup(true, { commonTippyOptions: { appendTo: root } });
    const tip = wrapper.getComponent(GoalProgress).getComponent(Tippy);
    expect(tip.props('appendTo')).toBe(root);
    const button = wrapper.get<HTMLButtonElement>('.ai-goal-progress');
    button.element.focus();
    await nextTick();
    expect(button.attributes('aria-expanded')).toBe('true');
    const list = root.querySelector<HTMLOListElement>('.ai-goal-tasks')!;
    const selected = root.querySelector('[aria-current="step"]')!;
    expect(selected).toBeTruthy();
    Object.defineProperty(list, 'clientHeight', { value: 320 });
    Object.defineProperty(selected, 'offsetTop', { value: 500 });
    Object.defineProperty(selected, 'offsetHeight', { value: 20 });
    tip.vm.$emit('shown');
    await nextTick();
    expect(list.scrollTop).toBeGreaterThanOrEqual(200);
  });
  it('分享态保留正式消息与目标标记，不展示额外的目标卡片', () => {
    const { wrapper } = setup(true, {
      renderMode: RenderMode.Share,
      pendingSteers: [{ messageId: 'x', content: '临时' }],
    });
    expect(wrapper.find('.ai-goal-badge').exists()).toBe(true);
    expect(wrapper.find('.ai-goal-bar').exists()).toBe(false);
    expect(wrapper.text()).not.toContain('临时');
    expect(wrapper.find('.ai-goal-content').exists()).toBe(false);
  });
});

describe('引导回显与中断边界', () => {
  it('编辑回调只带原消息和完整正文，待处理和正式气泡分别读取各自的标记', async () => {
    const { wrapper, onGoalAction } = setup();
    const response = Promise.withResolvers<boolean>();
    onGoalAction.mockReturnValueOnce(response.promise);
    const content = '导出 PDF';
    await wrapper.get('.ai-goal-edit').trigger('click');
    await wrapper.get('.ai-goal-editor textarea').setValue(content);
    await wrapper.get('.ai-goal-editor .ai-goal-primary').trigger('click');
    expect(onGoalAction).toHaveBeenCalledExactlyOnceWith({
      kind: 'edit',
      message: wrapper.props('messages')[1],
      content,
    });
    const pendingSteers = [
      { messageId: 'ordinary', content },
      { messageId: 'edit', content, property: { goal_mode: true } },
    ];
    await wrapper.setProps({ pendingSteers });
    const rows = wrapper.findAll('.ai-user-message').slice(1);
    expect(rows[0].find('.ai-goal-badge').exists()).toBe(false);
    expect(rows[1].get('.ai-goal-badge').text()).toBe('目标');
    expect(rows[1].find('.ai-user-message-loading').exists()).toBe(true);
    response.resolve(true);
    await flushPromises();
    expect(wrapper.get('.ai-goal-text').text()).toBe('整理周报');
    await wrapper.setProps({ messages: [user, makeCard(), { ...user, id: 'u2', messageId: 'u2', content }] });
    expect(wrapper.findAll('.ai-user-message-loading')).toHaveLength(2);
    expect(wrapper.get('.ai-message-container').text()).toMatch(/导出 PDF.*请求中/);
    await wrapper.setProps({ pendingSteers: pendingSteers.slice(0, 1) });
    expect(wrapper.findAll('.ai-user-message-loading')).toHaveLength(1);
    expect(wrapper.findAll('.ai-user-message').at(-1)?.find('.ai-goal-badge').exists()).toBe(false);
    expect(wrapper.findAll('.ai-user-message .ai-goal-badge')).toHaveLength(2);
  });
  it('失败的目标编辑保留标记并显示重试，遵守输入框的禁用状态', async () => {
    const retry = vi.fn();
    const { wrapper } = setup(true, {
      pendingSteers: [
        { messageId: 'edit', content: '修改目标', property: { goal_mode: true }, retry },
        { messageId: 'cancel', content: '退出', property: { goal_mode: false } },
        { messageId: 'normal', content: '普通补充' },
      ],
    });
    const rows = wrapper.findAll('.ai-user-message').slice(1);
    expect(rows[0].get('.ai-goal-badge').text()).toBe('目标');
    expect(rows[0].find('.ai-user-message-loading').exists()).toBe(false);
    expect(wrapper.findAll('.ai-user-message-loading')).toHaveLength(2);
    expect(wrapper.findAll('.ai-user-message .ai-goal-badge')).toHaveLength(2);
    const button = () => wrapper.get('.ai-message-container button');
    expect(button().text()).toBe('重试');
    await wrapper.setProps({ messageStatus: MessageStatus.Disabled });
    expect(button().attributes('disabled')).toBeDefined();
    await button().trigger('click');
    expect(retry).not.toHaveBeenCalled();
    await wrapper.setProps({ messageStatus: MessageStatus.Complete });
    await button().trigger('click');
    expect(retry).toHaveBeenCalledTimes(1);
  });
  it('目标气泡禁用重试时仍可单独移除失败条目', async () => {
    const retry = vi.fn();
    const dismiss = vi.fn();
    const { wrapper } = setup(true, {
      features: { sessionSteer: false },
      pendingSteers: [{ messageId: 'failed', content: '改成周报', retry, dismiss }],
    });
    const actions = wrapper.findAll('.ai-goal-pending button');
    expect(actions.map(button => button.text())).toEqual(['重试', '移除']);
    expect(actions[0].attributes('disabled')).toBeDefined();
    await actions[1].trigger('click');
    expect(dismiss).toHaveBeenCalledOnce();
    expect(retry).not.toHaveBeenCalled();
  });
  it('只提供 dismiss 时目标气泡保持等待状态，仅可移除对应条目', async () => {
    const dismiss = vi.fn();
    const { wrapper } = setup(true, {
      pendingSteers: [
        { messageId: 'first', content: '第一条' },
        { messageId: 'second', content: '第二条', dismiss },
      ],
    });
    const pending = wrapper.get('.ai-goal-pending');
    expect(pending.findAll('.ai-user-message-loading')).toHaveLength(2);
    expect(pending.text()).not.toContain('发送失败');
    const actions = pending.findAll('button');
    expect(actions.map(button => button.text())).toEqual(['移除']);
    await actions[0].trigger('click');
    expect(dismiss).toHaveBeenCalledOnce();
  });
  it('目标执行中普通表单沿用指令事件，由使用方决定如何处理', async () => {
    const form = { ...shortcut, components: [{ type: 'input', name: '渠道', key: 'channel' }] };
    const { wrapper, onGoalAction } = setup(true, {
      selectedShortcut: form,
      shortcuts: [form],
      features: { sessionSteer: false },
    });
    expect(wrapper.getComponent(ShortcutRender).props('submitDisabled')).toBe(true);
    wrapper.getComponent(ShortcutRender).vm.$emit('submit', { channel: '门户' });
    expect(wrapper.emitted('shortcutSubmit')).toBeUndefined();
    await wrapper.setProps({ features: { sessionSteer: true } });
    wrapper.getComponent(ShortcutRender).vm.$emit('submit', { channel: '门户' });
    await flushPromises();
    expect(wrapper.emitted('shortcutSubmit')).toEqual([[{ channel: '门户' }]]);
    expect(onGoalAction).not.toHaveBeenCalled();
  });
});

describe('输入快照与提交门控', () => {
  const file = {
    id: 'files/a.pdf',
    outputId: 'files/a.pdf',
    filename: 'a.pdf',
    mimeType: 'application/pdf',
    type: MessageContentType.Binary,
    size: 128,
  };
  it('新建保留附件与标签，普通补充交给原发送回调', async () => {
    for (const active of [false, true]) {
      const { wrapper, chooseGoal, onGoalAction, onSendMessage } = setup(active, { defaultUploadFiles: [file] });
      if (!active) await chooseGoal();
      expect(await wrapper.getComponent(ChatInput).vm.triggerSendMessage()).toBe(true);
      const content = [file, { type: MessageContentType.Text, text: '新草稿' }];
      const docSchema = [[{ type: 'tag', data: { type: 'artifact', value: file.outputId } }]];
      if (active) {
        expect(onSendMessage.mock.calls[0]).toMatchObject([content, docSchema, undefined]);
        expect(onGoalAction).not.toHaveBeenCalled();
      } else {
        expect(onGoalAction.mock.calls[0][0]).toMatchObject({ kind: 'create', draft: { content, docSchema } });
      }
    }
  });
  it.each(['pending', 'error'])('附件 %s 时不能通过输入或直接快捷指令绕过', async status => {
    const { wrapper, chooseGoal, onGoalAction } = setup(false, { defaultUploadFiles: [{ ...file, status }] });
    await chooseGoal();
    expect(await wrapper.getComponent(ChatInput).vm.triggerSendMessage()).toBe(false);
    expect(await wrapper.vm.submitShortcut(shortcut)).toBe(false);
    expect(onGoalAction).not.toHaveBeenCalled();
  });
  it('直接提交由接入方调用，保留所选模型、引用和无关草稿', async () => {
    const { wrapper, chooseGoal, onGoalAction } = setup(false, {
      messageStatus: MessageStatus.Streaming,
      features: { sessionSteer: false },
      cite: '本周发版',
      selectedModel: 'hy3',
      reasoningEffort: 'low',
    });
    await chooseGoal();
    expect(await wrapper.vm.submitShortcut(shortcut)).toBe(true);
    expect(onGoalAction.mock.calls[0][0]).toMatchObject({
      kind: 'create',
      draft: {
        entry: 'shortcut',
        shortcut,
        cite: '本周发版',
        model: 'hy3',
        reasoningEffort: 'low',
      },
    });
    expect(wrapper.emitted('update:modelValue')).toBeUndefined();
  });
  it('普通流问询到达时，已选新目标的草稿不能当作问询答复或直接提交', async () => {
    const { wrapper, chooseGoal, onGoalAction, onSendMessage } = setup(false);
    await chooseGoal();
    const question: Message = {
      role: MessageRole.Interrupt,
      id: 'i',
      messageId: 'i',
      status: MessageStatus.Complete,
      content: {
        runId: 'r1',
        outcome: {
          type: 'interrupt',
          interrupts: [
            {
              id: 'q',
              toolCallId: 't',
              reason: InterruptReason.UserQuestion,
              metadata: { questions: [{ header: '确认', question: '继续吗' }] },
            },
          ],
        },
      },
    };
    await wrapper.setProps({ messages: [user, question] });
    expect(await wrapper.vm.submitShortcut(shortcut)).toBe(false);
    expect(await wrapper.getComponent(ChatInput).vm.triggerSendMessage()).toBe(false);
    expect(onSendMessage).not.toHaveBeenCalled();
    expect(onGoalAction).not.toHaveBeenCalled();
  });
  it('提交过程中增加待上传文件，成功回执不能清掉新附件', async () => {
    const { wrapper, chooseGoal, onGoalAction } = setup(false, {
      features: { fileUpload: true, sessionSteer: true },
      onUpload: () => new Promise(() => {}),
    });
    await chooseGoal();
    const input = wrapper.getComponent(ChatInput);
    const response = Promise.withResolvers<boolean>();
    onGoalAction.mockReturnValueOnce(response.promise);
    const sent = input.vm.triggerSendMessage();
    input
      .getComponent({ name: 'AiSlashInput' })
      .vm.$emit('upload', [new File(['file'], 'new.pdf', { type: 'application/pdf' })]);
    await nextTick();
    expect(input.vm.getUploadFiles()).toHaveLength(1);
    response.resolve(true);
    expect(await sent).toBe(true);
    expect(input.vm.getUploadFiles()).toHaveLength(1);
  });
});
