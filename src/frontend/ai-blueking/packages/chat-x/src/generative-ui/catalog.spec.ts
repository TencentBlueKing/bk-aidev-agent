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
import { createRequire } from 'node:module';
import { describe, expect, it } from 'vitest';
import { z } from 'zod';

import MarkdownIt from '../markdown-it/index';
import { type ChatXUISpec, defineUICatalog, exportAgentContract, validateUISpec } from './catalog';
import { GENERATIVE_UI_FENCE } from './protocol';

const base = defineUICatalog({
  id: 'base', version: '1',
  components: {
    Button: { description: '打开详情', props: z.strictObject({ label: z.string() }), events: ['press'], example: { label: '查看' } },
  },
});
const catalog = defineUICatalog({
  id: 'monitor', version: '1', extends: [base],
  components: {
    'monitor.Panel': {
      description: '在页脚展示操作', props: z.strictObject({ count: z.number() }), slots: ['footer'], example: { count: 2 },
    },
  },
  actions: { 'monitor.open': { description: '打开告警', params: z.strictObject({ id: z.string() }) } },
});

function spec(): ChatXUISpec {
  return {
    root: 'panel',
    elements: {
      panel: { type: 'monitor.Panel', props: { count: 2 }, children: [], slots: { footer: ['open'] } },
      open: { type: 'Button', props: { label: '查看' }, children: [], on: { press: { action: 'monitor.open', params: { id: 'A1' } } } },
    },
  };
}

describe('生成式 UI 目录', () => {
  it('为继承后的目录生成完整 spec 示例、正文围栏和按组件分支的 Schema', () => {
    const sample = spec();
    expect(validateUISpec(catalog, sample)).toEqual({ success: true, data: sample });
    const exported = exportAgentContract(catalog, { exampleSpec: sample });
    const md = new MarkdownIt();
    for (const [contract, expected] of [[exported, sample], [exportAgentContract(catalog), undefined]] as const) {
      const fences = md.parse(contract.prompt, {}).filter(token => token.type === 'fence');
      expect(fences).toHaveLength(1);
      expect(fences[0]).toMatchObject({ info: GENERATIVE_UI_FENCE, level: 0 });
      const example = JSON.parse(fences[0]!.content);
      expect(validateUISpec(catalog, example).success).toBe(true);
      if (expected) expect(example).toEqual(expected);
    }
    const output = JSON.parse(JSON.stringify(exported));
    expect(output.catalog.components['monitor.Panel'].props.properties.count.type).toBe('number');
    expect(output.catalog.components.Button.events).toEqual(['press']);
    expect(output.catalog.actions['monitor.open'].params.required).toEqual(['id']);
    const sdkRequire = createRequire(import.meta.resolve('@modelcontextprotocol/sdk/validation/ajv'));
    const Ajv2020 = sdkRequire('ajv/dist/2020').default;
    const validate = new Ajv2020().compile(output.schema);
    expect(validate(sample)).toBe(true);
    sample.elements.panel!.props.count = '两条';
    expect(validate(sample)).toBe(false);
  });

  it('拒绝不属于目录的字段、无效引用和超限数据', () => {
    const invalid = [
      (s: ChatXUISpec) => { s.elements.panel!.props = { count: '2' }; },
      (s: ChatXUISpec) => { s.elements.panel!.props.innerHTML = '<b>ok</b>'; },
      (s: ChatXUISpec) => { s.elements.panel!.slots = { header: ['open'] }; },
      (s: ChatXUISpec) => { s.elements.panel!.children = ['open']; },
      (s: ChatXUISpec) => { s.elements.open!.on!.press!.params.id = 2; },
      (s: ChatXUISpec) => { s.elements.open!.on!.press!.action = 'unknown'; },
      (s: ChatXUISpec) => { s.elements.open!.on!.click = s.elements.open!.on!.press!; },
      (s: ChatXUISpec) => { s.elements.panel!.slots!.footer = ['panel']; },
      (s: ChatXUISpec) => { s.elements.panel!.slots!.footer = ['open', 'open']; },
      (s: ChatXUISpec) => { s.elements.panel!.slots!.footer = ['missing']; },
      (s: ChatXUISpec) => { s.root = 'open'; },
      (s: ChatXUISpec) => { s.elements.open!.props = { label: { $state: '/missing' } }; },
      (s: ChatXUISpec) => { Object.assign(s.elements.panel!, { watch: {} }); },
      (s: ChatXUISpec) => { s.state = JSON.parse('{"__proto__":{}}'); },
      (s: ChatXUISpec) => { s.state = { data: 'x'.repeat(131073) }; },
      (s: ChatXUISpec) => { s.state = { data: Array(16384).fill(null) }; },
    ];
    for (const mutate of invalid) {
      const input = spec();
      mutate(input);
      expect(validateUISpec(catalog, input).success).toBe(false);
    }
  });

  it('在注册时拒绝冲突名称、保留动作和特殊 Vue 属性', () => {
    expect(() => defineUICatalog({ id: 'dup', version: '1', extends: [base, catalog] })).toThrow(/重复/);
    for (const key of ['onClick', 'onclick', 'onerror', '.innerHTML', '^onclick', 'ref', '__v_isVNode']) {
      expect(() =>
        defineUICatalog({
          id: 'bad',
          version: '1',
          components: {
            Widget: { description: '', props: z.object({ [key]: z.string() }) },
          },
        }),
      ).toThrow(/保留属性/);
    }
    expect(() =>
      defineUICatalog({
        id: 'bad',
        version: '1',
        actions: {
          setState: { description: '', params: z.object({}) },
        },
      }),
    ).toThrow(/保留/);
  });

  it('导出时要求一个合法示例，显式示例必须通过当前目录校验', () => {
    const custom = defineUICatalog({
      id: 'demo',
      version: '2',
      components: {
        Label: { description: '标签', props: z.object({ name: z.string() }) },
      },
    });
    expect(() => exportAgentContract(custom)).toThrow(/exampleSpec/);
    expect(() => exportAgentContract(custom, { exampleSpec: spec() })).toThrow(/无效/);
  });

  it('组件属性和动作参数在目录注册时拒绝标准 JSON Schema 无法表示的解析行为', () => {
    for (const field of [
      z.string().default('example'),
      z.number().catch(0),
      z.coerce.number(),
      z.string().trim(),
      z.string().transform(name => ({ $state: name })),
      z.preprocess(Number, z.number()),
      z.string().refine(value => value !== 'private'),
    ]) {
      const nested = z.strictObject({ rows: z.array(z.strictObject({ value: field.optional() })) });
      expect(() =>
        defineUICatalog({
          id: 'test',
          version: '1',
          components: {
            Item: { description: '业务条目', props: nested },
          },
        }),
      ).toThrow(/可移植/);
      expect(() =>
        defineUICatalog({
          id: 'test',
          version: '1',
          actions: {
            update: { description: '更新条目', params: nested },
          },
        }),
      ).toThrow(/可移植/);
    }
  });
});
