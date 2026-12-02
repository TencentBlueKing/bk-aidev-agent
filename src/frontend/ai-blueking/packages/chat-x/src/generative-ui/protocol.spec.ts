import { createRequire } from 'node:module';
import { describe, expect, it } from 'vitest';
import { z } from 'zod';

import baseSchema from '../../docs/generative-ui/card.v1.schema.json';
import catalogSchema from '../../docs/generative-ui/catalog.v1.schema.json';
import { defineUICatalog, exportAgentContract, validateUICard } from './catalog';

const catalog = defineUICatalog({
  id: 'sample',
  version: '1',
  components: {
    Panel: { description: '展示状态', props: z.strictObject({}), slots: ['default', 'status'], events: ['open'] },
  },
  actions: { show: { description: '打开详情', params: z.strictObject({}) } },
});
const panel = {
  type: 'Panel', props: {}, children: [],
  slots: { status: ['label'] }, on: { open: { action: 'show', params: {} } },
};
const elements = { panel, label: { type: 'Panel', props: {}, children: [] } };
const card = {
  protocolVersion: 1, catalog: { id: 'sample', version: '1' }, fallbackText: '状态', spec: { root: 'panel', elements },
};
function withPanel(overrides: Record<string, unknown>) {
  return { ...card, spec: { ...card.spec, elements: { ...elements, panel: { ...panel, ...overrides } } } };
}

// 使用包内 MCP SDK 随附的 Ajv，显式选择协议使用的 Draft 2020-12 方言。
const sdkRequire = createRequire(import.meta.resolve('@modelcontextprotocol/sdk/validation/ajv'));
const Ajv2020 = sdkRequire('ajv/dist/2020').default;
const ajv = new Ajv2020();
const base = ajv.compile(baseSchema);
const contract = exportAgentContract(catalog);
const business = ajv.compile(contract.schema);

describe('V1 业务目录 JSON Schema', () => {
  it('接受导出目录和内嵌的 Props Schema，拒绝缺失的动作声明和无效的属性类型', () => {
    const validate = ajv.compile(catalogSchema);
    const manifest = contract.catalog;
    expect(validate(manifest)).toBe(true);
    expect(validate({ ...manifest, actions: { show: { description: '查看详情' } } })).toBe(false);

    const panel = manifest.components.Panel!;
    const props = { ...panel.props, properties: { title: { type: 'text' } } };
    expect(validate({ ...manifest, components: { Panel: { ...panel, props } } })).toBe(false);
  });
});

describe('V1 基础卡片 JSON Schema', () => {
  it('与目录导出的 Schema 和实际校验器遵守相同的结构及边界', () => {
    const invalid = [
      { ...card, protocolVersion: '1' },
      { ...card, fallbackText: ' ' },
      { ...card, fallbackText: '字'.repeat(2049) },
      { ...card, extra: true },
      { ...card, spec: { ...card.spec, root: 'x'.repeat(129) } },
      { ...card, spec: { root: '0', elements: Object.fromEntries(Array.from({ length: 129 }, (_, i) => [i, elements.label])) } },
      withPanel({ children: ['label', 'label'] }),
      withPanel({ slots: { default: ['label'] } }),
      withPanel({ props: { nested: [{ $state: 'value' }] } }),
      withPanel({ on: { open: { action: 'show' } } }),
      withPanel({ on: { open: [{ action: 'show', params: {} }] } }),
    ];
    for (const sample of [card, { ...card, fallbackText: '字'.repeat(2048) }]) {
      expect(base(sample)).toBe(true);
      expect(business(sample)).toBe(true);
      expect(validateUICard(catalog, sample).success).toBe(true);
    }
    for (const sample of invalid) {
      expect(base(sample)).toBe(false);
      expect(business(sample)).toBe(false);
      expect(validateUICard(catalog, sample).success).toBe(false);
    }
  });

  it('由业务目录检查组件和事件的名称，由运行时检查跨节点引用', () => {
    for (const sample of [
      withPanel({ type: 'OtherPanel' }),
      withPanel({ slots: { footer: ['label'] } }),
      withPanel({ on: { press: { action: 'show', params: {} } } }),
      withPanel({ on: { open: { action: 'otherAction', params: {} } } }),
    ]) {
      expect(base(sample)).toBe(true);
      expect(business(sample)).toBe(false);
    }
    const dangling = withPanel({ slots: { status: ['missing'] } });
    expect(base(dangling)).toBe(true);
    expect(business(dangling)).toBe(true);
    expect(validateUICard(catalog, dangling).success).toBe(false);
  });
});
