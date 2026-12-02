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
import { createHash } from 'node:crypto';
import { describe, expect, it } from 'vitest';
import { z } from 'zod';

import monitorSchema from '../../playground/generative-ui/card.schema.json';
import { monitorDefinition } from '../../playground/generative-ui/monitor-definition.mts';
import MarkdownIt from '../markdown-it/index';
import { bkuiCatalog } from './bkui/catalog';
import {
  type ChatXUICardV1,
  defineUICatalog,
  exportAgentContract,
  getCardFallbackText,
  validateUICard,
} from './catalog';

const catalog = defineUICatalog({
  id: 'monitor',
  version: '1',
  extends: [bkuiCatalog],
  components: {
    'monitor.Panel': {
      description: '在页脚展示操作',
      props: z.strictObject({ count: z.number() }),
      slots: ['footer'],
      example: { count: 2 },
    },
  },
  actions: { 'monitor.open': { description: '打开告警', params: z.strictObject({ id: z.string() }) } },
});

function card(): ChatXUICardV1 {
  return {
    protocolVersion: 1,
    catalog: { id: 'monitor', version: '1' },
    fallbackText: '有 2 个告警',
    spec: {
      root: 'panel',
      elements: {
        panel: { type: 'monitor.Panel', props: { count: 2 }, children: [], slots: { footer: ['open'] } },
        open: {
          type: 'bk.Button',
          props: { label: '查看' },
          children: [],
          on: { press: { action: 'monitor.open', params: { id: 'A1' } } },
        },
      },
    },
  };
}

describe('生成式 UI 目录', () => {
  it('发布的监控示例 Schema 与当前目录导出结果一致', () => {
    const monitorCatalog = defineUICatalog({ ...monitorDefinition, extends: [bkuiCatalog] });
    expect(exportAgentContract(monitorCatalog).schema).toEqual(monitorSchema);
  });

  it('内置目录同一版本导出的 Agent 契约保持稳定', () => {
    const { catalog: manifest, schema } = exportAgentContract(bkuiCatalog);
    // 指纹覆盖所有属性类型、枚举、事件、插槽及协议字段。发生变更时按新版本审核快照。
    const fingerprint = createHash('sha256')
      .update(JSON.stringify({ catalog: manifest, schema }))
      .digest('hex')
      .slice(0, 16);
    const summary = Object.entries(manifest.components).map(
      ([name, component]) => `${name}(${Object.keys(component.props.properties ?? {}).join(', ')})`,
    );
    expect({ [`${manifest.id}@${manifest.version}`]: { fingerprint, summary } }).toEqual({
      'bkui@1': {
        fingerprint: '53358da01e784b90',
        summary: [
          'bk.Card(title)',
          'bk.Alert(title, theme)',
          'bk.Tag(label, theme)',
          'bk.Table(columns, rows)',
          'bk.Button(label, theme)',
        ],
      },
    });
  });

  it('从目录导出 JSON Schema 和带顶层 generative_ui 围栏的 Markdown 回复示例', () => {
    const sample = card();
    expect(validateUICard(catalog, sample)).toEqual({ success: true, data: sample });
    const exported = exportAgentContract(catalog, { exampleCard: sample });
    const md = new MarkdownIt();
    for (const [contract, expected] of [[exported, sample], [exportAgentContract(catalog), undefined]] as const) {
      const fences = md.parse(contract.prompt, {}).filter(token => token.type === 'fence');
      expect(fences).toHaveLength(1);
      const [fence] = fences;
      expect(fence).toMatchObject({ info: 'generative_ui', level: 0 });
      const example = JSON.parse(fence!.content);
      expect(validateUICard(catalog, example).success).toBe(true);
      if (expected) expect(example).toEqual(expected);
    }
    const contract = JSON.parse(JSON.stringify(exported));
    expect(contract.catalog.components['monitor.Panel'].props.properties.count.type).toBe('number');
    const branches = contract.schema.properties.spec.properties.elements.additionalProperties.oneOf;
    const panel = branches.find(
      (entry: { properties: { type: { const: string } } }) => entry.properties.type.const === 'monitor.Panel',
    );
    expect(panel.properties.props.properties.count.type).toBe('number');
    expect(panel.properties.slots.properties.footer.type).toBe('array');
    expect(panel.properties.on.additionalProperties).toBe(false);
    expect(contract.catalog.actions['monitor.open'].params.required).toEqual(['id']);
  });

  it('拒绝不属于目录的字段、无效引用和动态表达式，并保留纯文本降级摘要', () => {
    const invalid = [
      (c: ChatXUICardV1) => {
        c.catalog.version = '2';
      },
      (c: ChatXUICardV1) => {
        c.spec.elements.panel!.props = { count: '2' };
      },
      (c: ChatXUICardV1) => {
        c.spec.elements.panel!.props.innerHTML = '<b>ok</b>';
      },
      (c: ChatXUICardV1) => {
        c.spec.elements.panel!.slots = { header: ['open'] };
      },
      (c: ChatXUICardV1) => {
        c.spec.elements.panel!.children = ['open'];
      },
      (c: ChatXUICardV1) => {
        c.spec.elements.open!.on!.press!.params.id = 2;
      },
      (c: ChatXUICardV1) => {
        c.spec.elements.open!.on!.press!.action = 'unknown';
      },
      (c: ChatXUICardV1) => {
        c.spec.elements.open!.on!.click = c.spec.elements.open!.on!.press!;
      },
      (c: ChatXUICardV1) => {
        c.spec.elements.panel!.slots!.footer = ['panel'];
      },
      (c: ChatXUICardV1) => {
        c.spec.elements.panel!.slots!.footer = ['open', 'open'];
      },
      (c: ChatXUICardV1) => {
        c.spec.elements.panel!.slots!.footer = ['missing'];
      },
      (c: ChatXUICardV1) => {
        c.spec.root = 'open';
      },
      (c: ChatXUICardV1) => {
        c.spec.elements.open!.props = { label: { $state: '/user' } };
      },
      (c: ChatXUICardV1) => {
        Object.assign(c.spec.elements.panel!, { watch: {} });
      },
    ];
    for (const mutate of invalid) {
      const input = card();
      mutate(input);
      expect(validateUICard(catalog, input).success).toBe(false);
    }
    const input = card();
    Object.assign(input.spec.elements, { extra: JSON.parse('{"__proto__":{}}') });
    expect(validateUICard(catalog, input).success).toBe(false);
    expect(getCardFallbackText(input)).toBe(input.fallbackText);
    expect(getCardFallbackText({ fallbackText: 10 })).toBe('');
  });

  it('在注册时拒绝冲突名称、保留动作和特殊 Vue 属性', () => {
    expect(() => defineUICatalog({ id: 'dup', version: '1', extends: [bkuiCatalog, catalog] })).toThrow(/重复/);
    for (const key of ['onClick', 'onclick', 'onerror', '.innerHTML', '^onclick', 'ref']) {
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
    expect(() => exportAgentContract(custom)).toThrow(/exampleCard/);
    expect(() => exportAgentContract(custom, { exampleCard: card() })).toThrow(/无效/);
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
