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

import { type VueWrapper, mount } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import ModelSelectorPanel from './model-selector-panel.vue';
import ModelSelectorTrigger from './model-selector-trigger.vue';
import ModelSelector from './model-selector.vue';

import type { IModelOption } from './types';

vi.mock('tippy.js/dist/tippy.css', () => ({}));

vi.mock('../../../lang/lang', () => ({
  t: (key: string) => key,
}));

vi.mock('../../../icons', () => ({
  ArrowDownIcon: defineComponent({
    name: 'ArrowDownIcon',
    setup() {
      return () => h('span', { class: 'mock-arrow-icon' });
    },
  }),
  ArrowLeftIcon: defineComponent({
    name: 'ArrowLeftIcon',
    setup() {
      return () => h('span', { class: 'mock-arrow-left-icon' });
    },
  }),
  SearchIcon: defineComponent({
    name: 'SearchIcon',
    setup() {
      return () => h('span', { class: 'mock-search-icon' });
    },
  }),
}));

vi.mock('vue-tippy', () => ({
  Tippy: defineComponent({
    name: 'Tippy',
    props: {
      arrow: { type: Boolean, default: false },
      interactive: { type: Boolean, default: false },
      offset: { type: Array, default: () => [0, 0] },
      onClickOutside: { type: Function, default: undefined },
      onHide: { type: Function, default: undefined },
      placement: { type: String, default: undefined },
      theme: { type: String, default: '' },
      trigger: { type: String, default: 'click' },
    },
    emits: ['hidden', 'show'],
    setup(_, { slots, expose }) {
      expose({
        hide: vi.fn(),
      });
      return () =>
        h('div', { class: 'mock-tippy' }, [
          slots.default?.(),
          h('div', { class: 'mock-tippy-content' }, slots.content?.()),
        ]);
    },
  }),
}));

// 构造贴合后端结构的模型选项，补齐必填字段
const createModel = (id: number, llmName: string, extra: Partial<IModelOption> = {}): IModelOption => ({
  id,
  llm_code: llmName,
  llm_name: llmName,
  llm_type: 'chat.completion',
  max_token_size: 4096,
  property: {},
  space_auth_mode: 'PUBLIC',
  user_auth_mode: 'PUBLIC',
  ...extra,
});

const mockModels: IModelOption[] = [
  createModel(1, 'GPT-4', { property: { support_thinking: true } }),
  createModel(2, 'Claude 3', { disabled: true }),
  createModel(3, 'DeepSeek'),
];

describe('ModelSelector', () => {
  let wrapper: VueWrapper;

  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    wrapper?.unmount();
  });

  describe('渲染测试', () => {
    it('无选中项时应展示占位文案', () => {
      wrapper = mount(ModelSelector, {
        props: {
          models: mockModels,
        },
      });

      expect(wrapper.find('.ai-model-selector-trigger-name').text()).toBe('选择模型');
    });

    it('有选中项时应展示模型名称', () => {
      wrapper = mount(ModelSelector, {
        props: {
          models: mockModels,
          modelValue: 'GPT-4',
        },
      });

      expect(wrapper.find('.ai-model-selector-trigger-name').text()).toBe('GPT-4');
    });

    it('应渲染能力标签', () => {
      wrapper = mount(ModelSelector, {
        props: {
          models: mockModels,
        },
      });

      expect(wrapper.find('.ai-model-capability-tag').text()).toBe('深度思考');
    });
  });

  describe('交互测试', () => {
    it('选中模型后应更新 v-model 并触发 change 事件', async () => {
      wrapper = mount(ModelSelector, {
        props: {
          models: mockModels,
        },
      });

      const options = wrapper.findAll('.ai-model-selector-panel-option');
      await options[2].trigger('click');

      expect(wrapper.emitted('update:modelValue')?.[0]).toEqual(['DeepSeek']);
      expect(wrapper.emitted('change')?.[0]).toEqual([mockModels[2]]);
    });

    it('禁用项点击时不应触发 change', async () => {
      wrapper = mount(ModelSelector, {
        props: {
          models: mockModels,
        },
      });

      const disabledOption = wrapper.findAll('.ai-model-selector-panel-option')[1];
      await disabledOption.trigger('click');

      expect(wrapper.emitted('change')).toBeFalsy();
    });

    it('搜索关键字应过滤列表', async () => {
      wrapper = mount(ModelSelector, {
        props: {
          models: mockModels,
        },
      });

      // .ai-model-selector-panel-search-input 是 BkInput 根节点（div），需定位内部真实 input
      const input = wrapper.find('.ai-model-selector-panel-search-input input');
      await input.setValue('deep');

      const visibleNames = wrapper.findAll('.ai-model-selector-panel-option-name').map(node => node.text());
      expect(visibleNames).toEqual(['DeepSeek']);
    });

    it('展开时应抛出 show', async () => {
      wrapper = mount(ModelSelector, {
        props: { models: mockModels },
      });
      await wrapper.findComponent({ name: 'Tippy' }).vm.$emit('show');
      expect(wrapper.emitted('show')).toHaveLength(1);
    });

    it('展开时定位已选模型，直接回车不会误选第一项', async () => {
      wrapper = mount(ModelSelector, {
        props: { models: mockModels, modelValue: 'DeepSeek' },
      });
      await nextTick();
      const selected = wrapper.get<HTMLElement>('.ai-model-selector-panel-option.is-selected').element;
      expect(wrapper.get('.ai-model-selector-panel-option.is-active').element).toBe(selected);

      // 浮层挂到页面后才有实际尺寸，展开时需要重新定位。
      const panel = wrapper.get('.ai-model-selector-panel').element;
      Object.defineProperty(panel, 'offsetParent', { value: document.body });
      const list = wrapper.get('.ai-model-selector-panel-list').element;
      Object.defineProperty(list, 'clientHeight', { value: 60 });
      Object.defineProperty(selected, 'offsetTop', { value: 64 });
      Object.defineProperty(selected, 'offsetHeight', { value: 32 });

      wrapper.getComponent({ name: 'Tippy' }).vm.$emit('show');
      await nextTick();

      expect(list.scrollTop).toBeLessThanOrEqual(selected.offsetTop);
      expect(list.scrollTop + list.clientHeight).toBeGreaterThanOrEqual(selected.offsetTop + selected.offsetHeight);
      expect(wrapper.emitted('change')).toBeUndefined();
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }));
      expect(wrapper.emitted('change')).toEqual([[mockModels[2]]]);
    });

    it('搜索后重新展开应清空关键字，并按完整列表恢复已选模型的导航索引', async () => {
      wrapper = mount(ModelSelector, {
        props: { models: mockModels, modelValue: 'DeepSeek' },
      });
      const tippy = wrapper.getComponent({ name: 'Tippy' });
      const activeName = () => wrapper.get('.is-active .ai-model-selector-panel-option-name').text();
      tippy.vm.$emit('show');
      await nextTick();
      await wrapper.get('.ai-model-selector-panel-search-input input').setValue('gpt');
      expect(activeName()).toBe('GPT-4');

      tippy.vm.$emit('hidden');
      tippy.vm.$emit('show');
      await nextTick();
      expect(wrapper.findAll('.ai-model-selector-panel-option')).toHaveLength(mockModels.length);
      expect(activeName()).toBe('DeepSeek');
    });

    it('disabled 时不应展开也不抛出 show', async () => {
      wrapper = mount(ModelSelector, {
        props: { models: mockModels, disabled: true },
      });
      await wrapper.findComponent({ name: 'Tippy' }).vm.$emit('show');
      expect(wrapper.emitted('show')).toBeFalsy();
    });

    it('下拉收起时应关闭模型描述 tip', async () => {
      wrapper = mount(ModelSelector, {
        props: { models: mockModels },
      });
      const exposed = wrapper.findComponent(ModelSelectorPanel).vm.$.exposed as {
        hideDescriptionTip: () => void;
      };
      const hideDescriptionTip = vi.spyOn(exposed, 'hideDescriptionTip');
      await wrapper.findComponent({ name: 'Tippy' }).vm.$emit('hidden');
      expect(hideDescriptionTip).toHaveBeenCalledTimes(1);
    });
  });

  describe('思考深度', () => {
    const reasoning = {
      default_effort: 'medium' as const,
      mandatory: false,
      supported_efforts: [
        { desc: '不思考，直接回答', key: 'none' as const, value: '关闭' },
        { desc: '简单思考，响应较快', key: 'low' as const, value: '低' },
        { desc: '兼顾思考深度与响应速度', key: 'medium' as const, value: '中' },
      ],
    };
    const reasoningModels: IModelOption[] = [
      createModel(1, 'Hy3', { property: { reasoning } }),
      createModel(2, 'Other', { property: { reasoning } }),
      createModel(3, 'Plain'),
    ];
    const panel = () => wrapper.findComponent(ModelSelectorPanel);

    it('触发器按 v-model:reasoningEffort 回显档位，未传时回落 default_effort', async () => {
      wrapper = mount(ModelSelector, {
        props: { models: reasoningModels, modelValue: 'Hy3', reasoningEffort: 'low' },
      });
      expect(wrapper.find('.ai-model-selector-trigger-effort').text()).toBe('低');

      await wrapper.setProps({ reasoningEffort: null });
      expect(wrapper.find('.ai-model-selector-trigger-effort').text()).toBe('中');
      expect(panel().props('reasoningEffort')).toBeNull();
    });

    it('档位为「关闭」时触发器回显「关闭思考」，模型不支持思考深度时不回显', async () => {
      wrapper = mount(ModelSelector, {
        props: { models: reasoningModels, modelValue: 'Hy3', reasoningEffort: 'none' },
      });
      expect(wrapper.find('.ai-model-selector-trigger-effort').text()).toBe('关闭思考');

      await wrapper.setProps({ modelValue: 'Plain', reasoningEffort: 'low' });
      expect(wrapper.find('.ai-model-selector-trigger-effort').exists()).toBe(false);
    });

    it('切换到其它模型时清空档位，选回同一模型时保留', async () => {
      wrapper = mount(ModelSelector, {
        props: { models: reasoningModels, modelValue: 'Hy3', reasoningEffort: 'low' },
      });
      const options = wrapper.findAll('.ai-model-selector-panel-option');
      await options[0].trigger('click');
      expect(wrapper.emitted('update:reasoningEffort')).toBeFalsy();

      await options[1].trigger('click');
      expect(wrapper.emitted('update:reasoningEffort')?.[0]).toEqual([undefined]);
    });

    it('当前模型卡片调档：更新 v-model 并抛出 reasoningEffortChange，不触发 change', () => {
      wrapper = mount(ModelSelector, {
        props: { models: reasoningModels, modelValue: 'Hy3', reasoningEffort: 'low' },
      });
      panel().vm.$emit('reasoningEffortChange', reasoningModels[0], 'none');

      expect(wrapper.emitted('update:reasoningEffort')).toEqual([['none']]);
      expect(wrapper.emitted('reasoningEffortChange')).toEqual([[reasoningModels[0], 'none']]);
      expect(wrapper.emitted('change')).toBeFalsy();
    });

    it('非当前模型卡片调档：先选中该模型抛 change，再抛 reasoningEffortChange，且下拉不收起', () => {
      const calls: string[] = [];
      wrapper = mount(ModelSelector, {
        props: {
          models: reasoningModels,
          modelValue: 'Hy3',
          onChange: () => calls.push('change'),
          onReasoningEffortChange: () => calls.push('reasoningEffortChange'),
          reasoningEffort: 'low',
        },
      });
      const hide = (wrapper.findComponent({ name: 'Tippy' }).vm.$.exposed as { hide: ReturnType<typeof vi.fn> }).hide;
      panel().vm.$emit('reasoningEffortChange', reasoningModels[1], 'medium');

      expect(calls).toEqual(['change', 'reasoningEffortChange']);
      expect(wrapper.emitted('update:modelValue')).toEqual([['Other']]);
      expect(wrapper.emitted('update:reasoningEffort')).toEqual([[undefined], ['medium']]);
      expect(wrapper.emitted('change')).toEqual([[reasoningModels[1]]]);
      expect(wrapper.emitted('reasoningEffortChange')).toEqual([[reasoningModels[1], 'medium']]);
      expect(hide).not.toHaveBeenCalled();
    });

    it('点击落在描述卡片内时拦截下拉收起，其余点击照常收起并调用外部 onHide', () => {
      const onHide = vi.fn();
      const onClickOutside = vi.fn();
      wrapper = mount(ModelSelector, {
        props: { models: reasoningModels, tippyOptions: { onClickOutside, onHide } },
      });
      const tippy = wrapper.findComponent({ name: 'Tippy' });
      const exposed = panel().vm.$.exposed as { isTipTarget: (target: EventTarget | null) => boolean };
      const isTipTarget = vi.spyOn(exposed, 'isTipTarget');
      const clickOutside = tippy.props('onClickOutside') as (instance: unknown, event: Event) => void;
      const hide = tippy.props('onHide') as (instance: unknown) => false | void;
      const instance = {};

      isTipTarget.mockReturnValue(true);
      const insideEvent = new MouseEvent('mousedown');
      clickOutside(instance, insideEvent);
      expect(hide(instance)).toBe(false);
      expect(onHide).not.toHaveBeenCalled();
      expect(onClickOutside).toHaveBeenCalledWith(instance, insideEvent);

      isTipTarget.mockReturnValue(false);
      clickOutside(instance, new MouseEvent('mousedown'));
      expect(hide(instance)).toBeUndefined();
      expect(onHide).toHaveBeenCalledWith(instance);
    });
  });

  describe('Props 测试', () => {
    it('tippyOptions 应传给模型面板，供描述气泡复用', () => {
      const tippyOptions = { appendTo: document.body, placement: 'bottom' as const, zIndex: 8 };
      wrapper = mount(ModelSelector, {
        props: {
          models: mockModels,
          tippyOptions,
        },
      });

      expect(wrapper.findComponent(ModelSelectorPanel).props('tippyOptions')).toEqual(tippyOptions);
    });

    it('下拉默认 placement 应为 bottom-end（向下展开）', () => {
      wrapper = mount(ModelSelector, {
        props: {
          models: mockModels,
        },
      });

      expect(wrapper.findComponent({ name: 'Tippy' }).props('placement')).toBe('bottom-end');
    });

    it('tippyOptions.placement 应覆盖下拉默认 placement', () => {
      wrapper = mount(ModelSelector, {
        props: {
          models: mockModels,
          tippyOptions: { placement: 'top-start' },
        },
      });

      expect(wrapper.findComponent({ name: 'Tippy' }).props('placement')).toBe('top-start');
    });

    it('disabled 为 true 时 trigger 应有禁用样式', () => {
      wrapper = mount(ModelSelector, {
        props: {
          models: mockModels,
          disabled: true,
        },
      });

      expect(wrapper.find('.ai-model-selector-trigger.is-disabled').exists()).toBe(true);
    });
  });

  describe('触发器箭头方向', () => {
    it('默认不应带 is-expanded（箭头朝下由样式控制）', () => {
      wrapper = mount(ModelSelectorTrigger, {
        props: {
          model: mockModels[0],
        },
      });

      expect(wrapper.find('.ai-model-selector-trigger').classes()).not.toContain('is-expanded');
      expect(wrapper.find('.ai-model-selector-trigger-arrow').exists()).toBe(true);
    });

    it('expanded 为 true 时应带 is-expanded（箭头朝上由样式控制）', () => {
      wrapper = mount(ModelSelectorTrigger, {
        props: {
          model: mockModels[0],
          expanded: true,
        },
      });

      expect(wrapper.find('.ai-model-selector-trigger').classes()).toContain('is-expanded');
    });
  });
});
