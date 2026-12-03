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
import { z } from 'zod';

import specSchema from '../../docs/generative-ui/spec.schema.json';
import { GENERATIVE_UI_FENCE } from './protocol';

export interface ChatXUISpec {
  root: string;
  state?: Record<string, unknown>;
  elements: Record<string, {
    children: string[];
    on?: Record<string, { action: string; params: Record<string, unknown> }>;
    props: Record<string, unknown>;
    slots?: Record<string, string[]>;
    type: string;
  }>;
}

export interface UIActionDefinition {
  description: string;
  params: z.ZodObject;
}

export interface UICatalog {
  actions: Record<string, UIActionDefinition>;
  components: Record<string, UIComponentDefinition>;
  id: string;
  version: string;
}

export interface UIComponentDefinition {
  description: string;
  events?: readonly string[];
  example?: Record<string, unknown>;
  props: z.ZodObject;
  slots?: readonly string[];
  slotPatterns?: readonly string[];
}

const maxNodes = 128;
const maxTreeDepth = 24;
const pointer = z.string().max(specSchema.$defs.pointer.maxLength).regex(new RegExp(specSchema.$defs.pointer.pattern));
const readState = z.strictObject({ $state: pointer });
const bindState = z.strictObject({ $bindState: pointer });
const elementId = z.string().min(1).max(128);
const childIds = z.array(elementId).max(maxNodes).meta({ uniqueItems: true });
// json-render 会执行 $ 前缀的表达式，还会把对象成员复制到普通 JavaScript 对象。
const unsafeKey = new RegExp(specSchema.$defs.safeKey.not.pattern);
// Vue 的 "."、"^" 前缀可强制写入 DOM；小写 HTML 事件属性同样需要拦截。
const unsafeVueProp =
  /^(?:key|ref|ref_for|ref_key|textContent|is|isCustomElement)$/i;
const unsafeDataKey = new RegExp(specSchema.$defs.safeDataKey.allOf[1]!.not!.pattern);
const builtInActions = new Set(['setState', 'pushState', 'removeState', 'validateForm', 'push', 'pop']);

type InheritedDefinitions<
  Parents extends readonly UICatalog[],
  K extends 'actions' | 'components',
> = Parents extends readonly [infer Head extends UICatalog, ...infer Tail extends readonly UICatalog[]]
  ? Head[K] & InheritedDefinitions<Tail, K>
  : {};

/** Vue 组件由宿主绑定，纯目录可在 Node Agent 中独立导出。 */
export function defineUICatalog<
  const Parents extends readonly UICatalog[] = [],
  const Components extends UICatalog['components'] = {},
  const Actions extends UICatalog['actions'] = {},
>(input: {
  actions?: Actions;
  components?: Components;
  extends?: Parents;
  id: string;
  version: string;
}): {
  actions: Actions & InheritedDefinitions<Parents, 'actions'>;
  components: Components & InheritedDefinitions<Parents, 'components'>;
  id: string;
  version: string;
};

export function defineUICatalog(input: {
  actions?: UICatalog['actions'];
  components?: UICatalog['components'];
  extends?: readonly UICatalog[];
  id: string;
  version: string;
}): UICatalog {
  if (!input.id.trim() || !input.version.trim()) throw new Error('UI 目录必须包含 id 和 version');
  const components: UICatalog['components'] = Object.create(null);
  const actions: UICatalog['actions'] = Object.create(null);
  for (const source of [...(input.extends ?? []), input]) {
    for (const [name, definition] of Object.entries(source.components ?? {})) {
      assertName(name);
      if (components[name]) throw new Error(`重复的 UI 组件 "${name}"`);
      for (const [key, field] of Object.entries(definition.props.shape)) {
        // Switcher 的 onText 是开关文案。只允许显式声明为字符串。
        if (key === 'onText' && z.toJSONSchema(field as z.ZodType, { io: 'input' }).type !== 'string') {
          throw new Error(`组件 "${name}" 的 onText 必须为字符串`);
        }
        if (unsafeVueProp.test(key) || unsafeDataKey.test(key) || unsafeKey.test(key)) throw new Error(`组件 "${name}" 声明了保留属性 "${key}"`);
      }
      for (const key of [...(definition.slots ?? []), ...(definition.events ?? [])]) assertName(key);
      const slotPatterns = definition.slotPatterns;
      for (const pattern of slotPatterns ?? []) {
        if (!pattern) throw new Error(`组件 "${name}" 的插槽匹配规则不能为空`);
        new RegExp(pattern);
      }
      const props = contractObject(definition.props, name);
      const example = definition.example;
      if (example) {
        assertLiteralJSON(example);
        props.parse(example);
      }
      components[name] = Object.freeze({
        description: definition.description,
        props,
        slots: Object.freeze([...(definition.slots ?? [])]),
        ...(slotPatterns?.length ? { slotPatterns: Object.freeze([...slotPatterns]) } : {}),
        events: Object.freeze([...(definition.events ?? [])]),
        ...(example ? { example } : {}),
      });
    }
    for (const [name, definition] of Object.entries(source.actions ?? {})) {
      assertName(name);
      if (actions[name] || builtInActions.has(name)) throw new Error(`重复或保留的 UI 动作 "${name}"`);
      actions[name] = Object.freeze({
        description: definition.description,
        params: contractObject(definition.params, name),
      });
    }
  }
  return Object.freeze({
    id: input.id,
    version: input.version,
    components: Object.freeze(components),
    actions: Object.freeze(actions),
  });
}

export function exportAgentContract(
  catalog: UICatalog,
  options: { exampleSpec?: ChatXUISpec } = {},
) {
  const toSchema = (schema: z.ZodType) => z.toJSONSchema(schema, { io: 'input' });
  const components = Object.fromEntries(
    Object.entries(catalog.components).map(([name, component]) => [
      name,
      { ...component, props: toSchema(component.props) },
    ]),
  );
  const actions = Object.fromEntries(
    Object.entries(catalog.actions).map(([name, action]) => [name, { ...action, params: toSchema(action.params) }]),
  );
  let example = options.exampleSpec;
  if (!example) {
    const entry = Object.entries(catalog.components).find(
      ([, component]) => component.example !== undefined || component.props.safeParse({}).success,
    );
    if (entry) {
      const [type, component] = entry;
      example = { root: 'content', elements: { content: { type, props: component.example ?? {}, children: [] } } };
    }
  }
  if (!example) throw new Error('请为组件提供 example 或在导出契约时传入 exampleSpec');
  const result = validateUISpec(catalog, example);
  if (!result.success) throw new Error(`无效的 Agent spec 示例：${result.error}`);
  const prompt = [
    `在 Markdown 正文中说明结果，每份 UI 使用一个独立的顶层 ${GENERATIVE_UI_FENCE} 代码块。块内输出完整的 JSON 对象 {root,elements,state?}。`,
    '元素包含 type、props 和 children。具名插槽使用 slots，名称须在组件 slots 中声明或符合 slotPatterns，事件绑定使用 on:{事件:{action:动作名,params:参数对象}}。',
    '属性可以直接读取 {"$state":"/字段"}，可编辑属性使用 {"$bindState":"/字段"}；动作参数使用 {"$state":"/字段"} 读取执行时的值。仅在 props 或 params 的直接字段上使用引用；所有路径须在初始 state 中存在，属性值须符合组件类型。',
    `root、children 和 slots 引用的节点必须组成单根树，每个节点只出现一次。最多 ${maxNodes} 个节点、${maxTreeDepth} 层，叶节点 children 为 []。`,
    `使用目录中声明的组件和动作，业务数据取自用户或工具结果。目录：${JSON.stringify({ components, actions })}`,
    '', '示例结果如下。', '', '```' + GENERATIVE_UI_FENCE, JSON.stringify(example, null, 2), '```',
  ].join('\n');
  // 业务分支约束字面属性的类型；通用 spec 同时限制 unknown、record 内的保留键和表达式位置。
  const scoped = z.toJSONSchema(buildSpecSchema(catalog), { io: 'input', reused: 'ref' });
  const schema = {
    ...scoped,
    // 通用结构使用自己的 $id 解析局部引用，业务 Zod 分支的 $defs 可独立复用。
    allOf: [specSchema],
  };
  return { catalog: { id: catalog.id, version: catalog.version, components, actions }, schema, prompt };
}
/** 宿主声明 unknown 类型的属性时，仍应限制其内容为 JSON 字面量。 */
function assertLiteralJSON(value: unknown, spec = false) {
  let size = 0;
  let count = 0;
  const path: string[] = [];
  function visit(node: unknown) {
    if (++count > 16384 || path.length > 32) throw new Error('数据超过大小或深度限制');
    if (typeof node === 'string') size += node.length;
    if (size > 131072) throw new Error('数据过大');
    if (node === null || typeof node === 'string' || typeof node === 'boolean' || Number.isFinite(node)) return;
    if (Array.isArray(node)) {
      for (let index = 0; index < node.length; index++) {
        path.push(String(index));
        visit(node[index]);
        path.pop();
      }
      return;
    }
    if (typeof node !== 'object' || ![Object.prototype, null].includes(Object.getPrototypeOf(node))) {
      throw new Error('仅支持 JSON 字面量');
    }
    const payload = !spec || path[0] === 'state' || (path[0] === 'elements'
      && (path[2] === 'props' || (path[2] === 'on' && path[4] === 'params')));
    const namedSlots = spec && path.length === 3 && path[0] === 'elements' && path[2] === 'slots';
    const entries = Object.entries(node);
    for (const [key, item] of entries) {
      if (namedSlots && (key === 'default' || !key.trim())) throw new Error('默认插槽应使用 children，其余插槽需要名称');
      if (payload && key === 'onText' && typeof item !== 'string') {
        const prop = spec && path[0] === 'elements' && path.length === 3 && path[2] === 'props';
        const param = spec && path[0] === 'elements' && path.length === 5 && path[2] === 'on' && path[4] === 'params';
        if ((!prop && !param) || !item || typeof item !== 'object'
          || !(Object.hasOwn(item, '$state') || (prop && Object.hasOwn(item, '$bindState')))) {
          throw new Error('onText 必须为字符串');
        }
      }
      if (payload && unsafeDataKey.test(key)) throw new Error(`数据包含保留属性 "${key}"`);
      if (unsafeKey.test(key)) {
        const prop = path.length === 4 && path[2] === 'props';
        const param = path.length === 6 && path[2] === 'on' && path[4] === 'params';
        const reference = (prop && (key === '$state' || key === '$bindState')) || (param && key === '$state');
        if (!spec || path[0] !== 'elements' || entries.length !== 1 || !reference || !pointer.safeParse(item).success) {
          throw new Error(`不支持的属性或状态引用 "${key}"`);
        }
      }
      size += key.length;
      path.push(key);
      visit(item);
      path.pop();
    }
  }
  visit(value);
}

function assertName(name: string) {
  if (!name.trim() || unsafeKey.test(name)) throw new Error(`无效的 UI 目录名称 "${name}"`);
}

function assertTree({ root, elements }: ChatXUISpec) {
  const count = Object.keys(elements).length;
  if (count > maxNodes) throw new Error('界面节点过多');
  const visited = new Set<string>();
  function visit(id: string, depth: number) {
    if (!Object.hasOwn(elements, id)) throw new Error(`界面引用了未知节点 "${id}"`);
    if (depth > maxTreeDepth || visited.has(id)) throw new Error('界面节点必须组成有界的单根树');
    visited.add(id);
    const element = elements[id]!;
    for (const refs of [element.children, ...Object.values(element.slots ?? {})]) {
      for (const ref of refs) visit(ref, depth + 1);
    }
  }
  visit(root, 1);
  if (visited.size !== count) throw new Error('界面包含游离节点');
}

// 上游多组件目录允许任意 props。按 type 和 action 分派，Agent 和前端校验共用这份约束。
function buildSpecSchema(catalog: UICatalog) {
  const propReference = z.union([readState, bindState]);
  const fieldsWithReferences = (schema: z.ZodObject, reference: z.ZodType) => z.strictObject(Object.fromEntries(
    Object.entries(schema.shape).map(([key, field]) => [key, z.union([reference, field as z.ZodType])]),
  ));
  const [firstAction, ...otherActions] = Object.entries(catalog.actions).map(([name, action]) =>
    z.strictObject({ action: z.literal(name), params: fieldsWithReferences(action.params, readState) }),
  );
  const binding = firstAction ? z.discriminatedUnion('action', [firstAction, ...otherActions]) : z.never();
  const [firstElement, ...otherElements] = Object.entries(catalog.components).map(([name, component]) => {
    const slots = component.slots ?? [];
    return z.strictObject({
      type: z.literal(name),
      props: fieldsWithReferences(component.props, propReference),
      children: slots.includes('default') ? childIds : z.array(elementId).max(0),
      slots: slotFields(component),
      on: optionalFields(component.events ?? [], binding),
    });
  });
  return z.strictObject({
    root: elementId,
    elements: z.record(elementId, firstElement ? z.discriminatedUnion('type', [firstElement, ...otherElements]) : z.never())
      .meta({ minProperties: 1, maxProperties: maxNodes }),
    state: z.record(z.string(), z.unknown()).optional(),
  });
}

function contractObject(schema: z.ZodObject, name: string) {
  const strict = schema.strict();
  // 跨语言 Agent 只能复现 JSON Schema 中的约束。拒绝 Zod 在解析时隐式补值、改值或执行回调。
  z.toJSONSchema(strict, {
    io: 'input',
    override({ zodSchema, path }) {
      const def = zodSchema._zod.def;
      if (
        ['default', 'prefault', 'catch', 'pipe', 'transform', 'custom'].includes(def.type) ||
        ('coerce' in def && def.coerce) ||
        def.checks?.some(check => ['overwrite', 'custom'].includes(check._zod.def.check))
      ) {
        throw new Error(`"${name}" 的 ${path.join('.') || 'schema'} 仅支持可移植的 JSON Schema 校验规则`);
      }
    },
  });
  return strict;
}

function slotFields(component: UIComponentDefinition) {
  const names = (component.slots ?? []).filter(name => name !== 'default');
  const patterns = component.slotPatterns ?? [];
  if (!patterns.length) return optionalFields(names, childIds);
  const keys = [
    ...names.map(name => z.literal(name)),
    ...patterns.map(pattern => z.string().regex(new RegExp(pattern))),
  ];
  return z.record(z.union(keys), childIds).optional();
}

function optionalFields(names: readonly string[], value: z.ZodType) {
  return z.strictObject(Object.fromEntries(names.map(name => [name, value.optional()]))).optional();
}

const validators = new WeakMap<UICatalog, ReturnType<typeof buildSpecSchema>>();

type Validation<T> = { success: true; data: T } | { success: false; error: string };

function invalid(error: unknown): { success: false; error: string } {
  const issue = error instanceof z.ZodError && error.issues[0];
  return {
    success: false,
    error: issue ? `${issue.path.join('.')}: ${issue.message}` : error instanceof Error ? error.message : '无效的 UI 数据',
  };
}

function validateFields(schema: z.ZodObject | undefined, input: unknown): Validation<Record<string, unknown>> {
  try {
    if (!schema) throw new Error('目录中没有对应声明');
    assertLiteralJSON(input);
    return { success: true, data: schema.parse(input) };
  } catch (error) {
    return invalid(error);
  }
}

/** 每次渲染和执行动作前，校验 json-render 从当前状态读取到的实际值。 */
export function validateUIProps(catalog: UICatalog, type: string, props: unknown) {
  return validateFields(catalog.components[type]?.props, props);
}

export function validateUIActionParams(catalog: UICatalog, action: string, params: unknown) {
  return validateFields(catalog.actions[action]?.params, params);
}

function statePath(value: unknown): string | undefined {
  if (!value || typeof value !== 'object') return;
  const ref = value as Record<string, unknown>;
  const path = ref.$state ?? ref.$bindState;
  return typeof path === 'string' ? path : undefined;
}

function readStatePath(path: string, state: ChatXUISpec['state']): unknown {
  let current: unknown = state;
  for (const token of path.slice(1).split('/')) {
    const segment = token.replace(/~1/g, '/').replace(/~0/g, '~');
    // json-render 对数组用 parseInt 读写，拒绝非规范下标，避免相异指针指向同一项。
    if (current === null || typeof current !== 'object' || !Object.hasOwn(current, segment)
      || (Array.isArray(current) && !/^(?:0|[1-9]\d*)$/.test(segment))) {
      throw new Error(`状态引用 "${path}" 未指向已初始化字段`);
    }
    current = (current as Record<string, unknown>)[segment];
  }
  return current;
}

function checkStateBindings(catalog: UICatalog, spec: ChatXUISpec, state: ChatXUISpec['state'], initial: boolean) {
  for (const element of Object.values(spec.elements)) {
    if (initial || Object.values(element.props).some(statePath)) {
      const resolved = Object.fromEntries(Object.entries(element.props).map(([key, value]) => {
        const path = statePath(value);
        return [key, path ? readStatePath(path, state) : value];
      }));
      const props = validateUIProps(catalog, element.type, resolved);
      if (!props.success) throw new Error(props.error);
    }
    for (const { params } of Object.values(element.on ?? {})) {
      // 输入尚未完成时，动态参数可以暂时不满足提交约束。执行前由 validateUIActionParams 校验最终值。
      for (const value of Object.values(params)) {
        const path = statePath(value);
        if (path) readStatePath(path, state);
      }
    }
  }
}

/** 在已验证的 spec 上检查一次状态写入，覆盖共享、祖先和后代路径的所有使用者。 */
export function validateUIState(catalog: UICatalog, spec: ChatXUISpec, nextState: unknown): Validation<Record<string, unknown>> {
  try {
    if (!nextState || typeof nextState !== 'object' || Array.isArray(nextState)) throw new Error('state 必须是 JSON 对象');
    const state = nextState as Record<string, unknown>;
    assertLiteralJSON({ ...spec, state }, true);
    checkStateBindings(catalog, spec, state, false);
    return { success: true, data: state };
  } catch (error) {
    return invalid(error);
  }
}

export function validateUISpec(catalog: UICatalog, input: unknown): Validation<ChatXUISpec> {
  try {
    assertLiteralJSON(input, true);
    const schema = validators.get(catalog) ?? buildSpecSchema(catalog);
    validators.set(catalog, schema);
    const data = schema.parse(input) as ChatXUISpec;
    assertTree(data);
    checkStateBindings(catalog, data, data.state, true);
    return { success: true, data };
  } catch (error) {
    return invalid(error);
  }
}
