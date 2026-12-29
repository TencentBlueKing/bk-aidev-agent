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
/// <reference types="node" />

import manifest from '@blueking/chat-x/generative-ui/catalog.json';
import schemas from '@blueking/chat-x/generative-ui/components.schema.json';
import { flushPromises, mount } from '@vue/test-utils';
import { CodeDiff, Input, Upload } from 'bkui-vue';
import { describe, expect, it, vi } from 'vitest';
import { z } from 'zod';

import { baseCatalog } from '../agent';
import { type ChatXUISpec, defineUICatalog, validateUISpec } from '../catalog';
import { createGenerativeUI, GenerativeUIRenderer } from '../runtime';
import { loadBkuiCatalog } from './load-catalog';
import { createBkuiRegistry } from './vue';

const runtime = createGenerativeUI({ catalog: baseCatalog });

describe('bkui-vue 原生目录', () => {
  it('按组件库清单绑定所有顶层组件及其子组件', () => {
    expect(Object.keys(baseCatalog.components).sort()).toEqual(Object.keys(manifest.components).sort());
    const bkuiRegistry = createBkuiRegistry();
    expect(Object.keys(bkuiRegistry.components).sort()).toEqual(Object.keys(manifest.components).sort());
    expect(bkuiRegistry.components['bk.Form.FormItem']).toBeDefined();
    expect(bkuiRegistry.components['bk.Select.Option']).toBeDefined();
    expect(() => loadBkuiCatalog(manifest, { $defs: {} })).toThrow('Schema');
    expect(() =>
      createBkuiRegistry(
        {},
        {
          ...manifest,
          components: {
            Missing: { ...manifest.components['bk.Button']!, exportPath: ['Missing'] },
          },
        },
      ),
    ).toThrow('Missing');
    expect(loadBkuiCatalog({ ...manifest, version: 'next' }, schemas).version).toBe('next');
  });

  it('目录未使用或宿主已覆盖的原生组件缺失时，其他实现仍可注册', () => {
    const entry = manifest.components['bk.Button'];
    const original = entry.exportPath;
    entry.exportPath = ['Missing'];
    try {
      const button = baseCatalog.components['bk.Button']!;
      const catalog = defineUICatalog({ id: 'test', version: '1', components: { 'bk.Button': button } });
      expect(() => createGenerativeUI({ catalog })).toThrow('Missing');
      expect(() => createGenerativeUI({ catalog, components: { 'bk.Button': () => '自定义按钮' } })).not.toThrow();
      const input = defineUICatalog({
        id: 'test',
        version: '1',
        components: { 'bk.Input': baseCatalog.components['bk.Input']! },
      });
      expect(() => createGenerativeUI({ catalog: input })).not.toThrow();
    } finally {
      entry.exportPath = original;
    }
  });

  it('渲染原生属性、默认内容与具名插槽，时间线按文本显示', () => {
    const spec = {
      root: 'card',
      elements: {
        card: {
          type: 'bk.Card',
          props: { title: '发布状态', showFooter: true },
          children: ['progress', 'timeline'],
          slots: { footer: ['tag'] },
        },
        progress: { type: 'bk.Progress', props: { percent: 50 }, children: [] },
        timeline: {
          type: 'bk.Timeline',
          props: { list: [{ tag: '<b>12:00</b>', content: '<i>已发布</i>' }] },
          children: [],
        },
        tag: { type: 'bk.Tag', props: { theme: 'info' }, children: ['text'] },
        text: { type: 'bk.OverflowTitle', props: { content: '检查通过' }, children: [] },
      },
    };
    const wrapper = mount(GenerativeUIRenderer, { props: { generativeUi: runtime, spec } });
    expect(wrapper.get('.progress-text').text()).toBe('50%');
    expect(wrapper.get('.bk-card-footer').text()).toContain('检查通过');
    expect(wrapper.get('.bk-timeline-title').text()).toBe('<b>12:00</b>');
    expect(wrapper.get('.bk-timeline-content').text()).toBe('<i>已发布</i>');
    wrapper.unmount();
  });

  it('Steps 的数字插槽替换指定步骤的指示内容', async () => {
    const spec = {
      root: 'steps',
      elements: {
        steps: { type: 'bk.Steps', props: { steps: [{ title: '确认' }] }, children: [], slots: { '1': ['icon'] } },
        icon: { type: 'bk.OverflowTitle', props: { content: '第一步' }, children: [] },
      },
    };
    const warn = vi.spyOn(console, 'warn');
    try {
      const wrapper = mount(GenerativeUIRenderer, { props: { generativeUi: runtime, spec } });
      await flushPromises();
      expect(wrapper.get('.bk-step-indicator').text()).toBe('第一步');
      expect(warn).not.toHaveBeenCalledWith(expect.stringContaining('Unknown slot'));
      wrapper.unmount();
    } finally {
      warn.mockRestore();
    }
  });

  it('CodeDiff 默认提供高亮引擎，并拒绝不合法的资源 URL 和选择器', async () => {
    const spec = {
      root: 'diff',
      elements: {
        diff: { type: 'bk.CodeDiff', props: { oldContent: 'let n = 1;', newContent: 'let n = 2;' }, children: [] },
      },
    };
    const wrapper = mount(GenerativeUIRenderer, { props: { generativeUi: runtime, spec } });
    await flushPromises();
    expect(wrapper.getComponent(CodeDiff).props('hljs')).toHaveProperty('highlightElement');
    expect(wrapper.text()).toContain('let n = 2;');
    expect(baseCatalog.components['bk.CodeDiff']?.props.safeParse({ language: 'a"b' }).success).toBe(false);
    expect(baseCatalog.components['bk.Link']?.props.safeParse({ href: 'javascript:void(0)' }).success).toBe(false);
    expect(baseCatalog.components['bk.Link']?.props.safeParse({ href: '/details' }).success).toBe(true);
    expect(baseCatalog.components['bk.Input']?.props.safeParse({ precision: 20 }).success).toBe(false);
    const swiper = baseCatalog.components['bk.Swiper']?.props;
    expect(swiper.safeParse({ list: [{ url: 'images/logo.png', link: 'https://example.org/' }] }).success).toBe(true);
    expect(swiper.safeParse({ pics: [{ url: 'ok.png', link: 'javascript:void(0)' }] }).success).toBe(false);
    expect(swiper.safeParse({ list: [{ url: 'data:text/plain,a' }] }).success).toBe(false);
    wrapper.unmount();
  });

  it('表单输入写回绑定，submit 读取实时值，分享只读且每个实例独立', async () => {
    const save = vi.fn();
    const selected = ['bk.Form', 'bk.Input', 'bk.Button'];
    const catalog = defineUICatalog({
      id: 'form',
      version: '1',
      components: Object.fromEntries(selected.map(name => [name, baseCatalog.components[name]!])),
      actions: { save: { description: '保存名称', params: z.strictObject({ name: z.string().min(1) }) } },
    });
    const generativeUi = createGenerativeUI({ catalog, actions: { save } });
    const spec: ChatXUISpec = {
      root: 'form',
      state: { name: '初始值' },
      elements: {
        form: {
          type: 'bk.Form',
          props: {},
          children: ['input', 'button'],
          on: { submit: { action: 'save', params: { name: { $state: '/name' } } } },
        },
        input: { type: 'bk.Input', props: { modelValue: { $bindState: '/name' } }, children: [] },
        button: { type: 'bk.Button', props: { title: '保存', nativeType: 'submit' }, children: [] },
      },
    };
    const first = mount(GenerativeUIRenderer, { props: { generativeUi, spec } });
    const second = mount(GenerativeUIRenderer, { props: { generativeUi, spec, readonly: true } });
    expect(first.get('input').element.value).toBe('初始值');
    expect(second.get('input').attributes('disabled')).toBeDefined();
    await first.get('input').setValue('');
    await first.get('form').trigger('submit');
    await flushPromises();
    expect(save).not.toHaveBeenCalled();
    expect(first.get('[role=alert]').text()).toContain('重试');
    await first.get('input').setValue('修改后');
    await first.get('form').trigger('submit');
    await flushPromises();
    expect(save).toHaveBeenCalledExactlyOnceWith({ name: '修改后' });
    second.getComponent(Input).vm.$emit('update:modelValue', '修改被阻止');
    await second.get('form').trigger('submit');
    await second.setProps({ readonly: false });
    await second.get('form').trigger('submit');
    await flushPromises();
    expect(save).toHaveBeenLastCalledWith({ name: '初始值' });
    first.unmount();
    second.unmount();
  });

  it('上传传输由宿主提供，并遵守只读状态', async () => {
    const spec = {
      root: 'upload',
      elements: { upload: { type: 'bk.Upload', props: { theme: 'button' }, children: [] } },
    };
    expect(
      validateUISpec(baseCatalog, {
        ...spec,
        elements: { upload: { ...spec.elements.upload, props: { url: '/unapproved' } } },
      }).success,
    ).toBe(false);
    const wrapper = mount(GenerativeUIRenderer, { props: { spec, generativeUi: runtime } });
    expect(wrapper.getComponent(Upload).props('disabled')).toBe(true);
    const customRequest = vi.fn(async () => ({ code: 0 }));
    const notify = vi.fn();
    const catalog = defineUICatalog({
      id: 'attachments',
      version: '1',
      extends: [baseCatalog],
      actions: {
        received: { description: '通知宿主附件上传成功', params: z.strictObject({}) },
      },
    });
    const generativeUi = createGenerativeUI({
      catalog,
      hostProps: { 'bk.Upload': { customRequest } },
      actions: { received: notify },
    });
    const upload = { ...spec.elements.upload, on: { success: { action: 'received', params: {} } } };
    await wrapper.setProps({ generativeUi, spec: { root: 'upload', elements: { upload } } });
    const input = wrapper.get('input[type=file]');
    const file = new File(['hello'], 'sample.txt');
    Object.defineProperty(input.element, 'files', { value: [file] });
    await input.trigger('change');
    await flushPromises();
    expect(customRequest).toHaveBeenCalledOnce();
    expect(notify).toHaveBeenCalledExactlyOnceWith({});
    expect(customRequest.mock.calls[0]).toEqual([expect.objectContaining({ file })]);
    await wrapper.setProps({ readonly: true });
    expect(wrapper.getComponent(Upload).props('disabled')).toBe(true);
    await input.trigger('change');
    expect(customRequest).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });
});
