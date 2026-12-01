/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { defineComponent, h, nextTick } from 'vue';

import { mount } from '@vue/test-utils';
import { describe, expect, it, vi } from 'vitest';

const tippyHideMock = vi.fn();
const tippyShowMock = vi.fn();

vi.mock('bkui-vue', () => ({
  Input: defineComponent({
    name: 'BkInput',
    props: { modelValue: { type: String, default: '' } },
    emits: ['update:modelValue', 'keyup'],
    template:
      '<input :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" @keyup="$emit(\'keyup\', $event.target.value, $event)" />',
  }),
  Loading: defineComponent({ name: 'Loading', template: '<span />' }),
  bkTooltips: {},
}));

vi.mock('vue-tippy', () => ({
  Tippy: defineComponent({
    name: 'Tippy',
    emits: ['shown', 'hidden'],
    setup(_, { slots, emit, expose }) {
      const show = () => {
        tippyShowMock();
        emit('shown');
      };
      const hide = () => {
        tippyHideMock();
        emit('hidden');
      };
      expose({ show, hide });
      return () => h('div', { class: 'mock-tippy' }, [slots.default?.(), slots.content?.()]);
    },
  }),
  directive: {
    mounted(el: HTMLElement, binding: { value?: { content?: string } }) {
      el.dataset.tippyContent = binding.value?.content ?? '';
    },
    updated(el: HTMLElement, binding: { value?: { content?: string } }) {
      el.dataset.tippyContent = binding.value?.content ?? '';
    },
  },
}));

vi.mock('../../../lang', () => ({
  t: (key: string) => key,
}));

vi.mock('../../../assets/images/avatar.png', () => ({
  default: 'avatar.png',
}));

vi.mock('../history-dropdown/use-history-dropdown', () => ({
  useHistoryDropdown: vi.fn(),
}));

vi.mock('@blueking/chat-x', async importOriginal => {
  const actual = await importOriginal<typeof import('@blueking/chat-x')>();
  return {
    ...actual,
    RenderMode: { Chat: 'chat', Share: 'share', Test: 'test' },
    useToast: () => vi.fn(),
    CollapsedAsideIcon: defineComponent({
      name: 'CollapsedAsideIcon',
      setup() {
        return () => h('svg', { class: 'collapsed-aside-icon' });
      },
    }),
  };
});

import AIHeader from '../index.vue';

describe('AIHeader rename disabled on empty session', () => {
  it('disables rename menu item with tooltip and prevents opening rename input when session is empty', async () => {
    const wrapper = mount(AIHeader, {
      props: {
        sessionName: '新会话',
        hasSessionContents: false,
      },
    });

    await wrapper.find('.bkai-more').trigger('click');
    await nextTick();

    const menuItems = wrapper.findAll('.tippy-menu-item');
    const renameItem = menuItems.find(item => item.text().includes('重命名'));
    expect(renameItem).toBeDefined();
    expect(renameItem!.classes()).toContain('disabled');
    expect((renameItem!.element as HTMLElement).dataset.tippyContent).toBe('请先发起会话');

    await renameItem!.trigger('click');
    await nextTick();

    expect(wrapper.find('.rename-tooltip').exists()).toBe(false);
  });

  it('allows opening rename input and emitting rename when session has contents', async () => {
    const wrapper = mount(AIHeader, {
      props: {
        sessionName: '已有会话',
        hasSessionContents: true,
      },
    });

    await wrapper.find('.bkai-more').trigger('click');
    await nextTick();

    const renameItem = wrapper.findAll('.tippy-menu-item').find(item => item.text().includes('重命名'));
    expect(renameItem!.classes()).not.toContain('disabled');
    expect((renameItem!.element as HTMLElement).dataset.tippyContent).toBe('');

    await renameItem!.trigger('click');
    await nextTick();

    expect(wrapper.find('.rename-tooltip').exists()).toBe(true);

    const input = wrapper.find('.rename-tooltip input');
    await input.setValue('重命名后的会话');
    await wrapper.find('.confirm-btn').trigger('click');

    expect(wrapper.emitted('rename')).toEqual([['重命名后的会话']]);
  });

  it('closes open rename tooltip when session switches to empty', async () => {
    const wrapper = mount(AIHeader, {
      props: {
        sessionName: '已有会话',
        hasSessionContents: true,
      },
    });

    await wrapper.find('.bkai-more').trigger('click');
    await nextTick();
    const renameItem = wrapper.findAll('.tippy-menu-item').find(item => item.text().includes('重命名'));
    await renameItem!.trigger('click');
    await nextTick();

    expect(wrapper.find('.rename-tooltip').exists()).toBe(true);

    await wrapper.setProps({ hasSessionContents: false });
    await nextTick();

    expect(wrapper.find('.rename-tooltip').exists()).toBe(false);
  });
});
