/// <reference types="node" />
import { createRequire } from 'node:module';
import { resolveActionParam, resolveElementProps } from '@json-render/core';
import { describe, expect, it } from 'vitest';
import { z } from 'zod';

import baseSchema from '../../docs/generative-ui/spec.schema.json';
import catalogSchema from '../../docs/generative-ui/catalog.schema.json';
import { defineUICatalog, exportAgentContract, validateUIActionParams, validateUIProps, validateUISpec, validateUIState } from './catalog';

const catalog = defineUICatalog({
  id: 'sample', version: '1',
  components: {
    Panel: {
      description: '展示状态', props: z.strictObject({ count: z.number().int(), metadata: z.unknown().optional() }),
      slots: ['default', 'status'], slotPatterns: ['^[1-9][0-9]*$'], events: ['open'], example: { count: 1 },
    },
  },
  actions: { show: { description: '查看数量', params: z.strictObject({ count: z.number().int() }) } },
});
const countPath = '/result~1list/0/score~0value';
const read = { $state: countPath };
const panel = {
  type: 'Panel', props: { count: { $bindState: countPath } }, children: [],
  slots: { status: ['label'] }, on: { open: { action: 'show', params: { count: read } } },
};
const state = { 'result/list': [{ 'score~value': 2 }] };
const elements = { panel, label: { type: 'Panel', props: { count: read }, children: [] } };
const spec = { root: 'panel', elements, state };
function withPanel(fields: Record<string, unknown>) {
  return { ...spec, elements: { ...elements, panel: { ...panel, ...fields } } };
}

const sdkRequire = createRequire(import.meta.resolve('@modelcontextprotocol/sdk/validation/ajv'));
const Ajv2020 = sdkRequire('ajv/dist/2020').default;
const ajv = new Ajv2020();
const base = ajv.compile(baseSchema);
const contract = exportAgentContract(catalog);
const business = ajv.compile(contract.schema);

describe('业务目录和 spec 的跨语言契约', () => {
  it('用业务目录元 Schema 校验发布的组件和动作声明', () => {
    const validate = ajv.compile(catalogSchema);
    expect(validate(contract.catalog)).toBe(true);
    expect(validate({ ...contract.catalog, actions: { show: { description: '查看详情' } } })).toBe(false);
  });

  it('在目录中发布动态插槽规则，JSON 数字键仅接受符合规则的名称', () => {
    expect(contract.catalog.components.Panel!.slotPatterns).toEqual(['^[1-9][0-9]*$']);
    for (const name of ['1', '12', 'status', '0', '01', '3.5', 'unknown', 'default']) {
      const input = JSON.parse(JSON.stringify(withPanel({ slots: { [name]: ['label'] } })));
      const valid = ['1', '12', 'status'].includes(name);
      expect(business(input), name).toBe(valid);
      expect(validateUISpec(catalog, input).success, name).toBe(valid);
    }
  });

  it('两个 Schema 和运行时均接受裸 spec，拒绝旧消息外层与非法字段', () => {
    for (const validate of [base, business, (input: unknown) => validateUISpec(catalog, input).success]) {
      expect(validate(spec)).toBe(true);
      for (const invalid of [
        { protocolVersion: 1, catalog: { id: 'sample', version: '1' }, fallbackText: '摘要', spec },
        { ...spec, extra: true }, { ...spec, root: 'x'.repeat(129) },
        withPanel({ children: ['label', 'label'] }), withPanel({ slots: { default: ['label'] } }),
        withPanel({ props: { count: 1, metadata: [{ $state: countPath }] } }),
        withPanel({ props: { count: 1, metadata: [{ __v_isVNode: true }] } }),
        withPanel({ props: { count: { ...read, additional: true } } }),
        withPanel({ on: { open: { action: 'show', params: { count: { $bindState: countPath } } } } }),
        { ...spec, state: { innerHTML: 'text' } }, { ...spec, state: { child: read } },
        ...['/', '', 'local', '/__proto__', '/a/constructor/b', '/$x', '/a~2', '/x//y'].map(path =>
          withPanel({ props: { count: { $state: path } } })),
      ]) expect(validate(invalid)).toBe(false);
    }
  });

  it('按组件和动作限制字段类型，在运行时验证初始值、规范数组下标与引用树', () => {
    for (const sample of [
      withPanel({ type: 'OtherPanel' }), withPanel({ props: { count: '2' } }),
      withPanel({ slots: { footer: ['label'] } }),
      withPanel({ on: { open: { action: 'show', params: { count: '2' } } } }),
    ]) {
      expect(base(sample)).toBe(true);
      expect(business(sample)).toBe(false);
      expect(validateUISpec(catalog, sample).success).toBe(false);
    }
    for (const sample of [
      { ...spec, state: {} }, { ...spec, state: { 'result/list': [{ 'score~value': 'wrong' }] } },
      withPanel({ slots: { status: ['missing'] } }),
      ...['0other', '00', 'length'].map(key =>
        withPanel({ props: { count: { $state: '/result~1list/' + key + '/score~0value' } } })),
    ]) {
      expect(business(sample)).toBe(true);
      expect(validateUISpec(catalog, sample).success).toBe(false);
    }
  });

  it('允许未填完的表单渲染和编辑，仅在执行时检查依赖状态的动作参数', () => {
    const draft = { ...spec, state: { ...state, draft: '' }, elements: {
      ...elements, panel: { ...panel, on: { open: { action: 'show', params: { count: { $state: '/draft' } } } } },
    } };
    const result = validateUISpec(catalog, draft);
    expect(result.success).toBe(true);
    if (!result.success) throw new Error(result.error);
    expect(validateUIState(catalog, result.data, { ...state, draft: '' }).success).toBe(true);
    expect(validateUIState(catalog, result.data, state).success).toBe(false);
    expect(validateUIState(catalog, result.data, { 'result/list': [{ 'score~value': 'x' }], draft: '' }).success).toBe(false);
    expect(validateUIActionParams(catalog, 'show', { count: '' }).success).toBe(false);
    expect(validateUIActionParams(catalog, 'show', { count: 3 }).success).toBe(true);
  });

  it('保留表达式供 Vue 在交互时读取最新值，校验渲染器与动作处理器的实际入参', () => {
    expect(validateUISpec(catalog, spec)).toEqual({ success: true, data: spec });
    const ctx = { stateModel: { 'result/list': [{ 'score~value': 7 }] } };
    const props = resolveElementProps(panel.props, ctx);
    const params = { count: resolveActionParam(read, ctx) };
    expect(validateUIProps(catalog, 'Panel', props)).toEqual({ success: true, data: { count: 7 } });
    expect(validateUIActionParams(catalog, 'show', params)).toEqual({ success: true, data: { count: 7 } });
    expect(validateUIProps(catalog, 'Panel', { count: 'wrong' }).success).toBe(false);
    expect(validateUIActionParams(catalog, 'show', { count: read }).success).toBe(false);
  });
});
