import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import test from 'node:test';

// 走 Node 的 npm 子路径解析，覆盖 Agent 读取公开 JSON 的入口。
const require = createRequire(import.meta.url);
const catalog = require('@blueking/chat-x/generative-ui/catalog.json');
const schema = require('@blueking/chat-x/generative-ui/components.schema.json');
const components = catalog.components;

test('基础目录记录的 BKUI 版本与运行时依赖一致', () => {
  assert.equal(catalog.bkuiVersion, require('../package.json').dependencies['bkui-vue']);
  assert.equal(catalog.bkuiVersion, require('bkui-vue/package.json').version);
});

test('每条公开组件路径具有唯一的属性定义与校验分支', () => {
  assert.equal(catalog.id, 'chat-x');
  const branches = new Map(schema.oneOf.map(node => [node.properties.type.const, node.properties.props.$ref]));
  assert.equal(branches.size, schema.oneOf.length);
  assert.equal(branches.size, Object.keys(components).length);
  assert.equal(Object.keys(schema.$defs).length, branches.size);
  for (const [name, component] of Object.entries(components)) {
    assert.equal(name, 'bk.' + component.exportPath.join('.'));
    assert.equal(component.props, '#/$defs/' + name.slice(3));
    assert.equal(component.props, branches.get(name));
    assert.ok(Object.hasOwn(schema.$defs, name.slice(3)));
    assert.equal(Object.hasOwn(component, 'source'), false);
    assert.equal(schema.$defs[name.slice(3)].additionalProperties, false);
  }
  assert.deepEqual(components['bk.Select.Option'].exportPath, ['Select', 'Option']);
  assert.deepEqual(components['bk.Button.ButtonGroup'].exportPath, ['Button', 'ButtonGroup']);
  assert.deepEqual(Object.keys(catalog.nonComponents).sort(), ['$bkPopover', 'InfoBox', 'Message', 'Notify', 'scrollbar']);
  for (const name of Object.keys(catalog.nonComponents)) assert.equal(components['bk.'+name], undefined);
});

test('保留原生属性、插槽、事件，分离宿主运行时能力', () => {
  const defs = schema.$defs;
  assert.equal(defs.Input.properties.modelValue.anyOf.some(s => s.type === 'string'), true);
  assert.equal(defs.Input.properties.precision.exclusiveMaximum, 20);
  assert.equal(defs.Input.properties.prefixIcon.type, 'string');
  assert.equal(defs.Input.properties.suffixIcon.type, 'string');
  assert.equal(defs.Button.properties.text.type, 'boolean');
  assert.deepEqual([...defs.Button.properties.theme.enum].sort(), ['danger', 'primary', 'success', 'warning']);
  assert.equal(defs.Button.properties.nativeType.default, 'button');
  assert.equal(defs.Switcher.properties.onText.type, 'string');
  assert.ok(components['bk.Input'].events.includes('update:modelValue'));
  assert.ok(components['bk.Table'].slots.includes('expandCell'));
  assert.ok(components['bk.Tree'].slots.includes('node'));
  assert.ok(components['bk.Transfer'].slots.includes('right-header'));
  assert.ok(defs.Dialog.properties.isShow);
  assert.ok(defs.Table.properties.data);
  assert.equal(defs.Timeline.properties.list.items.required, undefined);
  assert.equal(defs.Timeline.properties.list.items.properties.icon, undefined);
  assert.equal(defs.Timeline.properties.list.items.properties.content.type, 'string');
  assert.equal(defs.Table.properties.rows, undefined);
  assert.deepEqual(components['bk.CodeDiff'].requiredHostProps, ['hljs']);
  assert.equal(defs.CodeDiff.properties.hljs, undefined);
  assert.ok(components['bk.Upload'].hostProps.includes('customRequest'));
  assert.ok(components['bk.Upload'].hostProps.includes('url'));
  assert.equal(defs.Upload.properties.url, undefined);
});
