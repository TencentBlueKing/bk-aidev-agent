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

import { defineComponent, h, nextTick } from 'vue';

import { type VueWrapper, flushPromises, mount } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { InterruptReason, MessageContentType, MessageRole, MessageStatus } from '../../../ag-ui/types';
import { LOADING_MESSAGE_ID, RenderMode } from '../../../common';
import { MessageToolsStatus } from '../../../types/tool';
import { getVisibleMessageGroups } from './get-visible-message-groups';
import MessageContainer from './message-container.vue';

import type { AssistantMessage, Message, ToolMessage, UserMessage } from '../../../ag-ui/types';

// 定位器点击会关闭自动贴底，提升到模块级以便断言
const autoScrollEnabled = vi.hoisted(() => ({ value: true }));

// Mock composables
vi.mock('../../../composables', () => ({
  useClipboard: () => ({
    copy: vi.fn(),
  }),
  useContainerScrollProvider: () => ({
    autoScrollEnabled,
    isScrollBottom: { value: true },
    jumpToBottom: vi.fn(),
    toScrollBottom: vi.fn(),
    scrollBottomHeight: { value: 0 },
    toScrollTop: vi.fn(),
    debouncedShowScrollBottomBtn: { value: false },
  }),
}));

// Mock bkui-vue Checkbox
vi.mock('bkui-vue', () => ({
  Checkbox: defineComponent({
    name: 'Checkbox',
    props: {
      modelValue: Boolean,
    },
    emits: ['update:modelValue'],
    setup(props, { emit }) {
      return () =>
        h('label', { class: 'mock-checkbox' }, [
          h('input', {
            type: 'checkbox',
            checked: props.modelValue,
            onChange: (e: Event) => {
              const checked = (e.target as HTMLInputElement).checked;
              emit('update:modelValue', checked);
            },
          }),
        ]);
    },
  }),
}));

// Mock i18n
vi.mock('../../../lang/lang', () => ({
  t: (key: string) => key,
}));

// Mock child components
vi.mock('../message-render/message-render.vue', () => ({
  default: defineComponent({
    name: 'MessageRender',
    props: {
      message: { type: Object, default: null },
      messageTools: { type: Array, default: undefined },
      messageToolsStatus: { type: String, default: undefined },
      onAction: { type: Function, default: null },
      tippyOptions: { type: Object, default: undefined },
    },
    setup(props, { slots }) {
      return () =>
        h(
          'div',
          {
            class: 'mock-message-render',
            'data-role': props.message?.role,
            'data-message-id': props.message?.messageId,
            'data-message-tools-status': props.messageToolsStatus,
            'data-has-tippy-options': props.tippyOptions !== undefined ? 'true' : undefined,
            'data-user-tools-json': JSON.stringify(props.messageTools ?? []),
          },
          [props.message?.content, slots.codeHeader?.({ language: 'ts', token: [] })],
        );
    },
  }),
}));

vi.mock('../../message-tools/message-tools.vue', () => ({
  default: defineComponent({
    name: 'MessageTools',
    props: {
      messageToolsStatus: { type: String, default: undefined },
      messageTools: { type: Array, default: undefined },
      updateTools: { type: Array, default: undefined },
      onAction: { type: Function, default: null },
      tippyOptions: { type: Object, default: undefined },
    },
    emits: ['feedback', 'loadingChange'],
    // 保留 append 插槽渲染，便于断言消息组时间
    setup(props, { slots }) {
      return () =>
        h(
          'div',
          {
            class: 'mock-message-tools',
            'data-message-tools-status': props.messageToolsStatus,
            'data-has-tippy-options': props.tippyOptions !== undefined ? 'true' : undefined,
            'data-tools-count': props.messageTools?.length,
            'data-update-tools-count': props.updateTools?.length,
            // 序列化工具明细，便于单测断言合并/覆盖/隐藏结果
            'data-tools-json': JSON.stringify(props.messageTools ?? []),
            'data-update-tools-json': JSON.stringify(props.updateTools ?? []),
          },
          ['Message Tools', slots.append?.()],
        );
    },
  }),
}));

vi.mock('../../ai-buttons/scroll-btn/scroll-btn.vue', () => ({
  default: defineComponent({
    name: 'ScrollBtn',
    props: {
      title: { type: String, default: '' },
      loading: { type: Boolean, default: false },
    },
    emits: ['click'],
    setup(props, { emit, slots }) {
      return () =>
        h(
          'button',
          {
            class: 'mock-scroll-btn',
            'data-loading': props.loading ? 'true' : undefined,
            onClick: () => emit('click'),
          },
          [props.title, slots.icon?.()],
        );
    },
  }),
}));

vi.mock('../../../icons', () => ({
  ArrowDownIcon: defineComponent({
    name: 'ArrowDownIcon',
    setup() {
      return () => h('span', { class: 'mock-arrow-down-icon' });
    },
  }),
  CloseCircleIcon: defineComponent({
    name: 'CloseCircleIcon',
    setup() {
      return () => h('span', { class: 'mock-close-circle-icon' });
    },
  }),
  ChevronRightIcon: defineComponent({
    name: 'ChevronRightIcon',
    setup() {
      return () => h('span', { class: 'ai-chevron-right-icon' });
    },
  }),
}));

// Helper function to create test messages
const createUserMessage = (id: string, content: string, messageId = 1): UserMessage => ({
  id,
  content,
  messageId,
  role: MessageRole.User,
  status: MessageStatus.Complete,
});

const createAssistantMessage = (
  id: string,
  content: string,
  messageId = 2,
  property?: AssistantMessage['property'],
): AssistantMessage => ({
  id,
  content,
  messageId,
  role: MessageRole.Assistant,
  status: MessageStatus.Complete,
  ...(property ? { property } : {}),
});

const createToolMessage = (
  id: string,
  content: string,
  toolCallId: string,
  messageId = 3,
): Omit<ToolMessage, 'duration'> & { duration?: number } => ({
  id,
  content,
  messageId,
  role: MessageRole.Tool,
  status: MessageStatus.Complete,
  toolCallId,
  duration: 100,
});

type MessageGroup = {
  checked: boolean;
  isHover: boolean;
  messages: Message[];
  pause?: boolean;
  startTime?: number;
  type: string;
  uid: string;
};

const buildGroups = (messages: Message[]): MessageGroup[] => {
  const groups: MessageGroup[] = [];

  for (const msg of messages) {
    if (msg.role === MessageRole.User) {
      groups.push({
        uid: `group-${msg.id}`,
        messages: [msg],
        type: MessageRole.User,
        isHover: false,
        checked: false,
      });
    } else if (msg.role === MessageRole.Assistant) {
      const lastGroup = groups[groups.length - 1];
      if (lastGroup?.type === MessageRole.Assistant) {
        lastGroup.messages.push(msg);
      } else {
        groups.push({
          uid: `group-${msg.id}`,
          messages: [msg],
          type: MessageRole.Assistant,
          isHover: false,
          checked: false,
          pause: (msg as Record<string, unknown> & { property?: { extra?: { pause?: boolean } } }).property?.extra
            ?.pause,
        });
      }
    } else if (msg.role === MessageRole.Tool) {
      const lastGroup = groups[groups.length - 1];
      if (lastGroup?.type === MessageRole.Assistant) {
        lastGroup.messages.push(msg);
      }
    }
  }

  // 模拟仍会在末条 User 后追加占位的旧版宿主。
  const lastMsg = messages[messages.length - 1];
  if (lastMsg?.role === MessageRole.User) {
    groups.push({
      uid: 'loading-group',
      messages: [
        {
          id: LOADING_MESSAGE_ID,
          content: '',
          role: MessageRole.Loading,
          status: MessageStatus.Pending,
          messageId: -1,
        } as unknown as Message,
      ],
      type: MessageRole.Loading,
      isHover: false,
      checked: false,
    });
  }

  return groups;
};

describe('MessageContainer', () => {
  let wrapper: VueWrapper;

  const defaultProps = {
    messages: [] as Message[],
    messageGroups: [] as MessageGroup[],
    messageStatus: MessageStatus.Complete,
    enableSelection: false,
  };

  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    wrapper?.unmount();
  });

  describe('渲染测试', () => {
    it('应该正确渲染空消息列表', () => {
      wrapper = mount(MessageContainer, {
        props: defaultProps,
      });

      expect(wrapper.find('.ai-message-container').exists()).toBe(true);
      expect(wrapper.findAll('.message-group').length).toBe(0);
    });

    it('已结束时仅渲染单个用户消息，忽略宿主遗留的占位', async () => {
      const messages = [createUserMessage('1', 'Hello')];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      const messageGroups = wrapper.findAll('.message-group');
      expect(messageGroups.length).toBe(1);
      expect(wrapper.find('.mock-message-render').exists()).toBe(true);
    });

    it('应该正确渲染单个助手消息', async () => {
      const messages = [createAssistantMessage('1', 'Hi there!')];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      const messageGroups = wrapper.findAll('.message-group');
      expect(messageGroups.length).toBe(1);
      expect(wrapper.find('.mock-message-tools').exists()).toBe(true);
    });

    it('应该正确渲染多条混合消息', async () => {
      const messages: Message[] = [
        createUserMessage('1', 'Hello', 1),
        createAssistantMessage('2', 'Hi!', 2),
        createUserMessage('3', 'How are you?', 3),
        createAssistantMessage('4', 'I am fine!', 4),
      ];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      const messageGroups = wrapper.findAll('.message-group');
      expect(messageGroups.length).toBe(4);
    });
  });

  describe('问答轮次与提问吸附', () => {
    const roundMessages: Message[] = [
      createUserMessage('1', 'Q1', 1),
      createAssistantMessage('2', 'A1', 2),
      createUserMessage('3', 'Q2', 3),
      createAssistantMessage('4', 'A2', 4),
    ];

    it('每个用户提问应开启一个轮次 wrapper，回答组归入同一轮', async () => {
      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages: roundMessages, messageGroups: buildGroups(roundMessages) },
      });
      await nextTick();

      const turns = wrapper.findAll('.ai-message-turn');
      expect(turns.length).toBe(2);
      expect(turns[0].findAll('.message-group').map(group => group.attributes('data-message-group-id'))).toEqual([
        'group-1',
        'group-2',
      ]);
      expect(turns[1].findAll('.message-group').map(group => group.attributes('data-message-group-id'))).toEqual([
        'group-3',
        'group-4',
      ]);
    });

    it('聊天态下用户提问组应吸附，回答组不吸附', async () => {
      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages: roundMessages, messageGroups: buildGroups(roundMessages) },
      });
      await nextTick();

      expect(wrapper.find('[data-message-group-id="group-1"]').classes()).toContain('is-sticky');
      expect(wrapper.find('[data-message-group-id="group-2"]').classes()).not.toContain('is-sticky');
      // 未贴顶时不应出现吸附阴影态
      expect(wrapper.find('[data-message-group-id="group-1"]').classes()).not.toContain('is-stuck');
    });

    it('多选态与分享态下用户提问组不吸附', async () => {
      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages: roundMessages,
          messageGroups: buildGroups(roundMessages),
          enableSelection: true,
        },
      });
      await nextTick();
      expect(wrapper.find('[data-message-group-id="group-1"]').classes()).not.toContain('is-sticky');

      await wrapper.setProps({ enableSelection: false, renderMode: RenderMode.Share });
      expect(wrapper.find('[data-message-group-id="group-1"]').classes()).not.toContain('is-sticky');
    });

    it('没有前置提问的消息组也应包在轮次 wrapper 中', async () => {
      const messages = [createAssistantMessage('1', 'Hi there!')];
      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });
      await nextTick();

      expect(wrapper.findAll('.ai-message-turn').length).toBe(1);
      expect(wrapper.find('.ai-message-turn .message-group').exists()).toBe(true);
    });
  });

  describe('分叉点分隔线', () => {
    const forkInfo = { source_session_code: 'source', source_content_id: 2, last_copied_content_id: 2 };
    const infoMessage = {
      id: '5',
      messageId: 5,
      content: '其他会话中继续',
      role: MessageRole.Info,
      status: MessageStatus.Complete,
      property: { fork_info: forkInfo },
    } as unknown as Message;
    const buildForkGroups = (): MessageGroup[] => [
      ...buildGroups([createUserMessage('1', 'Q1', 1), createAssistantMessage('2', 'A1', 2)]),
      { uid: 'group-info', messages: [infoMessage], type: MessageRole.Info, isHover: false, checked: false },
    ];

    it('Info 消息组不显示消息工具与多选框', async () => {
      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages: [infoMessage], messageGroups: buildForkGroups(), enableSelection: true },
      });
      await nextTick();

      const infoGroup = wrapper.find('[data-message-group-id="group-info"]');
      expect(infoGroup.find('.mock-checkbox').exists()).toBe(false);
      expect(infoGroup.find('.mock-message-tools').exists()).toBe(false);
      expect(infoGroup.find('.message-group-messages').attributes('style')).toContain('width: 100%');
    });

    it('默认插槽的 onForkSourceClick 应带上当前消息回调 onForkSourceClick', async () => {
      const onForkSourceClick = vi.fn();
      let slotProps: undefined | { onForkSourceClick?: (info: typeof forkInfo) => void };
      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages: [infoMessage], messageGroups: buildForkGroups(), onForkSourceClick },
        slots: {
          default: (props: { message: Message; onForkSourceClick?: (info: typeof forkInfo) => void }) => {
            if (props.message.role === MessageRole.Info) {
              slotProps = props;
            }
            return h('div');
          },
        },
      });
      await nextTick();

      slotProps?.onForkSourceClick?.(forkInfo);
      expect(onForkSourceClick).toHaveBeenCalledWith(forkInfo, infoMessage);
    });

    it('未传入回调或处于分享态时不向消息透传 onForkSourceClick', async () => {
      let slotProps: undefined | { onForkSourceClick?: (info: typeof forkInfo) => void };
      const captureInfoSlot = (props: { message: Message; onForkSourceClick?: (info: typeof forkInfo) => void }) => {
        if (props.message.role === MessageRole.Info) {
          slotProps = props;
        }
        return h('div');
      };

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages: [infoMessage], messageGroups: buildForkGroups() },
        slots: { default: captureInfoSlot },
      });
      await nextTick();
      expect(slotProps?.onForkSourceClick).toBeUndefined();

      slotProps = undefined;
      await wrapper.setProps({
        onForkSourceClick: vi.fn(),
        renderMode: RenderMode.Share,
      });
      await nextTick();
      expect(slotProps?.onForkSourceClick).toBeUndefined();
    });
  });

  describe('消息定位', () => {
    const roundMessages: Message[] = [
      createUserMessage('1', 'Q1', 1),
      createAssistantMessage('2', 'A1', 2),
      createUserMessage('3', 'Q2', 3),
      createAssistantMessage('4', 'A2', 4),
    ];

    const locate = (target: VueWrapper, uid: string) => {
      (target.vm as unknown as { locate: (id: string) => void }).locate(uid);
    };

    it('不在消息容器内渲染定位器', async () => {
      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages: roundMessages, messageGroups: buildGroups(roundMessages) },
      });
      await nextTick();

      expect(wrapper.find('.ai-message-minimap').exists()).toBe(false);
      expect(wrapper.find('.ai-message-layout').exists()).toBe(false);
    });

    it('定位应只滚动消息容器到对应提问组，并暂停自动贴底', async () => {
      autoScrollEnabled.value = true;
      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages: roundMessages, messageGroups: buildGroups(roundMessages) },
      });
      await nextTick();

      const container = wrapper.find('.ai-message-container').element as HTMLElement;
      const scrollTo = vi.fn();
      container.scrollTo = scrollTo as unknown as HTMLElement['scrollTo'];
      const target = wrapper.find('[data-message-group-id="group-3"]').element as HTMLElement;
      // 提问组吸附时自身 offsetTop 不可靠，应取所在轮次 wrapper 的位置
      Object.defineProperty(target, 'offsetTop', { configurable: true, value: 999 });
      Object.defineProperty(target.parentElement as HTMLElement, 'offsetTop', { configurable: true, value: 120 });

      locate(wrapper, 'group-3');
      await nextTick();

      expect(scrollTo).toHaveBeenCalledWith({ top: 120, behavior: 'smooth' });
      expect(autoScrollEnabled.value).toBe(false);
    });

    it('定位非吸附的消息组时使用消息组自身位置', async () => {
      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages: roundMessages, messageGroups: buildGroups(roundMessages) },
      });
      await nextTick();

      const container = wrapper.find('.ai-message-container').element as HTMLElement;
      const scrollTo = vi.fn();
      container.scrollTo = scrollTo as unknown as HTMLElement['scrollTo'];
      const target = wrapper.find('[data-message-group-id="group-4"]').element as HTMLElement;
      Object.defineProperty(target, 'offsetTop', { configurable: true, value: 260 });

      locate(wrapper, 'group-4');
      await nextTick();

      expect(scrollTo).toHaveBeenCalledWith({ top: 260, behavior: 'smooth' });
    });

    it('找不到对应消息组时不滚动', async () => {
      autoScrollEnabled.value = true;
      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages: roundMessages, messageGroups: buildGroups(roundMessages) },
      });
      await nextTick();

      const container = wrapper.find('.ai-message-container').element as HTMLElement;
      const scrollTo = vi.fn();
      container.scrollTo = scrollTo as unknown as HTMLElement['scrollTo'];

      locate(wrapper, 'missing');
      await nextTick();

      expect(scrollTo).not.toHaveBeenCalled();
      expect(autoScrollEnabled.value).toBe(true);
    });
  });

  describe('DOM 标识测试', () => {
    it('消息组根节点应该输出 data-message-group-id', async () => {
      const messages = [createAssistantMessage('1', 'Hi there!')];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      expect(wrapper.find('.message-group').attributes('data-message-group-id')).toBe('group-1');
    });

    it('每条消息都应该被带 data-message-id 的容器包裹', async () => {
      // 生成中不折叠，两条消息都会留在 DOM 里
      const messages: Message[] = [
        createAssistantMessage('1', 'Message 1', 1),
        createAssistantMessage('2', 'Message 2', 2),
      ];

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups: buildGroups(messages),
          messageStatus: MessageStatus.Streaming,
        },
      });

      await nextTick();

      const messageItems = wrapper.findAll('.ai-message-item');
      expect(messageItems.length).toBe(2);
      expect(messageItems.map(item => item.attributes('data-message-id'))).toEqual(['1', '2']);
      expect(messageItems[0].find('.mock-message-render').exists()).toBe(true);
    });

    it('消息缺少 id 时应该回退到 uid', async () => {
      const message = { ...createAssistantMessage('', 'Streaming...'), uid: 'temp-uid-1' } as Message;

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages: [message],
          messageGroups: [
            { uid: 'group-temp', messages: [message], type: MessageRole.Assistant, isHover: false, checked: false },
          ],
        },
      });

      await nextTick();

      expect(wrapper.find('.ai-message-item').attributes('data-message-id')).toBe('temp-uid-1');
    });

    it('自定义 default slot 渲染的消息同样带 data-message-id', async () => {
      const messages = [createAssistantMessage('1', 'Hi there!')];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
        slots: {
          default: '<div class="custom-message">custom</div>',
        },
      });

      await nextTick();

      const messageItem = wrapper.find('.ai-message-item');
      expect(messageItem.attributes('data-message-id')).toBe('1');
      expect(messageItem.find('.custom-message').exists()).toBe(true);
      expect(wrapper.find('.mock-message-render').exists()).toBe(false);
    });
  });

  describe('消息分组测试', () => {
    it('应该将连续的助手消息分组在一起', async () => {
      const messages: Message[] = [
        createAssistantMessage('1', 'Message 1', 1),
        createAssistantMessage('2', 'Message 2', 2),
        createAssistantMessage('3', 'Message 3', 3),
      ];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      // 连续的助手消息应该分组在一起
      const messageGroups = wrapper.findAll('.message-group');
      expect(messageGroups.length).toBe(1);

      // 应该只有一个 message-tools（因为只有一个助手消息组）
      expect(wrapper.findAll('.mock-message-tools').length).toBe(1);
    });

    it('已结束时保留连续的用户消息，不显示 Loading 组', async () => {
      const messages: Message[] = [createUserMessage('1', 'User 1', 1), createUserMessage('2', 'User 2', 2)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      const messageGroups = wrapper.findAll('.message-group');
      expect(messageGroups.length).toBe(2);

      expect(wrapper.findAll('.mock-message-tools').length).toBe(0);
    });

    it('应该正确处理交替的用户和助手消息', async () => {
      const messages: Message[] = [
        createUserMessage('1', 'Q1', 1),
        createAssistantMessage('2', 'A1', 2),
        createUserMessage('3', 'Q2', 3),
        createAssistantMessage('4', 'A2', 4),
      ];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      const messageGroups = wrapper.findAll('.message-group');
      expect(messageGroups.length).toBe(4);

      // 只有助手消息组有 message-tools
      expect(wrapper.findAll('.mock-message-tools').length).toBe(2);
    });
  });

  describe('滚动按钮测试', () => {
    it('关闭停止生成时保留生成状态，不展示消息区停止入口', () => {
      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messageStatus: MessageStatus.Streaming, features: { stopGeneration: false } },
      });
      expect(wrapper.find('.mock-close-circle-icon').exists()).toBe(false);
    });

    it('流式状态时应该显示停止生成按钮', async () => {
      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messageStatus: MessageStatus.Streaming,
        },
      });

      await nextTick();

      const scrollBtns = wrapper.findAll('.mock-scroll-btn');
      const stopBtn = scrollBtns.find(btn => btn.text().includes('停止生成'));
      expect(stopBtn?.isVisible()).toBe(true);
    });

    it('Fetching 状态时应该显示停止生成按钮', async () => {
      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messageStatus: MessageStatus.Fetching,
        },
      });

      await nextTick();

      const scrollBtns = wrapper.findAll('.mock-scroll-btn');
      const stopBtn = scrollBtns.find(btn => btn.text().includes('停止生成'));
      expect(stopBtn?.isVisible()).toBe(true);
      expect(stopBtn?.attributes('data-loading')).toBeUndefined();
    });

    it('Pending 状态时应该显示停止生成按钮', async () => {
      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messageStatus: MessageStatus.Pending,
        },
      });

      await nextTick();

      const scrollBtns = wrapper.findAll('.mock-scroll-btn');
      const stopBtn = scrollBtns.find(btn => btn.text().includes('停止生成'));
      expect(stopBtn?.isVisible()).toBe(true);
    });

    it('StopLoading 状态时应该显示停止按钮且 loading 为 true', async () => {
      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messageStatus: MessageStatus.StopLoading,
        },
      });

      await nextTick();

      const scrollBtns = wrapper.findAll('.mock-scroll-btn');
      const stopBtn = scrollBtns.find(btn => btn.text().includes('正在停止'));
      expect(stopBtn?.isVisible()).toBe(true);
      expect(stopBtn?.attributes('data-loading')).toBe('true');
    });

    it('Complete 状态时不应该显示停止按钮', async () => {
      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messageStatus: MessageStatus.Complete,
        },
      });

      await nextTick();

      const scrollBtns = wrapper.findAll('.mock-scroll-btn');
      const stopBtn = scrollBtns.find(btn => btn.text().includes('停止生成'));
      expect(stopBtn).toBeTruthy();
      expect((stopBtn?.element as HTMLElement).style.display).toBe('none');
    });

    it('点击停止生成按钮应该触发 stopStreaming 事件', async () => {
      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messageStatus: MessageStatus.Streaming,
        },
      });

      await nextTick();

      const scrollBtns = wrapper.findAll('.mock-scroll-btn');
      const stopBtn = scrollBtns.find(btn => btn.text().includes('停止生成'));

      await stopBtn?.trigger('click');

      expect(wrapper.emitted('stopStreaming')).toBeTruthy();
      expect(wrapper.emitted('stopStreaming')?.length).toBe(1);
    });
  });

  describe('鼠标悬停测试', () => {
    const getToolsVisibility = (w: VueWrapper) =>
      (w.find('.mock-message-tools').element as HTMLElement).style.visibility;

    it('鼠标进入消息组时 MessageTools visibility 应为 visible', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      const messageGroup = wrapper.find('.message-group');
      await messageGroup.trigger('mouseenter');

      expect(wrapper.find('.mock-message-tools').exists()).toBe(true);
      expect(getToolsVisibility(wrapper)).toBe('visible');
    });

    it('鼠标离开消息组时 MessageTools visibility 应为 hidden', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      const messageGroup = wrapper.find('.message-group');
      await messageGroup.trigger('mouseenter');
      await messageGroup.trigger('mouseleave');

      expect(getToolsVisibility(wrapper)).toBe('hidden');
    });

    it('初始状态 MessageTools visibility 应为 hidden', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      expect(wrapper.find('.mock-message-tools').exists()).toBe(true);
      expect(getToolsVisibility(wrapper)).toBe('hidden');
    });

    it('鼠标移入 ai-user-feedback 时 isHover 应保持 true', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      const messageGroup = wrapper.find('.message-group');
      await messageGroup.trigger('mouseenter');

      const feedbackEl = document.createElement('div');
      feedbackEl.classList.add('ai-user-feedback');
      const mouseleaveEvent = new MouseEvent('mouseleave', {
        relatedTarget: feedbackEl,
      });
      messageGroup.element.dispatchEvent(mouseleaveEvent);
      await nextTick();

      expect(getToolsVisibility(wrapper)).toBe('visible');
    });

    it('MessageTools 触发 loadingChange(true) 后鼠标移出仍应保持 visible，结束后恢复 hidden', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      const messageGroup = wrapper.find('.message-group');
      const toolsComp = wrapper.findComponent({ name: 'MessageTools' });

      await messageGroup.trigger('mouseenter');
      toolsComp.vm.$emit('loadingChange', true);
      await messageGroup.trigger('mouseleave');
      await nextTick();

      expect(getToolsVisibility(wrapper)).toBe('visible');

      toolsComp.vm.$emit('loadingChange', false);
      await nextTick();

      expect(getToolsVisibility(wrapper)).toBe('hidden');
    });

    it('handleUserAction 应透传返回 onUserAction 的 Promise', async () => {
      const userMessage: Message = createUserMessage('u1', '你好', 1);
      const assistantMessage: Message = createAssistantMessage('a1', '收到', 2);
      const pending = Promise.resolve(['ok']);
      const onUserAction = vi.fn(() => pending);
      let capturedOnAction: ((tool: { id: string }) => unknown) | undefined;

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages: [userMessage, assistantMessage],
          messageGroups: buildGroups([userMessage, assistantMessage]),
          onUserAction,
        },
        slots: {
          default: (slotProps: { message: Message; onAction?: (tool: { id: string }) => unknown }) => {
            if (slotProps.message.role === MessageRole.User) {
              capturedOnAction = slotProps.onAction;
            }
            return h('div', { class: 'slot-user' });
          },
        },
      });

      const ret = capturedOnAction?.({ id: 'delete' });
      expect(onUserAction).toHaveBeenCalledWith({ id: 'delete' }, userMessage);
      expect(ret).toBe(pending);
    });

    it('消息组最后一条为 Interrupt 时 mouseenter 不应显示 MessageTools', async () => {
      const interruptMessage: Message = {
        id: 'interrupt-1',
        content: {
          outcome: {
            type: 'interrupt',
            interrupts: [],
          },
        },
        messageId: 2,
        role: MessageRole.Interrupt,
        status: MessageStatus.Complete,
      };
      const messageGroups: MessageGroup[] = [
        {
          uid: 'group-assistant-interrupt',
          messages: [createAssistantMessage('1', 'Hello', 1), interruptMessage],
          type: MessageRole.Assistant,
          isHover: false,
          checked: false,
        },
      ];

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages: messageGroups[0].messages,
          messageGroups,
        },
      });

      await nextTick();

      const messageGroup = wrapper.find('.message-group');
      await messageGroup.trigger('mouseenter');

      expect(wrapper.find('.mock-message-tools').exists()).toBe(true);
      expect(getToolsVisibility(wrapper)).toBe('hidden');
    });
  });

  describe('Slot 测试', () => {
    it('应该支持自定义消息渲染 slot', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
        slots: {
          default: ({ message }: { message: Message }) =>
            h('div', { class: 'custom-message' }, `Custom: ${message.content}`),
        },
      });

      await nextTick();

      expect(wrapper.find('.custom-message').exists()).toBe(true);
      expect(wrapper.find('.custom-message').text()).toBe('Custom: Hello');
    });

    it('应该支持 group 插槽自定义整组渲染', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];
      const messageGroups = buildGroups(messages);

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups },
        slots: {
          group: ({ group }: { group: MessageGroup }) =>
            h('div', { class: 'custom-group', 'data-uid': group.uid, 'data-type': group.type }, 'Custom Group'),
        },
      });

      await nextTick();

      expect(wrapper.find('.custom-group').exists()).toBe(true);
      expect(wrapper.find('.custom-group').attributes('data-uid')).toBe('group-1');
      expect(wrapper.find('.custom-group').attributes('data-type')).toBe(MessageRole.Assistant);
      expect(wrapper.find('.mock-message-render').exists()).toBe(false);
      expect(wrapper.find('.mock-message-tools').exists()).toBe(false);
    });

    it('group 插槽应接收完整的消息组数据', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1), createAssistantMessage('2', 'Hi!', 2)];
      const messageGroups = buildGroups(messages);

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups },
        slots: {
          group: ({ group }: { group: MessageGroup }) =>
            h('div', { class: 'custom-group', 'data-messages-count': group.messages.length }, group.type),
        },
      });

      await nextTick();

      const customGroups = wrapper.findAll('.custom-group');
      // 用户组 + 助手组（末条为助手消息时不追加 Loading 组）
      expect(customGroups.length).toBe(2);
      expect(customGroups[0].attributes('data-messages-count')).toBe('1');
      expect(customGroups[0].text()).toBe(MessageRole.User);
      expect(customGroups[1].attributes('data-messages-count')).toBe('1');
      expect(customGroups[1].text()).toBe(MessageRole.Assistant);
    });

    it('default slot 应带上用户消息工具回调，调用时触发对应 prop', async () => {
      const onUserAction = vi.fn();
      const onUserInputConfirm = vi.fn();
      const onUserShortcutConfirm = vi.fn();
      const onInterruptResume = vi.fn();
      const userMessageTools = [{ id: 'edit', name: '编辑' }];
      const tippyOptions = { placement: 'top' as const };
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];
      const docSchema = { type: 'doc', content: [] };
      const formModel = { field: 'value' };
      const tool = { id: 'edit' };
      const message = messages[0];
      const messageGroups = [
        {
          uid: 'group-1',
          messages: [message],
          type: MessageRole.User,
          isHover: false,
          checked: false,
        },
      ];

      type CapturedSlot = {
        message?: Message;
        messageTools?: Array<{ id?: string; name?: string }>;
        messageToolsStatus?: MessageToolsStatus;
        onAction?: (nextTool: { id: string }) => unknown;
        onInputConfirm?: (content: string, schema: { content: unknown[]; type: string }) => unknown;
        onInterruptResume?: typeof onInterruptResume;
        onShortcutConfirm?: (model: Record<string, unknown>) => unknown;
        tippyOptions?: { placement?: string };
      };
      let captured: CapturedSlot = {};

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups,
          messageToolsStatus: MessageToolsStatus.Disabled,
          messageToolsTippyOptions: tippyOptions,
          onInterruptResume,
          onUserAction,
          onUserInputConfirm,
          onUserShortcutConfirm,
          userMessageTools,
        },
        slots: {
          default: (slotProps: CapturedSlot) => {
            captured = slotProps;
            return h('div', { class: 'custom-message' }, 'Custom');
          },
        },
      });

      await nextTick();

      expect(captured.message).toMatchObject({ id: '1', content: 'Hello' });
      expect(captured.messageTools).toEqual(userMessageTools);
      expect(captured.messageToolsStatus).toBe(MessageToolsStatus.Disabled);
      expect(captured.tippyOptions).toEqual(tippyOptions);
      expect(captured.onInterruptResume).toBe(onInterruptResume);
      expect(captured.onAction).toEqual(expect.any(Function));
      expect(captured.onInputConfirm).toEqual(expect.any(Function));
      expect(captured.onShortcutConfirm).toEqual(expect.any(Function));

      await captured.onAction?.(tool);
      expect(onUserAction).toHaveBeenCalledWith(tool, messages[0]);

      await captured.onInputConfirm?.('edited', docSchema);
      expect(onUserInputConfirm).toHaveBeenCalledWith(messages[0], 'edited', docSchema);

      await captured.onShortcutConfirm?.(formModel);
      expect(onUserShortcutConfirm).toHaveBeenCalledWith(messages[0], formModel);
    });

    it('未自定义消息时，codeHeader 插槽应透传到默认 MessageRender', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hi', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
        slots: {
          codeHeader: ({ language }: { language: string }) => h('span', { class: 'custom-code-header' }, language),
        },
      });

      await nextTick();

      expect(wrapper.find('.mock-message-render').exists()).toBe(true);
      expect(wrapper.find('.custom-code-header').text()).toBe('ts');
    });
  });

  describe('Actions 测试', () => {
    it('引用只剥离助手正文的生成式 UI 围栏，其他操作仍能读取完整原文', () => {
      const block = '```generative_ui\n{}\n```';
      const content = ['结论', block, '说明'].join('\n');
      const messages = [
        createAssistantMessage('1', content, 1),
        createAssistantMessage('2', block, 2),
        createAssistantMessage('3', '```json\n{}\n```', 3),
      ];
      const cite = { id: 'cite', name: '引用' };
      const pending = Promise.resolve();
      const onAgentAction = vi.fn(() => pending);
      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), messageTools: [cite], onAgentAction },
      });
      const action = wrapper.getComponent({ name: 'MessageTools' }).props('onAction') as (tool: { id: string }) => unknown;
      expect(action(cite)).toBe(pending);
      expect(onAgentAction).toHaveBeenCalledWith(cite, [
        { ...messages[0], content: '结论\n说明' },
        { ...messages[1], content: '' },
        messages[2],
      ]);
      expect(messages[0].content).toBe(content);
      expect(messages[1].content).toBe(block);
      action({ id: 'fork' });
      expect(onAgentAction).toHaveBeenLastCalledWith({ id: 'fork' }, messages);
    });

    it('onAgentAction 应该被正确调用', async () => {
      const onAgentAction = vi.fn();
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), onAgentAction },
      });

      await nextTick();
      await flushPromises();

      // 验证 onAgentAction prop 被传递
      expect((wrapper.props() as Record<string, unknown>).onAgentAction).toBe(onAgentAction);
    });

    it('onUserAction 应该被正确调用', async () => {
      const onUserAction = vi.fn();
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), onUserAction },
      });

      await nextTick();
      await flushPromises();

      // 验证 onUserAction prop 被传递
      expect((wrapper.props() as Record<string, unknown>).onUserAction).toBe(onUserAction);
    });
  });

  describe('Tool Message 处理测试', () => {
    it('应该正确处理 Tool 消息与 AssistantMessage 的关联', async () => {
      const toolCallId = 'tool-call-1';
      const assistantMsg: AssistantMessage = {
        ...createAssistantMessage('1', 'Let me help you', 1),
        toolCalls: [
          {
            id: toolCallId,
            type: MessageContentType.Function,
            function: {
              name: 'search',
              arguments: '{}',
            },
          },
        ],
      };
      const messages: Message[] = [assistantMsg, createToolMessage('2', 'Tool result', toolCallId, 2) as ToolMessage];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      // Tool 消息应该被关联到对应的 AssistantMessage
      expect(wrapper.find('.ai-message-container').exists()).toBe(true);
    });

    it('Tool 消息错误时应该设置 AssistantMessage 状态为 Error', async () => {
      const toolCallId = 'tool-call-1';
      const assistantMsg: AssistantMessage = {
        ...createAssistantMessage('1', 'Let me help you', 1),
        toolCalls: [
          {
            id: toolCallId,
            type: MessageContentType.Function,
            function: {
              name: 'search',
              arguments: '{}',
            },
          },
        ],
      };
      const toolMsg = {
        ...(createToolMessage('2', 'Tool error', toolCallId, 2) as ToolMessage),
        error: 'Something went wrong',
      };
      const messages: Message[] = [assistantMsg, toolMsg];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      // 组件应该正确渲染
      expect(wrapper.find('.ai-message-container').exists()).toBe(true);
    });
  });

  describe('消息更新响应测试', () => {
    it('消息列表更新时应该重新渲染', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();
      expect(wrapper.findAll('.message-group').length).toBe(1);

      const updatedMessages: Message[] = [...messages, createAssistantMessage('2', 'Hi!', 2)];
      await wrapper.setProps({
        messages: updatedMessages,
        messageGroups: buildGroups(updatedMessages),
      });

      await nextTick();
      expect(wrapper.findAll('.message-group').length).toBe(2);
    });

    it('messageStatus 更新时应该响应变化', async () => {
      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messageStatus: MessageStatus.Complete,
        },
      });

      await nextTick();

      // 更新状态为 Streaming
      await wrapper.setProps({
        messageStatus: MessageStatus.Streaming,
      });

      await nextTick();

      // 停止生成按钮应该可见
      const scrollBtns = wrapper.findAll('.mock-scroll-btn');
      const stopBtn = scrollBtns.find(btn => btn.text().includes('停止生成'));
      expect(stopBtn?.exists()).toBe(true);
    });
  });

  describe('边界情况测试', () => {
    it('应该处理空内容的消息', async () => {
      const messages: Message[] = [createUserMessage('1', '', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      expect(wrapper.find('.ai-message-container').exists()).toBe(true);
      expect(wrapper.findAll('.message-group').length).toBe(1);
    });

    it('应该处理大量消息', async () => {
      const messages: Message[] = [];
      for (let i = 0; i < 100; i++) {
        messages.push(createUserMessage(`user-${i}`, `User message ${i}`, i * 2));
        messages.push(createAssistantMessage(`assistant-${i}`, `Assistant message ${i}`, i * 2 + 1));
      }

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      // 应该正确渲染所有消息组
      expect(wrapper.findAll('.message-group').length).toBe(200);
    });
  });

  describe('Loading 消息组测试', () => {
    it('连接结束未收到 RUN_FINISHED 时移除悬空的初始化进度，保留已经返回的失败文案', () => {
      const progress = {
        id: '',
        messageId: '',
        role: MessageRole.Activity,
        activityType: 'run.initialization',
        status: MessageStatus.Streaming,
        content: { threadId: 's1', runId: 'r1', operation: 'config_reload', status: 'started', message: '正在更新配置…' },
      } satisfies Message;
      const group = { type: MessageRole.Loading, messages: [progress], uid: 'init', checked: false, isHover: false };
      expect(getVisibleMessageGroups([group], RenderMode.Chat)).toEqual([group]);
      expect(getVisibleMessageGroups([group], RenderMode.Chat, MessageStatus.Streaming)).toEqual([group]);
      expect(getVisibleMessageGroups([group], RenderMode.Chat, MessageStatus.Complete)).toEqual([]);

      const failed: Message = {
        ...progress,
        status: MessageStatus.Error,
        content: { ...progress.content, status: 'failed', message: '更新配置失败' },
      };
      const failedGroup = { ...group, messages: [failed] };
      expect(getVisibleMessageGroups([failedGroup], RenderMode.Chat, MessageStatus.Complete)).toEqual([failedGroup]);
    });

    it('未传状态时兼容宿主的占位，明确结束后即使分组不变也应隐藏占位和停止按钮', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { messages, messageGroups: buildGroups(messages) },
      });

      const loading = () => wrapper.find(`.mock-message-render[data-role="${MessageRole.Loading}"]`).exists();
      const stopBtnDisplay = () =>
        wrapper.findAll<HTMLElement>('.mock-scroll-btn').find(btn => btn.text().includes('停止生成'))?.element.style.display;
      expect(loading()).toBe(true);
      await wrapper.setProps({ messageStatus: MessageStatus.Fetching });
      expect(loading()).toBe(true);
      expect(stopBtnDisplay()).toBe('');
      await wrapper.setProps({ messageStatus: MessageStatus.Complete });
      expect(loading()).toBe(false);
      expect(stopBtnDisplay()).toBe('none');
    });

    it('renderMode 为 Share 时不应渲染 Loading 消息组', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups: buildGroups(messages),
          messageStatus: MessageStatus.Fetching,
          renderMode: RenderMode.Share,
        },
      });

      await nextTick();

      const messageRenders = wrapper.findAll('.mock-message-render');
      const loadingRender = messageRenders.find(r => r.attributes('data-role') === MessageRole.Loading);
      expect(loadingRender).toBeUndefined();
    });

    it('分享态 expose 的 visibleMessageGroups 不包含 Loading 组', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];
      const messageGroups = buildGroups(messages);

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups,
          messageStatus: MessageStatus.Fetching,
          renderMode: RenderMode.Share,
        },
      });
      await nextTick();

      const exposed = wrapper.vm as unknown as { visibleMessageGroups: Array<{ type: MessageRole }> };
      expect(messageGroups.some(group => group.type === MessageRole.Loading)).toBe(true);
      expect(exposed.visibleMessageGroups.some(group => group.type === MessageRole.Loading)).toBe(false);
    });

    it('最后一条消息是助手消息时不应该追加 Loading 消息组', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1), createAssistantMessage('2', 'Hi!', 2)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      const messageRenders = wrapper.findAll('.mock-message-render');
      const loadingRender = messageRenders.find(r => r.attributes('data-role') === MessageRole.Loading);
      expect(loadingRender).toBeUndefined();
    });

    it('空消息列表不应该追加 Loading 消息组', async () => {
      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages: [] },
      });

      await nextTick();

      expect(wrapper.findAll('.message-group').length).toBe(0);
    });
  });

  describe('多选功能测试', () => {
    it('enableSelection 为 true 时应该显示 Checkbox', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), enableSelection: true },
      });

      await nextTick();

      expect(wrapper.find('.mock-checkbox').exists()).toBe(true);
    });

    it('Loading 消息组不应该显示 Checkbox', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { messages, messageGroups: buildGroups(messages), messageStatus: MessageStatus.Fetching, enableSelection: true },
      });

      await nextTick();

      const messageGroups = wrapper.findAll('.message-group');
      expect(messageGroups.length).toBe(2);
      expect(wrapper.findAll('.mock-checkbox').length).toBe(1);
    });

    it('enableSelection 为 false 时应该隐藏 Checkbox', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), enableSelection: false },
      });

      await nextTick();

      expect(wrapper.find('.mock-checkbox').exists()).toBe(false);
    });

    it('enableSelection 默认应该为 false', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { messages, messageGroups: buildGroups(messages), messageStatus: MessageStatus.Complete },
      });

      await nextTick();

      expect(wrapper.find('.mock-checkbox').exists()).toBe(false);
    });

    it('选中用户消息组时应该同时选中下一个 Assistant 消息组', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1), createAssistantMessage('2', 'Hi!', 2)];

      let selectedUserMessages: Message[] = [];
      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups: buildGroups(messages),
          enableSelection: true,
          selectedUserMessages,
          'onUpdate:selectedUserMessages': (val: Message[]) => {
            selectedUserMessages = val;
          },
        },
      });

      await nextTick();

      // 找到第一个 Checkbox（用户消息组）并选中
      const checkboxInput = wrapper.find('.mock-checkbox input[type="checkbox"]');
      await checkboxInput.setValue(true);

      await nextTick();

      // 验证 selectedUserMessages 更新事件被触发
      const emittedEvents = wrapper.emitted('update:selectedUserMessages');
      expect(emittedEvents).toBeTruthy();

      const lastEmitted = emittedEvents?.[emittedEvents.length - 1]?.[0] as Message[];
      expect(lastEmitted.length).toBe(2);
      expect(lastEmitted.some(m => m.role === MessageRole.User)).toBe(true);
      expect(lastEmitted.some(m => m.role === MessageRole.Assistant)).toBe(true);
    });

    it('选中 Assistant 消息组时应该同时选中上一个用户消息组', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1), createAssistantMessage('2', 'Hi!', 2)];

      let selectedUserMessages: Message[] = [];
      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups: buildGroups(messages),
          enableSelection: true,
          selectedUserMessages,
          'onUpdate:selectedUserMessages': (val: Message[]) => {
            selectedUserMessages = val;
          },
        },
      });

      await nextTick();

      const checkboxInputs = wrapper.findAll('.mock-checkbox input[type="checkbox"]');
      expect(checkboxInputs.length).toBe(2);

      await checkboxInputs[1].setValue(true);

      await nextTick();

      const emittedEvents = wrapper.emitted('update:selectedUserMessages');
      expect(emittedEvents).toBeTruthy();

      const lastEmitted = emittedEvents?.[emittedEvents.length - 1]?.[0] as Message[];
      expect(lastEmitted.length).toBe(2);
      expect(lastEmitted.some(m => m.role === MessageRole.User)).toBe(true);
      expect(lastEmitted.some(m => m.role === MessageRole.Assistant)).toBe(true);
    });

    it('取消选中时应该同时取消关联消息组', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1), createAssistantMessage('2', 'Hi!', 2)];

      let selectedUserMessages: Message[] = [];
      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups: buildGroups(messages),
          enableSelection: true,
          selectedUserMessages,
          'onUpdate:selectedUserMessages': (val: Message[]) => {
            selectedUserMessages = val;
          },
        },
      });

      await nextTick();

      const checkboxInput = wrapper.find('.mock-checkbox input[type="checkbox"]');

      // 先选中
      await checkboxInput.setValue(true);
      await nextTick();

      // 再取消选中
      await checkboxInput.setValue(false);
      await nextTick();

      // 验证 selectedUserMessages 最后是空数组
      const emittedEvents = wrapper.emitted('update:selectedUserMessages');
      const lastEmitted = emittedEvents?.[emittedEvents.length - 1]?.[0] as Message[];
      expect(lastEmitted.length).toBe(0);
    });

    it('选中状态应该改变消息组背景色', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), enableSelection: true },
      });

      await nextTick();

      // 初始状态不设置内联背景（默认透明，且不覆盖吸附提问组的白底）
      const messageGroup = wrapper.find('.message-group');
      expect(messageGroup.attributes('style') ?? '').not.toContain('background');

      // 选中后背景色改变
      const checkboxInput = wrapper.find('.mock-checkbox input[type="checkbox"]');
      await checkboxInput.setValue(true);
      await nextTick();

      expect(messageGroup.attributes('style')).toContain('#f5f7fa');
    });

    it('enableSelection 为 true 时，非 Loading 消息组的 message-group-messages 宽度应为 calc(100% - 16px)', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), enableSelection: true },
      });

      await nextTick();

      // 第一个消息组（User 消息）有 Checkbox，宽度应缩减
      const messageGroupMessages = wrapper.findAll('.message-group-messages');
      expect(messageGroupMessages[0].attributes('style')).toContain('calc(100% - 16px)');
    });

    it('enableSelection 为 true 时，非 Loading 消息组的 message-group-messages 应有 enabled-selection 类名', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1), createAssistantMessage('2', 'Hi!', 2)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), enableSelection: true },
      });

      await nextTick();

      const messageGroupMessages = wrapper.findAll('.message-group-messages');
      expect(messageGroupMessages[0].classes()).toContain('message-group-enabled-selection');
    });

    it('enableSelection 为 false 时，message-group-messages 宽度应为 100%', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), enableSelection: false },
      });

      await nextTick();

      const messageGroupMessages = wrapper.find('.message-group-messages');
      expect(messageGroupMessages.attributes('style')).toContain('100%');
    });

    it('enableSelection 从 true 变为 false 时应该隐藏 Checkbox', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1), createAssistantMessage('2', 'Hi!', 2)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), enableSelection: true },
      });

      await nextTick();
      expect(wrapper.find('.mock-checkbox').exists()).toBe(true);

      await wrapper.setProps({ enableSelection: false });
      await nextTick();

      expect(wrapper.find('.mock-checkbox').exists()).toBe(false);
    });
  });

  describe('messageToolsTippyOptions 测试', () => {
    it('应该正确接收 messageToolsTippyOptions 属性', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];
      const messageToolsTippyOptions = { appendTo: 'parent' as const };

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), messageToolsTippyOptions },
      });

      await nextTick();

      expect(wrapper.props().messageToolsTippyOptions).toEqual(messageToolsTippyOptions);
    });

    it('messageToolsTippyOptions 应透传给 MessageTools 的 tippyOptions', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];
      const messageToolsTippyOptions = { appendTo: 'parent' as const };

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), messageToolsTippyOptions },
      });

      await nextTick();

      const messageTools = wrapper.find('.mock-message-tools');
      expect(messageTools.attributes('data-has-tippy-options')).toBe('true');
    });

    it('不传 messageToolsTippyOptions 时 MessageTools 不应有 tippyOptions', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      const messageTools = wrapper.find('.mock-message-tools');
      expect(messageTools.attributes('data-has-tippy-options')).toBeUndefined();
    });

    it('messageToolsTippyOptions 应透传给 MessageRender 的 tippyOptions', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];
      const messageToolsTippyOptions = { appendTo: 'parent' as const };

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), messageToolsTippyOptions },
      });

      await nextTick();

      const messageRender = wrapper.find('.mock-message-render');
      expect(messageRender.attributes('data-has-tippy-options')).toBe('true');
    });

    it('不传 messageToolsTippyOptions 时 MessageRender 不应有 tippyOptions', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      const messageRender = wrapper.find('.mock-message-render');
      expect(messageRender.attributes('data-has-tippy-options')).toBeUndefined();
    });
  });

  describe('消息组时间测试', () => {
    /** 构造当天指定时分的 ISO 时间，使断言不依赖运行日期与时区 */
    const buildTodayIso = (hours: number, minutes: number) => {
      const date = new Date();
      date.setHours(hours, minutes, 0, 0);
      return date.toISOString();
    };

    const createAssistantMessageAt = (id: string, createdAt?: string): Message =>
      ({ ...createAssistantMessage(id, 'Hello', Number(id)), createdAt }) as Message;

    it('AI 消息组应展示组内最后一条消息的时间', async () => {
      const messages: Message[] = [
        createAssistantMessageAt('1', buildTodayIso(9, 0)),
        createAssistantMessageAt('2', buildTodayIso(12, 30)),
      ];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      expect(wrapper.find('.mock-message-tools .ai-message-time').text()).toBe('12:30');
    });

    it('末尾消息无时间时应回退到组内最后一条带时间的消息', async () => {
      const messages: Message[] = [createAssistantMessageAt('1', buildTodayIso(9, 0)), createAssistantMessageAt('2')];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      expect(wrapper.find('.mock-message-tools .ai-message-time').text()).toBe('09:00');
    });

    it('组内消息均无时间时不应展示时间', async () => {
      const messages: Message[] = [createAssistantMessageAt('1'), createAssistantMessageAt('2')];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      expect(wrapper.find('.ai-message-time').exists()).toBe(false);
    });
  });

  describe('messageToolsStatus 测试', () => {
    it('应该正确接收 messageToolsStatus 属性', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups: buildGroups(messages),
          messageToolsStatus: MessageToolsStatus.Disabled,
        },
      });

      await nextTick();

      expect(wrapper.props().messageToolsStatus).toBe(MessageToolsStatus.Disabled);
    });

    it('messageToolsStatus 应该传递给 MessageTools', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups: buildGroups(messages),
          messageToolsStatus: MessageToolsStatus.Disabled,
        },
      });

      await nextTick();

      const messageTools = wrapper.find('.mock-message-tools');
      expect(messageTools.attributes('data-message-tools-status')).toBe(MessageToolsStatus.Disabled);
    });

    it('messageToolsStatus 应该传递给 MessageRender', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups: buildGroups(messages),
          messageToolsStatus: MessageToolsStatus.Disabled,
        },
      });

      await nextTick();

      const messageRender = wrapper.find('.mock-message-render');
      expect(messageRender.attributes('data-message-tools-status')).toBe(MessageToolsStatus.Disabled);
    });

    it('messageToolsStatus 为 Hidden 时不应该渲染 MessageTools', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups: buildGroups(messages),
          messageToolsStatus: MessageToolsStatus.Hidden,
        },
      });

      await nextTick();

      expect(wrapper.find('.mock-message-tools').exists()).toBe(false);
    });

    it('messageToolsStatus 为 Disabled 时应该渲染 MessageTools', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups: buildGroups(messages),
          messageToolsStatus: MessageToolsStatus.Disabled,
        },
      });

      await nextTick();

      expect(wrapper.find('.mock-message-tools').exists()).toBe(true);
    });

    it('messageToolsStatus 未设置时应该正常渲染 MessageTools', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      expect(wrapper.find('.mock-message-tools').exists()).toBe(true);
    });

    it('slot 应该接收 messageToolsStatus', async () => {
      const messages: Message[] = [createUserMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups: buildGroups(messages),
          messageToolsStatus: MessageToolsStatus.Disabled,
        },
        slots: {
          default: ({ messageToolsStatus }: { messageToolsStatus: MessageToolsStatus }) =>
            h('div', { class: 'custom-message', 'data-status': messageToolsStatus }, 'Custom'),
        },
      });

      await nextTick();

      const customMessage = wrapper.find('.custom-message');
      expect(customMessage.exists()).toBe(true);
      expect(customMessage.attributes('data-status')).toBe(MessageToolsStatus.Disabled);
    });

    it('renderMode 为 Share 时 Assistant 消息组不应该渲染 MessageTools', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), renderMode: RenderMode.Share },
      });

      await nextTick();

      expect(wrapper.find('.mock-message-tools').exists()).toBe(false);
    });

    it('assistantMessage 包含 pause 标记时不应该渲染 MessageTools', async () => {
      const pausedMessage: Message = {
        ...createAssistantMessage('1', 'Hello', 1),
        property: { extra: { pause: true } },
      };
      const messages: Message[] = [pausedMessage];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      expect(wrapper.find('.mock-message-tools').exists()).toBe(false);
    });

    it('enableSelection 为 true 时 Assistant 消息组不应该渲染 MessageTools', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), enableSelection: true },
      });

      await nextTick();

      expect(wrapper.find('.mock-message-tools').exists()).toBe(false);
    });
  });

  describe('renderMode 测试', () => {
    it('renderMode 为 Share 时 message-group-messages 应有 enabled-selection 类名', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), renderMode: RenderMode.Share },
      });

      await nextTick();

      const messageGroupMessages = wrapper.find('.message-group-messages');
      expect(messageGroupMessages.classes()).toContain('message-group-enabled-selection');
    });

    it('renderMode 为 Share 时流式状态不应显示停止生成按钮', async () => {
      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messageStatus: MessageStatus.Streaming,
          renderMode: RenderMode.Share,
        },
      });

      await nextTick();

      const scrollBtns = wrapper.findAll('.mock-scroll-btn');
      const stopBtn = scrollBtns.find(btn => btn.text().includes('停止生成'));
      expect(stopBtn).toBeTruthy();
      expect((stopBtn?.element as HTMLElement).style.display).toBe('none');
    });

    it('renderMode 为 Test 时 MessageTools 应过滤掉 share 和 fork 按钮', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), renderMode: RenderMode.Test },
      });

      await nextTick();

      const messageTools = wrapper.find('.mock-message-tools');
      expect(messageTools.exists()).toBe(true);
      // 调试模式只保留 copy / rebuild。
      expect(Number(messageTools.attributes('data-tools-count'))).toBe(2);
    });

    it('renderMode 为 Chat 时 MessageTools 应包含全部工具按钮', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), renderMode: RenderMode.Chat },
      });

      await nextTick();

      const messageTools = wrapper.find('.mock-message-tools');
      expect(messageTools.exists()).toBe(true);
      expect(Number(messageTools.attributes('data-tools-count'))).toBe(4);
    });

    it('不传 renderMode 时 MessageTools 应包含全部工具按钮', async () => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });

      await nextTick();

      const messageTools = wrapper.find('.mock-message-tools');
      expect(messageTools.exists()).toBe(true);
      expect(Number(messageTools.attributes('data-tools-count'))).toBe(4);
    });
  });

  describe('messageTools / updateTools 合并测试', () => {
    // 读取 mock 序列化的工具明细
    const readTools = (w: VueWrapper, attr: 'data-tools-json' | 'data-update-tools-json') =>
      JSON.parse(w.find('.mock-message-tools').attributes(attr) ?? '[]') as Array<{
        description?: string;
        id?: string;
        menuItems?: Array<{ id?: string }>;
      }>;

    const mountAssistant = (extra: Record<string, unknown>) => {
      const messages: Message[] = [createAssistantMessage('1', 'Hello', 1)];
      return mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages), ...extra },
      });
    };

    it('统一过滤两组工具，包括移动到主栏的删除，保留业务按钮和分项反馈', async () => {
      wrapper = mountAssistant({
        messageTools: [{ id: 'delete' }, { id: 'save' }],
        features: {
          sessionFork: false,
          messageRebuild: false,
          messageCopy: { assistant: false },
          messageDelete: { assistant: false },
          messageFeedback: { unlike: false },
        },
      });
      expect(readTools(wrapper, 'data-tools-json').map(tool => tool.id)).toEqual(['share', 'save']);
      expect(readTools(wrapper, 'data-update-tools-json').map(tool => tool.id)).toEqual(['like']);
      await wrapper.setProps({ features: { messageFeedback: false, messageDelete: { user: false } } });
      expect(readTools(wrapper, 'data-update-tools-json').map(tool => tool.id)).toEqual(['delete']);
    });

    it('传入 messageTools 中的新 id 应追加到内置列表末尾', async () => {
      wrapper = mountAssistant({ messageTools: [{ id: 'save', name: '保存', description: '保存' }] });
      await nextTick();

      const tools = readTools(wrapper, 'data-tools-json');
      expect(tools.map(tool => tool.id)).toEqual(['copy', 'rebuild', 'fork', 'share', 'save']);
    });

    it('传入 messageTools 中的同 id 应字段级覆盖内置项且不新增', async () => {
      wrapper = mountAssistant({ messageTools: [{ id: 'copy', description: '复制全文' }] });
      await nextTick();

      const tools = readTools(wrapper, 'data-tools-json');
      expect(tools.map(tool => tool.id)).toEqual(['copy', 'rebuild', 'fork', 'share']);
      expect(tools.find(tool => tool.id === 'copy')?.description).toBe('复制全文');
    });

    it('features 关闭分享后应过滤分享按钮', async () => {
      wrapper = mountAssistant({ features: { messageShare: false } });
      await nextTick();

      const tools = readTools(wrapper, 'data-tools-json');
      expect(tools.map(tool => tool.id)).toEqual(['copy', 'rebuild', 'fork']);
    });

    it('不传 updateTools 时应使用内置反馈工具（like/unlike/delete）', async () => {
      wrapper = mountAssistant({});
      await nextTick();

      const tools = readTools(wrapper, 'data-update-tools-json');
      expect(tools.map(tool => tool.id)).toEqual(['like', 'unlike', 'delete']);
    });

    it('关闭删除时 updateTools 应保留业务追加的工具', async () => {
      wrapper = mountAssistant({
        updateTools: [{ id: 'collect', name: '收藏', description: '收藏' }],
        features: { messageDelete: false },
      });
      await nextTick();

      const tools = readTools(wrapper, 'data-update-tools-json');
      expect(tools.map(tool => tool.id)).toEqual(['like', 'unlike', 'collect']);
    });

    it('动态 updateTools 只接收当前组消息，各组独立合并内置工具', () => {
      const first = createAssistantMessage('1', 'first', 1);
      const second = createAssistantMessage('2', 'second', 2);
      const last = createAssistantMessage('4', 'last', 4);
      const messages = [first, second, createUserMessage('3', 'next', 3), last];
      const updateTools = vi.fn((group: readonly Message[]) =>
        group.length > 1 ? [{ id: 'like', description: '有用' }, { id: 'collect' }] : [],
      );
      wrapper = mountAssistant({ messages, messageGroups: buildGroups(messages), updateTools });

      expect(updateTools).toHaveBeenCalledWith([first, second]);
      expect(updateTools).toHaveBeenCalledWith([last]);
      const groups = wrapper.findAll('.mock-message-tools');
      expect(groups).toHaveLength(2);
      expect(readTools(wrapper, 'data-update-tools-json')[0].description).toBe('有用');
      expect(groups[0].attributes('data-update-tools-count')).toBe('4');
      expect(groups[1].attributes('data-update-tools-count')).toBe('3');
    });

    it('动态工具与静态工具遵循同一套功能开关，保留传入的菜单及顺序', async () => {
      const menuItems = [{ id: 'copyRequestId' }];
      wrapper = mountAssistant({
        updateTools: () => [{ id: 'more', menuItems }],
        features: { messageObservability: true },
      });
      const tools = readTools(wrapper, 'data-update-tools-json');
      expect(tools.map(tool => tool.id)).toEqual(['like', 'unlike', 'delete', 'more']);
      expect(tools[3].menuItems).toEqual(menuItems);

      await wrapper.setProps({ features: { messageObservability: false, messageDelete: false } });
      expect(readTools(wrapper, 'data-update-tools-json').map(tool => tool.id)).toEqual(['like', 'unlike']);
      await wrapper.setProps({ updateTools: [{ id: 'collect' }] });
      expect(readTools(wrapper, 'data-update-tools-json').map(tool => tool.id)).toEqual(['like', 'unlike', 'collect']);
    });

    it('userMessageTools 应透传给 MessageRender 的 messageTools', async () => {
      const userMessage = createUserMessage('u1', '你好', 1);
      const userTools = [
        { id: 'edit', name: '修改' },
        { id: 'delete', name: '移除' },
      ];
      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages: [userMessage],
          messageGroups: buildGroups([userMessage]),
          userMessageTools: userTools,
        },
      });
      await nextTick();

      const render = wrapper.find('.mock-message-render');
      expect(JSON.parse(render.attributes('data-user-tools-json') ?? '[]')).toEqual(userTools);
    });
  });

  describe('助手过程折叠', () => {
    const createProcessMessage = (
      id: string,
      content: string,
      status: MessageStatus,
      createdAt: string,
    ): AssistantMessage => ({ ...createAssistantMessage(id, content, Number(id)), status, createdAt });

    it('单条助手消息应该显示状态栏但不显示箭头；前面没有用户提问时不显示耗时', async () => {
      const messages = [createAssistantMessage('1', '只有回答', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });
      await nextTick();

      expect(wrapper.find('.ai-message-process-header-text').text()).toBe('已完成');
      expect(wrapper.find('.ai-message-process-header .ai-chevron-right-icon').exists()).toBe(false);
      expect(wrapper.findAll('.mock-message-render')).toHaveLength(1);
    });

    it('单条助手消息应该用前一条用户提问的 createdAt 计算耗时', async () => {
      const messages: Message[] = [
        { ...createUserMessage('1', '提问', 1), createdAt: '2026-01-01T00:00:00.000Z' },
        createProcessMessage('2', '回答', MessageStatus.Complete, '2026-01-01T00:00:08.000Z'),
      ];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });
      await nextTick();

      expect(wrapper.find('.ai-message-process-header-text').text()).toBe('已完成，耗时 8s');
      expect(wrapper.find('.ai-message-process-header .ai-chevron-right-icon').exists()).toBe(false);
    });

    it('用户消息组不应该显示状态栏', async () => {
      const messages = [createUserMessage('1', '提问', 1)];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });
      await nextTick();

      expect(wrapper.find('.ai-message-process-header').exists()).toBe(false);
    });

    it('终态后应该只展示最后一条，点击状态栏可以展开再收起', async () => {
      const messages: Message[] = [
        { ...createUserMessage('0', '提问', 0), createdAt: '2026-01-01T00:00:00.000Z' },
        createProcessMessage('1', '过程一', MessageStatus.Complete, '2026-01-01T00:00:30.000Z'),
        createProcessMessage('2', '过程二', MessageStatus.Complete, '2026-01-01T00:01:00.000Z'),
        createProcessMessage('3', '最终回答', MessageStatus.Complete, '2026-01-01T00:02:02.000Z'),
      ];

      wrapper = mount(MessageContainer, {
        props: { ...defaultProps, messages, messageGroups: buildGroups(messages) },
      });
      await nextTick();

      const assistantTexts = () =>
        wrapper.findAll(`.mock-message-render[data-role="${MessageRole.Assistant}"]`).map(node => node.text());

      expect(assistantTexts()).toEqual(['最终回答']);
      expect(wrapper.find('.ai-message-process-header-text').text()).toBe('已完成，耗时 2m2s');

      await wrapper.find('.ai-message-process-header').trigger('click');
      expect(assistantTexts()).toEqual(['过程一', '过程二', '最终回答']);

      await wrapper.find('.ai-message-process-header').trigger('click');
      expect(assistantTexts()).toEqual(['最终回答']);
    });

    it('messageStatus 为生成中时，最后一组应该展示全部消息并显示处理中', async () => {
      const messages = [
        createProcessMessage('1', '过程', MessageStatus.Complete, '2026-01-01T00:00:00.000Z'),
        createProcessMessage('2', '正在输出', MessageStatus.Complete, '2026-01-01T00:00:01.000Z'),
      ];

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups: buildGroups(messages),
          messageStatus: MessageStatus.Streaming,
        },
      });
      await nextTick();

      expect(wrapper.findAll('.mock-message-render').map(node => node.text())).toEqual(['过程', '正在输出']);
      expect(wrapper.find('.ai-message-process-header-text').text()).toBe('处理中');
      expect(wrapper.find('.ai-message-process-header .ai-chevron-right-icon').exists()).toBe(false);

      await wrapper.find('.ai-message-process-header').trigger('click');
      expect(wrapper.findAll('.mock-message-render')).toHaveLength(2);
    });

    it('每轮分别保留最后一条 assistant 及后续消息，当前轮生成中时全部展示', async () => {
      const messages: Message[] = [
        { ...createUserMessage('1', '第一问', 1), createdAt: '2026-01-01T00:00:00.000Z' },
        createProcessMessage('2', '历史过程', MessageStatus.Complete, '2026-01-01T00:00:02.000Z'),
        createProcessMessage('3', '历史回答', MessageStatus.Complete, '2026-01-01T00:00:04.000Z'),
        {
          ...createProcessMessage('6', '历史提示', MessageStatus.Complete, '2026-01-01T00:00:04.000Z'),
          role: MessageRole.Tool,
          toolCallId: 'history-call',
          duration: 0,
        },
        { ...createUserMessage('4', '第二问', 4), createdAt: '2026-01-01T00:01:00.000Z' },
        createProcessMessage('7', '当前过程', MessageStatus.Complete, '2026-01-01T00:01:00.500Z'),
        createProcessMessage('5', '当前输出', MessageStatus.Streaming, '2026-01-01T00:01:01.000Z'),
        {
          ...createProcessMessage('8', '当前提示', MessageStatus.Complete, '2026-01-01T00:01:02.000Z'),
          role: MessageRole.Tool,
          toolCallId: 'current-call',
          duration: 0,
        },
      ];

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups: buildGroups(messages),
          messageStatus: MessageStatus.Streaming,
        },
      });
      await nextTick();

      const headers = wrapper.findAll('.ai-message-process-header-text').map(node => node.text());
      expect(headers).toEqual(['已完成，耗时 4s', '处理中']);
      expect(wrapper.findAll('.mock-message-render').map(node => node.text())).toEqual([
        '第一问',
        '历史回答',
        '历史提示',
        '第二问',
        '当前过程',
        '当前输出',
        '当前提示',
      ]);

      await wrapper.setProps({ messageStatus: MessageStatus.Complete });
      expect(wrapper.findAll('.mock-message-render').map(node => node.text())).toEqual([
        '第一问',
        '历史回答',
        '历史提示',
        '第二问',
        '当前输出',
        '当前提示',
      ]);
    });

    it.each([RenderMode.Chat, RenderMode.Share])('%s 模式下每轮应分别保留流程或审批起的全部消息', async renderMode => {
      const messageGroups = buildGroups([
        createUserMessage('1', '第一问'),
        createAssistantMessage('2', '历史过程'),
        createAssistantMessage('3', '历史回答'),
        createUserMessage('4', '第二问'),
        createAssistantMessage('5', '当前过程'),
        createAssistantMessage('6', '当前回答'),
      ]);
      messageGroups[1].messages.splice(1, 0, {
        ...createAssistantMessage('flow', ''),
        role: MessageRole.Activity,
        activityType: MessageContentType.FlowAgent,
        content: [],
      });
      messageGroups[3].messages.splice(1, 0, {
        ...createAssistantMessage('approval', ''),
        role: MessageRole.Interrupt,
        content: {
          outcome: {
            type: 'interrupt',
            interrupts: [{ id: 'approval-1', toolCallId: 'call-1', reason: InterruptReason.AIDevToolApproval }],
          },
        },
      });
      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages: messageGroups.flatMap(group => group.messages),
          messageGroups,
          messageStatus: renderMode === RenderMode.Share ? MessageStatus.Streaming : MessageStatus.Complete,
          renderMode,
        },
        slots: {
          default: ({ message }: { message: Message }) => h('span', { class: 'process-message' }, String(message.id)),
        },
      });
      await nextTick();

      const visibleIds = () => wrapper.findAll('.process-message').map(node => node.text());
      expect(visibleIds()).toEqual(['1', 'flow', '3', '4', 'approval', '6']);

      await wrapper.findAll('.ai-message-process-header')[0].trigger('click');
      expect(visibleIds()).toEqual(['1', '2', 'flow', '3', '4', 'approval', '6']);
      await wrapper.findAll('.ai-message-process-header')[0].trigger('click');
      expect(visibleIds()).toEqual(['1', 'flow', '3', '4', 'approval', '6']);

      await wrapper.setProps({ features: { messageCollapse: false } });
      expect(visibleIds()).toEqual(['1', '2', 'flow', '3', '4', '5', 'approval', '6']);
      expect(wrapper.find('.ai-message-process-header').exists()).toBe(false);
      expect(wrapper.findAll('.mock-message-tools')).toHaveLength(renderMode === RenderMode.Share ? 0 : 2);

      await wrapper.setProps({ features: { messageCollapse: true } });
      expect(visibleIds()).toEqual(['1', 'flow', '3', '4', 'approval', '6']);
      expect(wrapper.findAll('.ai-message-process-header')).toHaveLength(2);
    });

    it('Share 模式下即使 messageStatus 为生成中也应该按终态展示', async () => {
      const messages = [
        createProcessMessage('1', '过程', MessageStatus.Complete, '2026-01-01T00:00:00.000Z'),
        createProcessMessage('2', '回答', MessageStatus.Complete, '2026-01-01T00:00:01.000Z'),
      ];

      wrapper = mount(MessageContainer, {
        props: {
          ...defaultProps,
          messages,
          messageGroups: buildGroups(messages),
          messageStatus: MessageStatus.Streaming,
          renderMode: RenderMode.Share,
        },
      });
      await nextTick();

      expect(wrapper.find('.ai-message-process-header-text').text()).toBe('已完成');
      expect(wrapper.findAll('.mock-message-render').map(node => node.text())).toEqual(['回答']);
    });
  });
});
