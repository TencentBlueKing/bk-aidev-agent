/* eslint-disable @typescript-eslint/no-explicit-any */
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

import { computed, defineComponent, h, nextTick } from 'vue';

import { type VueWrapper, mount } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { injectGlobalConfig } from '../../../composables/use-global-config';
import { MessageToolsStatus } from '../../../types/tool';
import UserMessage from './user-message.vue';

// Mock bkui-vue
vi.mock('bkui-vue', () => ({
  Button: defineComponent({
    name: 'ButtonComponent',
    props: {
      size: { type: String, default: 'medium' },
      theme: { type: String, default: 'default' },
      disabled: { type: Boolean, default: false },
    },
    emits: ['click'],
    setup(props, { slots, emit }) {
      return () =>
        h(
          'button',
          {
            class: ['mock-button', `mock-button-${props.theme}`],
            disabled: props.disabled,
            onClick: () => {
              if (!props.disabled) emit('click');
            },
          },
          slots.default?.(),
        );
    },
  }),
}));

// Mock i18n
vi.mock('../../../lang/lang', () => ({
  t: (key: string) => key,
}));

// Mock composables
vi.mock('../../../composables', () => ({
  useClipboard: () => ({
    copy: vi.fn(),
  }),
}));

vi.mock('../../ai-shortcut/shortcut-render/shortcut-render.vue', () => ({
  default: defineComponent({
    name: 'ShortcutRender',
    emits: ['close', 'submit'],
    setup() {
      return () => h('div', { class: 'mock-shortcut-render' });
    },
  }),
}));

vi.mock('../../chat-content/cite-content/cite-content.vue', () => ({
  default: defineComponent({
    name: 'CiteContent',
    props: {
      content: { type: String, default: '' },
    },
    setup(props) {
      return () => h('div', { class: 'mock-cite-content' }, props.content);
    },
  }),
}));

vi.mock('../../chat-content/key-value-content/key-value-content.vue', () => ({
  default: defineComponent({
    name: 'KeyValueContent',
    props: {
      content: { type: Array, default: () => [] },
      title: { type: String, default: '' },
    },
    setup() {
      return () => h('div', { class: 'mock-key-value-content' });
    },
  }),
}));

vi.mock('../../chat-content/text-content/text-content.vue', () => ({
  default: defineComponent({
    name: 'TextContent',
    props: {
      content: { type: String, default: '' },
    },
    setup(props) {
      return () => h('div', { class: 'mock-text-content' }, props.content);
    },
  }),
}));

vi.mock('../../chat-content/file-content/file-content.vue', () => ({
  default: defineComponent({
    name: 'FileContent',
    props: {
      files: { type: Array, default: () => [] },
      readonly: { type: Boolean, default: false },
      variant: { type: String, default: 'input' },
    },
    setup(props) {
      return () =>
        h(
          'div',
          { class: 'mock-file-content', 'data-variant': props.variant },
          (props.files as Array<{ filename?: string; url?: string }>).map((file, index) =>
            h('div', { class: 'mock-file-item', key: index }, file.filename || file.url || 'file'),
          ),
        );
    },
  }),
}));

const mockChatInputFocus = vi.fn();
const mockTriggerSendMessage = vi.fn().mockResolvedValue(true);
const mockGetUploadFiles = vi.fn().mockReturnValue([]);
let mockSendDisabledTip: string | undefined;
vi.mock('../../chat-input/chat-input.vue', () => ({
  default: defineComponent({
    name: 'ChatInput',
    props: {
      modelValue: { type: [String, Object], default: '' },
      defaultUploadFiles: { type: Array, default: () => [] },
      menuSources: { type: Array, default: () => [] },
      onUpload: { type: Function, default: undefined },
      features: Object,
    },
    emits: ['update:modelValue', 'deleteFile'],
    setup(props, { slots, expose }) {
      expose({
        focus: mockChatInputFocus,
        getUploadFiles: mockGetUploadFiles,
        triggerSendMessage: mockTriggerSendMessage,
      });
      return () =>
        h(
          'div',
          {
            class: 'mock-chat-input',
            'data-files': JSON.stringify(props.defaultUploadFiles),
            'data-menu-sources': JSON.stringify(props.menuSources),
            'data-support-upload': String(props.features?.fileUpload),
          },
          [
            slots['send-icon']?.({ sendDisabledTip: mockSendDisabledTip }),
            props.menuSources.length && slots['menu-item']?.({ item: props.menuSources[0], active: true }),
          ],
        );
    },
  }),
}));

vi.mock('../../message-tools/message-tools.vue', () => ({
  default: defineComponent({
    name: 'MessageTools',
    props: {
      messageTools: { type: Array, default: () => [] },
      messageToolsStatus: { type: String, default: undefined },
      onAction: { type: Function, default: null },
      tippyOptions: { type: Object, default: undefined },
      updateTools: { type: Array, default: () => [] },
    },
    // 保留 prepend / append 插槽渲染，便于断言工具栏两端的附加内容（如消息时间）
    setup(props, { slots }) {
      return () =>
        h(
          'div',
          {
            class: 'mock-message-tools',
            'data-message-tools-status': props.messageToolsStatus,
            'data-has-tippy-options': props.tippyOptions !== undefined ? 'true' : undefined,
            'data-tools-json': JSON.stringify(props.messageTools ?? []),
          },
          [slots.prepend?.(), 'Message Tools', slots.append?.()],
        );
    },
  }),
}));

vi.mock('../../../composables/use-global-config', () => ({
  injectGlobalConfig: vi.fn(() => undefined),
}));

vi.mock('tippy.js/dist/tippy.css', () => ({}));

// MentionTag 通过 v-tippy 挂描述气泡，这里只需保证指令可用
vi.mock('vue-tippy', () => ({ directive: {} }));

describe('UserMessage', () => {
  let wrapper: VueWrapper;

  beforeEach(() => {
    vi.clearAllMocks();
    mockTriggerSendMessage.mockResolvedValue(true);
    mockGetUploadFiles.mockReturnValue([]);
    mockSendDisabledTip = undefined;
    vi.mocked(injectGlobalConfig).mockReturnValue(undefined);
  });

  afterEach(() => {
    wrapper?.unmount();
  });

  describe('渲染测试', () => {
    it('应该正确渲染组件', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '用户消息内容',
        },
      });

      expect(wrapper.find('.ai-user-message').exists()).toBe(true);
    });

    it('应该渲染 TextContent', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '用户消息内容',
        },
      });

      expect(wrapper.find('.mock-text-content').exists()).toBe(true);
    });

    it('应该正确显示 content 内容', () => {
      const content = '这是用户发送的消息';

      wrapper = mount(UserMessage, {
        props: { content },
      });

      expect(wrapper.find('.mock-text-content').text()).toBe(content);
    });

    it('应该渲染 MessageTools', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '用户消息内容',
        },
      });

      expect(wrapper.find('.mock-message-tools').exists()).toBe(true);
    });
  });

  describe('CiteContent 渲染测试', () => {
    it('有字符串 cite 时应该渲染 CiteContent', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
          property: {
            extra: {
              cite: '引用内容',
            },
          },
        } as any,
      });

      expect(wrapper.find('.mock-cite-content').exists()).toBe(true);
    });

    it('没有 cite 时不应该渲染 CiteContent', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
        },
      });

      expect(wrapper.find('.mock-cite-content').exists()).toBe(false);
    });
  });

  describe('Props 测试', () => {
    it('应该正确接收 content 属性', () => {
      const content = '测试内容';

      wrapper = mount(UserMessage, {
        props: { content },
      });

      expect((wrapper.props() as { content: string }).content).toBe(content);
    });

    it('应该正确接收 onAction 属性', () => {
      const onAction = vi.fn();

      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
          onAction,
        },
      });

      expect(wrapper.find('.ai-user-message').exists()).toBe(true);
    });
  });

  describe('边界情况测试', () => {
    it('应该处理空 content', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '',
        },
      });

      expect(wrapper.find('.ai-user-message').exists()).toBe(true);
    });

    it('应该处理 undefined content', () => {
      wrapper = mount(UserMessage, {
        props: {},
      });

      expect(wrapper.find('.ai-user-message').exists()).toBe(true);
    });
  });

  describe('样式测试', () => {
    it('应该具有正确的类名结构', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
        },
      });

      expect(wrapper.find('.ai-user-message').exists()).toBe(true);
      expect(wrapper.find('.ai-user-message-content').exists()).toBe(true);
      expect(wrapper.find('.ai-user-message-tools').exists()).toBe(true);
    });
  });

  describe('二进制文件渲染测试', () => {
    it('应该渲染 Binary 类型的文件', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: [
            { type: 'binary', url: 'http://example.com/file.txt', filename: 'test.txt', mimeType: 'text/plain' },
          ],
        } as any,
      });

      expect(wrapper.find('.mock-file-content').exists()).toBe(true);
    });

    it('没有 Binary 类型时不应该渲染 FileContent', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: [{ type: 'text', text: '纯文本消息' }],
        } as any,
      });

      expect(wrapper.find('.mock-file-content').exists()).toBe(false);
    });

    it('应该同时渲染 Binary 和 Text 类型内容', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: [
            { type: 'binary', url: 'http://example.com/file.txt', filename: 'test.txt', mimeType: 'text/plain' },
            { type: 'text', text: '文本内容' },
          ],
        } as any,
      });

      expect(wrapper.find('.mock-file-content').exists()).toBe(true);
      expect(wrapper.find('.mock-text-content').exists()).toBe(true);
    });

    it('应该以消息态变体渲染附件', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: [
            { type: 'binary', url: 'http://example.com/photo.png', filename: 'photo.png', mimeType: 'image/png' },
          ],
        } as any,
      });

      expect(wrapper.find('.mock-file-content').attributes('data-variant')).toBe('message');
    });

    it('图片与非图片附件应交由同一个 FileContent 内部分组', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: [
            { type: 'binary', url: 'http://example.com/photo.png', filename: 'photo.png', mimeType: 'image/png' },
            { type: 'binary', filename: 'doc.pdf', mimeType: 'application/pdf' },
            { type: 'binary', url: 'http://example.com/pic.jpg', filename: 'pic.jpg', mimeType: 'image/jpeg' },
          ],
        } as any,
      });

      expect(wrapper.findAll('.mock-file-content').length).toBe(1);
      expect(wrapper.findAll('.mock-file-item').length).toBe(3);
    });
  });

  describe('MessageContentType.Text 渲染测试', () => {
    it('应该渲染 Text 类型的内容', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: [{ type: 'text', text: '这是文本内容' }],
        } as any,
      });

      expect(wrapper.find('.mock-text-content').exists()).toBe(true);
    });

    it('应该渲染多个 Text 类型的内容', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: [
            { type: 'text', text: '文本1' },
            { type: 'text', text: '文本2' },
          ],
        } as any,
      });

      expect(wrapper.findAll('.mock-text-content').length).toBe(2);
    });
  });

  describe('tippyOptions 透传测试', () => {
    it('应该正确将 tippyOptions 传递给 MessageTools', () => {
      const tippyOptions = { appendTo: 'parent' as const };

      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
          tippyOptions,
        },
      });

      const messageTools = wrapper.find('.mock-message-tools');
      expect(messageTools.exists()).toBe(true);
      expect(messageTools.attributes('data-has-tippy-options')).toBe('true');
    });

    it('不传 tippyOptions 时 MessageTools 不应有 tippyOptions', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
        },
      });

      const messageTools = wrapper.find('.mock-message-tools');
      expect(messageTools.attributes('data-has-tippy-options')).toBeUndefined();
    });
  });

  describe('messageToolsStatus 测试', () => {
    it('应该正确接收 messageToolsStatus 属性', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
          messageToolsStatus: MessageToolsStatus.Disabled,
        },
      });

      expect(wrapper.props().messageToolsStatus).toBe(MessageToolsStatus.Disabled);
    });

    it('messageToolsStatus 应该传递给 MessageTools', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
          messageToolsStatus: MessageToolsStatus.Disabled,
        },
      });

      const messageTools = wrapper.find('.mock-message-tools');
      expect(messageTools.exists()).toBe(true);
      expect(messageTools.attributes('data-message-tools-status')).toBe(MessageToolsStatus.Disabled);
    });

    it('messageToolsStatus 为 Hidden 时不应该渲染 MessageTools', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
          messageToolsStatus: MessageToolsStatus.Hidden,
        },
      });

      expect(wrapper.find('.mock-message-tools').exists()).toBe(false);
    });

    it('messageToolsStatus 为 Disabled 时应该渲染 MessageTools', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
          messageToolsStatus: MessageToolsStatus.Disabled,
        },
      });

      expect(wrapper.find('.mock-message-tools').exists()).toBe(true);
    });

    it('messageToolsStatus 未设置时应该正常渲染 MessageTools', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
        },
      });

      expect(wrapper.find('.mock-message-tools').exists()).toBe(true);
    });
  });

  describe('消息时间测试', () => {
    /** 构造当天指定时分的 ISO 时间，使断言不依赖运行日期与时区 */
    const buildTodayIso = (hours: number, minutes: number) => {
      const date = new Date();
      date.setHours(hours, minutes, 0, 0);
      return date.toISOString();
    };

    it('传入 createdAt 时应通过工具栏 prepend 插槽展示时间', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
          createdAt: buildTodayIso(12, 0),
        },
      });

      expect(wrapper.find('.mock-message-tools .ai-message-time').text()).toBe('12:00');
    });

    it('未传 createdAt 时不应展示时间', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
        },
      });

      expect(wrapper.find('.ai-message-time').exists()).toBe(false);
    });
  });

  describe('messageTools 覆盖与隐藏', () => {
    const readToolIds = () => {
      const json = wrapper.find('.mock-message-tools').attributes('data-tools-json');
      return (JSON.parse(json ?? '[]') as Array<{ id: string }>).map(tool => tool.id);
    };

    it('不传 messageTools 时应使用内置 copy/edit/delete', () => {
      wrapper = mount(UserMessage, {
        props: { content: '消息' },
      });
      expect(readToolIds()).toEqual(['copy', 'edit', 'delete']);
    });

    it('关闭编辑和用户侧删除后只保留复制', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
          features: { messageEdit: false, messageDelete: { user: false } },
        },
      });
      expect(readToolIds()).toEqual(['copy']);
    });

    it('AI 侧禁用删除不影响用户侧，关闭复制不删除自定义操作', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '消息',
          features: { messageDelete: { assistant: false }, messageCopy: false },
          messageTools: [{ id: 'save' }],
        },
      });
      expect(readToolIds()).toEqual(['edit', 'delete', 'save']);
    });

    it('非编辑工具调用 onAction 应原样返回外部 Promise 以便 MessageTools 追踪 loading', () => {
      const pending = Promise.resolve();
      const onAction = vi.fn(() => pending);
      wrapper = mount(UserMessage, {
        props: { content: '消息', onAction },
      });

      const ret = wrapper.findComponent({ name: 'MessageTools' }).props('onAction')({ id: 'delete' });
      expect(onAction).toHaveBeenCalledWith({ id: 'delete' });
      expect(ret).toBe(pending);
    });
  });

  describe('编辑态', () => {
    const triggerEdit = async (props: Record<string, unknown>) => {
      wrapper = mount(UserMessage, { props: props as never });
      await wrapper.findComponent({ name: 'MessageTools' }).props('onAction')({ id: 'edit' });
      await nextTick();
    };

    it('编辑期间撤销编辑能力，保留草稿和取消操作，禁止继续提交', async () => {
      await triggerEdit({ content: '消息' });
      await wrapper.setProps({ features: { messageEdit: false } });
      expect(wrapper.find('.mock-chat-input').exists()).toBe(true);
      expect(wrapper.get('.user-edit-footer button:last-of-type').exists()).toBe(true);
      const buttons = wrapper.findAll('.user-edit-footer button');
      expect(buttons.at(-1)?.attributes('disabled')).toBeDefined();
      await buttons[0].trigger('click');
      expect(wrapper.find('.mock-chat-input').exists()).toBe(false);
    });

    it('点击编辑后切换到输入框并聚焦', async () => {
      await triggerEdit({ content: '原始消息' });

      expect(wrapper.find('.mock-chat-input').exists()).toBe(true);
      expect(mockChatInputFocus).toHaveBeenCalled();
    });

    it('编辑态输入框接收 globalConfig 下发的 menuSources', async () => {
      const menuSources = [{ id: 's1', type: 'skill' as const, name: 'Code Review' }];
      vi.mocked(injectGlobalConfig).mockReturnValue({
        menuItemSlot: ({ item, active }) => [h('strong', active ? item.name : '')],
        menuSources: computed(() => menuSources),
        features: computed(() => ({ fileUpload: true })),
      });

      await triggerEdit({ content: '原始消息' });

      expect(wrapper.find('.mock-chat-input').attributes('data-menu-sources')).toBe(JSON.stringify(menuSources));
      expect(wrapper.get('.mock-chat-input strong').text()).toBe('Code Review');
      expect(wrapper.find('.mock-chat-input').attributes('data-support-upload')).toBe('true');
    });

    it('纯附件消息进入编辑态同样聚焦', async () => {
      await triggerEdit({
        content: [{ type: 'binary', url: 'http://example.com/a.png', filename: 'a.png', mimeType: 'image/png' }],
      });

      expect(wrapper.find('.mock-chat-input').exists()).toBe(true);
      expect(mockChatInputFocus).toHaveBeenCalled();
    });

    it('没有可编辑内容时不进入编辑态，也不聚焦', async () => {
      await triggerEdit({ content: '' });

      expect(wrapper.find('.mock-chat-input').exists()).toBe(false);
      expect(mockChatInputFocus).not.toHaveBeenCalled();
    });

    it('编辑态输入框接收 globalConfig 下发的 onUpload', async () => {
      const onUpload = vi.fn();
      vi.mocked(injectGlobalConfig).mockReturnValue({
        onUpload,
        features: computed(() => ({ fileUpload: true })),
      });

      await triggerEdit({ content: '原始消息' });

      expect(wrapper.findComponent({ name: 'ChatInput' }).props('onUpload')).toBe(onUpload);
    });

    it('删除原消息回填附件不触发 onDeleteFile', async () => {
      const onDeleteFile = vi.fn();
      vi.mocked(injectGlobalConfig).mockReturnValue({
        onDeleteFile,
        features: computed(() => ({ fileUpload: true })),
      });

      await triggerEdit({
        content: [{ type: 'binary', id: 'files/old.pdf', outputId: 'files/old.pdf', filename: 'old.pdf' }],
      });

      await wrapper.findComponent({ name: 'ChatInput' }).vm.$emit('deleteFile', {
        id: 'files/old.pdf',
        outputId: 'files/old.pdf',
      });

      expect(onDeleteFile).not.toHaveBeenCalled();
    });

    it('删除本次新选文件会触发 onDeleteFile', async () => {
      const onDeleteFile = vi.fn();
      vi.mocked(injectGlobalConfig).mockReturnValue({
        onDeleteFile,
        features: computed(() => ({ fileUpload: true })),
      });
      const newFile = { file: new File(['x'], 'new.pdf'), id: 'files/new.pdf' };

      await triggerEdit({ content: '原始消息' });
      await wrapper.findComponent({ name: 'ChatInput' }).vm.$emit('deleteFile', newFile);

      expect(onDeleteFile).toHaveBeenCalledExactlyOnceWith(newFile);
    });

    it('取消编辑时只清理本次新上传的文件', async () => {
      const onDeleteFile = vi.fn();
      const newFile = { file: new File(['x'], 'new.pdf'), id: 'files/new.pdf' };
      mockGetUploadFiles.mockReturnValue([{ id: 'files/old.pdf', outputId: 'files/old.pdf' }, newFile]);
      vi.mocked(injectGlobalConfig).mockReturnValue({
        onDeleteFile,
        features: computed(() => ({ fileUpload: true })),
      });

      await triggerEdit({
        content: [
          { type: 'binary', id: 'files/old.pdf', outputId: 'files/old.pdf', filename: 'old.pdf' },
          { type: 'text', text: '原始消息' },
        ],
      });

      const cancelButton = wrapper.findAll('button').find(button => button.text() === '取消');
      await cancelButton?.trigger('click');

      expect(onDeleteFile).toHaveBeenCalledExactlyOnceWith(newFile);
      expect(wrapper.find('.mock-chat-input').exists()).toBe(false);
    });

    it('上传未完成时点发送不退出编辑态', async () => {
      mockTriggerSendMessage.mockResolvedValue(false);
      await triggerEdit({ content: '原始消息' });

      const sendButton = wrapper.findAll('button').find(button => button.text() === '发送');
      await sendButton?.trigger('click');
      await nextTick();

      expect(wrapper.find('.mock-chat-input').exists()).toBe(true);
    });

    it('发送成功时退出编辑态且不删除本次新文件', async () => {
      const onDeleteFile = vi.fn();
      const newFile = { file: new File(['x'], 'new.pdf'), id: 'files/new.pdf' };
      mockGetUploadFiles.mockReturnValue([{ id: 'files/old.pdf', outputId: 'files/old.pdf' }, newFile]);
      vi.mocked(injectGlobalConfig).mockReturnValue({
        onDeleteFile,
        features: computed(() => ({ fileUpload: true })),
      });

      await triggerEdit({
        content: [
          { type: 'binary', id: 'files/old.pdf', outputId: 'files/old.pdf', filename: 'old.pdf' },
          { type: 'text', text: '原始消息' },
        ],
      });

      const sendButton = wrapper.findAll('button').find(button => button.text() === '发送');
      await sendButton?.trigger('click');
      await nextTick();

      expect(onDeleteFile).not.toHaveBeenCalled();
      expect(wrapper.find('.mock-chat-input').exists()).toBe(false);
    });

    it('上传拦截时应禁用编辑态发送按钮', async () => {
      mockSendDisabledTip = '文件上传中，请稍候';
      await triggerEdit({ content: '原始消息' });

      const sendButton = wrapper.findAll('button').find(button => button.text() === '发送');
      expect(sendButton?.attributes('disabled')).toBeDefined();

      await sendButton?.trigger('click');
      expect(mockTriggerSendMessage).not.toHaveBeenCalled();
    });
  });

  describe('超高折叠', () => {
    it('正文被 CollapsibleContent 包裹，最大高度取设计稿的 200px', () => {
      wrapper = mount(UserMessage, { props: { content: '很长的消息' } });

      const collapsible = wrapper.findComponent({ name: 'CollapsibleContent' });
      expect(collapsible.exists()).toBe(true);
      expect(collapsible.props('maxHeight')).toBe(200);
    });

    it('折叠容器位于气泡内部，附件列表不受影响', () => {
      wrapper = mount(UserMessage, { props: { content: '很长的消息' } });

      expect(wrapper.find('.ai-user-message-content .ai-collapsible-content').exists()).toBe(true);
      expect(wrapper.find('.ai-user-message-binary-files .ai-collapsible-content').exists()).toBe(false);
    });
  });

  describe('@ 资源标签回显', () => {
    const docWithTag = [
      [
        { type: 'text', text: '帮我查一下 ' },
        { type: 'tag', data: { label: '知识库01', value: 'kb_01', type: 'knowledgebase', icon: '' } },
        { type: 'text', text: ' 的内容' },
      ],
    ];

    it('property.docSchema 含标签时按结构渲染而不是纯文本', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '帮我查一下 @知识库01 的内容',
          property: { docSchema: docWithTag },
        } as never,
      });

      expect(wrapper.find('.ai-mention-text').exists()).toBe(true);
      expect(wrapper.find('.ai-mention-tag').text()).toBe('知识库01');
      expect(wrapper.find('.mock-text-content').exists()).toBe(false);
    });

    it('编辑时从 property.docSchema 回填标签，并保留同级 extra 的引用展示', async () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '帮我查一下 @知识库01 的内容',
          property: { docSchema: docWithTag, extra: { cite: '原引用内容' } },
        } as never,
      });
      expect(wrapper.find('.mock-cite-content').text()).toContain('原引用内容');
      await wrapper.findComponent({ name: 'MessageTools' }).props('onAction')({ id: 'edit' });
      expect(wrapper.findComponent({ name: 'ChatInput' }).props('modelValue')).toEqual(docWithTag);
      expect(mockChatInputFocus).toHaveBeenCalled();
    });

    it('标签携带的 icon 直接用于渲染', () => {
      const doc = [
        [{ type: 'tag', data: { label: '知识库01', value: 'kb_01', type: 'knowledgebase', icon: 'https://x/kb.png' } }],
      ];
      wrapper = mount(UserMessage, {
        props: { content: '@知识库01', property: { docSchema: doc } } as never,
      });

      expect(wrapper.find('.ai-resource-icon img').attributes('src')).toBe('https://x/kb.png');
    });

    it('docSchema 里没有标签时仍走纯文本渲染', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '普通消息',
          property: { docSchema: [[{ type: 'text', text: '普通消息' }]] },
        } as never,
      });

      expect(wrapper.find('.ai-mention-text').exists()).toBe(false);
      expect(wrapper.find('.mock-text-content').exists()).toBe(true);
    });

    it('没有 docSchema 时保持原有纯文本渲染', () => {
      wrapper = mount(UserMessage, { props: { content: '普通消息' } });

      expect(wrapper.find('.ai-mention-text').exists()).toBe(false);
      expect(wrapper.find('.mock-text-content').exists()).toBe(true);
    });
  });

  describe('上传附件的 artifact 标签不与文件卡片重复展示', () => {
    const artifactTag = {
      type: 'tag',
      data: { label: 'report.pdf', value: 'files/report.pdf', type: 'artifact', icon: '' },
    };
    const attachment = {
      type: 'binary',
      id: 'files/report.pdf',
      outputId: 'files/report.pdf',
      filename: 'report.pdf',
      mimeType: 'application/pdf',
    };

    it('只有附件的待发送消息也能显示等待状态，确认后不残留空气泡', async () => {
      wrapper = mount(UserMessage, { props: { content: [attachment], loading: true } as never });
      expect(wrapper.find('.ai-user-message-loading').exists()).toBe(true);
      expect(wrapper.text()).toContain('report.pdf');
      await wrapper.setProps({ loading: false });
      expect(wrapper.find('.ai-user-message-loading').exists()).toBe(false);
      expect(wrapper.find('.ai-user-message-content').exists()).toBe(false);
    });

    it('标签命中附件时剥掉标签，只保留文件卡片与纯文本', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: [attachment, { type: 'text', text: '分析这个文件' }],
          property: { docSchema: [[{ type: 'text', text: '分析这个文件' }], [artifactTag]] },
        } as never,
      });

      expect(wrapper.find('.ai-mention-text').exists()).toBe(false);
      expect(wrapper.find('.mock-text-content').exists()).toBe(true);
      expect(wrapper.find('.ai-user-message-binary-files').exists()).toBe(true);
    });

    it('历史消息的附件只剩 id 时也能剥掉标签', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: [
            { ...attachment, outputId: undefined },
            { type: 'text', text: '分析这个文件' },
          ],
          property: { docSchema: [[{ type: 'text', text: '分析这个文件' }], [artifactTag]] },
        } as never,
      });

      expect(wrapper.find('.ai-mention-text').exists()).toBe(false);
    });

    it('同一条消息里 @ 选中的资源仍照常回显', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: [attachment, { type: 'text', text: '结合 @知识库01 分析' }],
          property: {
            docSchema: [
              [
                { type: 'text', text: '结合 ' },
                { type: 'tag', data: { label: '知识库01', value: 'kb_01', type: 'knowledgebase', icon: '' } },
                { type: 'text', text: ' 分析' },
              ],
              [artifactTag],
            ],
          },
        } as never,
      });

      expect(wrapper.find('.ai-mention-text').exists()).toBe(true);
      expect(wrapper.findAll('.ai-mention-tag')).toHaveLength(1);
      expect(wrapper.find('.ai-mention-tag').text()).toBe('知识库01');
    });

    it('编辑回填不带附件标签，避免与回填的附件重复', async () => {
      wrapper = mount(UserMessage, {
        props: {
          content: [attachment, { type: 'text', text: '分析这个文件' }],
          property: { docSchema: [[{ type: 'text', text: '分析这个文件' }], [artifactTag]] },
        } as never,
      });

      await wrapper.findComponent({ name: 'MessageTools' }).props('onAction')({ id: 'edit' });

      const chatInput = wrapper.findComponent({ name: 'ChatInput' });
      expect(chatInput.props('modelValue')).toBe('分析这个文件');
      expect(chatInput.props('defaultUploadFiles')).toHaveLength(1);
    });

    it('没有附件承载的 artifact 标签照常回显', () => {
      wrapper = mount(UserMessage, {
        props: {
          content: '引用了 @操作文档.docx',
          property: {
            docSchema: [
              [{ type: 'tag', data: { label: '操作文档.docx', value: 'files/doc.docx', type: 'artifact', icon: '' } }],
            ],
          },
        } as never,
      });

      expect(wrapper.find('.ai-mention-text').exists()).toBe(true);
      expect(wrapper.find('.ai-mention-tag').text()).toBe('操作文档.docx');
    });
  });
});
