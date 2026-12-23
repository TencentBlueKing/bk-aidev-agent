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
import { defineComponent, h, shallowRef } from 'vue';

import { flushPromises, mount } from '@vue/test-utils';
import { expect, it, vi } from 'vitest';

import ChatInput from './chat-input.vue';

import type { IInputMenuItem, TagSchema } from '../../types';

vi.mock('bkui-vue', () => ({ Message: vi.fn() }));

// 仅展开浮层的两个插槽，点击、条目选择、编辑器和 v-model 均走真实链路。
vi.mock('vue-tippy', async importOriginal => ({
  ...(await importOriginal<typeof import('vue-tippy')>()),
  directive: {},
  Tippy: defineComponent({
    inheritAttrs: false,
    setup:
      (_, { slots }) =>
      () =>
        h('div', [slots.default?.(), slots.content?.()]),
  }),
}));

it('点击自定义菜单内容后，在编辑器显示同一个 Vue 图标，文档不包含组件', async () => {
  const model = shallowRef<string | TagSchema>('');
  const item: IInputMenuItem = {
    id: 'review',
    type: 'skill',
    name: '代码审查',
    icon: defineComponent({ setup: () => () => h('svg', { class: 'review-icon' }) }),
  };
  const host = mount(
    defineComponent({
      setup: () => () =>
        h(
          ChatInput,
          {
            modelValue: model.value,
            'onUpdate:modelValue': (value: string | TagSchema) => {
              model.value = value;
            },
            menuSources: [item],
            features: { fileUpload: false },
          },
          {
            'menu-item': () => h('strong', '开始审查'),
          },
        ),
    }),
    { attachTo: document.body },
  );
  try {
    await host.get('.ai-add-menu-btn').trigger('click');
    expect(host.get('.ai-input-menu-option .review-icon').exists()).toBe(true);
    await host.get('.ai-input-menu-option strong').trigger('click');
    await flushPromises();

    const tag = host.get('.ai-slash-input .ai-mention-tag');
    expect(tag.get('.review-icon').exists()).toBe(true);
    expect(tag.text()).toBe(item.name);
    expect(tag.attributes('data-tag-icon')).toBeUndefined();
    expect(model.value).toEqual([
      [
        { type: 'tag', data: { type: 'skill', value: 'review', label: '代码审查', icon: '', description: '' } },
        { type: 'text', text: ' ' },
      ],
    ]);
  } finally {
    host.unmount();
  }
});
