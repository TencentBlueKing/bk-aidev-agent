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

import { GENERATIVE_UI_FENCE } from './protocol';

export interface ChatXUICardV1 {
  catalog: { id: string; version: string };
  fallbackText: string;
  protocolVersion: 1;
  spec: {
    elements: Record<
      string,
      {
        children: string[];
        on?: Record<string, { action: string; params: Record<string, unknown> }>;
        props: Record<string, unknown>;
        slots?: Record<string, string[]>;
        type: string;
      }
    >;
    root: string;
  };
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
}

const maxNodes = 128;
const maxTreeDepth = 24;
const fallbackText = z.string().min(1).max(2048).regex(/\S/);
const elementId = z.string().min(1).max(128);
const childIds = z.array(elementId).max(maxNodes).meta({ uniqueItems: true });
// json-render 会执行 $ 前缀的表达式，还会把对象成员复制到普通 JavaScript 对象。
const unsafeKey =
  /^(?:\$|(?:__proto__|prototype|constructor|toString|toLocaleString|hasOwnProperty|valueOf|isPrototypeOf|propertyIsEnumerable|__defineGetter__|__defineSetter__|__lookupGetter__|__lookupSetter__)$)/;
// Vue 的 "."、"^" 前缀可强制写入 DOM；小写 HTML 事件属性同样需要拦截。
const unsafeVueProp =
  /^(?:[.^]|on|(?:key|ref|ref_for|ref_key|innerHTML|outerHTML|textContent|srcdoc|is|isCustomElement)$)/i;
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
      for (const key of Object.keys(definition.props.shape)) {
        if (unsafeVueProp.test(key) || unsafeKey.test(key)) throw new Error(`组件 "${name}" 声明了保留属性 "${key}"`);
      }
      for (const key of [...(definition.slots ?? []), ...(definition.events ?? [])]) assertName(key);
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
  options: { exampleCard?: ChatXUICardV1 } = {},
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
  let example = options.exampleCard;
  if (!example) {
    const entry = Object.entries(catalog.components).find(
      ([, component]) => component.example !== undefined || component.props.safeParse({}).success,
    );
    if (entry) {
      const [type, component] = entry;
      example = {
        protocolVersion: 1,
        catalog: { id: catalog.id, version: catalog.version },
        fallbackText: '示例卡片',
        spec: { root: 'content', elements: { content: { type, props: component.example ?? {}, children: [] } } },
      };
    }
  }
  if (!example) throw new Error('请为组件提供 example 或在导出契约时传入 exampleCard');
  const result = validateUICard(catalog, example);
  if (!result.success) throw new Error(`无效的 Agent 卡片示例：${result.error}`);
  const prompt = [
    `回复使用 Markdown 正文。每张卡片使用一个独立的顶层 ${GENERATIVE_UI_FENCE} 代码块，块内只放一个完整的 JSON 对象。`,
    `输出完整对象 {protocolVersion:1,catalog:${JSON.stringify({ id: catalog.id, version: catalog.version })},fallbackText:字符串,spec:{root:根元素ID,elements:{元素ID:{type,props,children,slots?,on?}}}}。绑定格式为 on:{事件:{action:动作名,params:参数对象}}。`,
    'fallbackText 应概括这张卡片的真实内容。业务数据必须来自用户或工具结果。数据不足时改用文字说明，示例只说明格式。只使用 JSON 字面量，禁止 $ 表达式和原型键。',
    `root、children 和具名 slots 中的引用必须在 elements 中存在并组成单根树，每个元素只出现一次。最多 ${maxNodes} 个元素，最多 ${maxTreeDepth} 层。叶节点 children 为空数组。`,
    `可用组件与动作目录：${JSON.stringify({ components, actions })}`,
    '下面是一条完整的 Assistant 回复示例。',
    '',
    example.fallbackText,
    '',
    '```' + GENERATIVE_UI_FENCE,
    JSON.stringify(example, null, 2),
    '```',
    '',
    '需要进一步分析时，可以继续询问这些结果的依据。',
  ].join('\n');
  const schema = toSchema(buildCardSchema(catalog));
  // 业务 schema 可包含 record 或未知 JSON，保留键限制应覆盖其内部字段。
  const literalRef = { $ref: '#/$defs/chatXLiteral' };
  schema.$defs = {
    ...schema.$defs,
    chatXLiteral: {
      anyOf: [
        { type: 'null' },
        { type: 'number' },
        { type: 'boolean' },
        { type: 'string' },
        { type: 'array', items: literalRef },
        { type: 'object', propertyNames: { not: { pattern: unsafeKey.source } }, additionalProperties: literalRef },
      ],
    },
  };
  schema.allOf = [literalRef];
  return { catalog: { id: catalog.id, version: catalog.version, components, actions }, schema, prompt };
}
/** 宿主声明 unknown 类型的属性时，仍应限制其内容为 JSON 字面量。 */
function assertLiteralJSON(value: unknown) {
  let size = 0;
  let count = 0;
  function visit(node: unknown, depth: number) {
    if (++count > 16384 || depth > 32) throw new Error('卡片数据超过大小或深度限制');
    if (typeof node === 'string') size += node.length;
    if (size > 131072) throw new Error('卡片数据过大');
    if (node === null || typeof node === 'string' || typeof node === 'boolean' || Number.isFinite(node)) return;
    if (Array.isArray(node)) {
      for (const item of node) visit(item, depth + 1);
      return;
    }
    if (typeof node !== 'object' || ![Object.prototype, null].includes(Object.getPrototypeOf(node))) {
      throw new Error('卡片仅支持 JSON 字面量');
    }
    for (const [key, item] of Object.entries(node)) {
      if (unsafeKey.test(key)) throw new Error(`卡片包含保留属性 "${key}"`);
      size += key.length;
      visit(item, depth + 1);
    }
  }
  visit(value, 0);
}

function assertName(name: string) {
  if (!name.trim() || unsafeKey.test(name)) throw new Error(`无效的 UI 目录名称 "${name}"`);
}

function assertTree({ root, elements }: ChatXUICardV1['spec']) {
  const count = Object.keys(elements).length;
  if (count > maxNodes) throw new Error('卡片元素过多');
  const visited = new Set<string>();
  function visit(id: string, depth: number) {
    if (!Object.hasOwn(elements, id)) throw new Error(`卡片引用了未知元素 "${id}"`);
    if (depth > maxTreeDepth || visited.has(id)) throw new Error('卡片元素必须组成有界的单根树');
    visited.add(id);
    const element = elements[id]!;
    for (const refs of [element.children, ...Object.values(element.slots ?? {})]) {
      for (const ref of refs) visit(ref, depth + 1);
    }
  }
  visit(root, 1);
  if (visited.size !== count) throw new Error('卡片包含游离元素');
}

// 上游多组件目录允许任意 props。按 type 和 action 分派，Agent 和前端校验共用这份约束。
function buildCardSchema(catalog: UICatalog) {
  const [firstAction, ...otherActions] = Object.entries(catalog.actions).map(([name, action]) =>
    z.strictObject({ action: z.literal(name), params: action.params }),
  );
  const binding = firstAction ? z.discriminatedUnion('action', [firstAction, ...otherActions]) : z.never();
  const [firstElement, ...otherElements] = Object.entries(catalog.components).map(([name, component]) => {
    const slots = component.slots ?? [];
    return z.strictObject({
      type: z.literal(name),
      props: component.props,
      children: slots.includes('default') ? childIds : z.array(elementId).max(0),
      slots: optionalFields(
        slots.filter(slot => slot !== 'default'),
        childIds,
      ),
      on: optionalFields(component.events ?? [], binding),
    });
  });
  return z.strictObject({
    protocolVersion: z.literal(1),
    catalog: z.strictObject({ id: z.literal(catalog.id), version: z.literal(catalog.version) }),
    fallbackText,
    spec: z.strictObject({
      root: elementId,
      elements: z
        .record(elementId, firstElement ? z.discriminatedUnion('type', [firstElement, ...otherElements]) : z.never())
        .meta({ minProperties: 1, maxProperties: maxNodes }),
    }),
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

function optionalFields(names: readonly string[], value: z.ZodType) {
  return z.strictObject(Object.fromEntries(names.map(name => [name, value.optional()]))).optional();
}

const validators = new WeakMap<UICatalog, ReturnType<typeof buildCardSchema>>();

export function getCardFallbackText(value: unknown): string {
  if (typeof value !== 'object' || value === null || !Object.hasOwn(value, 'fallbackText')) return '';
  const text = (value as { fallbackText: unknown }).fallbackText;
  return typeof text === 'string' ? text.slice(0, 2048).trim() : '';
}

export function validateUICard(
  catalog: UICatalog,
  input: unknown,
): { data: ChatXUICardV1; success: true } | { error: string; success: false } {
  try {
    assertLiteralJSON(input);
    const schema = validators.get(catalog) ?? buildCardSchema(catalog);
    validators.set(catalog, schema);
    const parsed = schema.safeParse(input);
    if (!parsed.success) {
      const issue = parsed.error.issues[0];
      return { success: false, error: issue ? `${issue.path.join('.')}: ${issue.message}` : '卡片格式无效' };
    }
    // 组件和动作的判别值来自运行时目录。
    const data = parsed.data as ChatXUICardV1;
    assertTree(data.spec);
    return { success: true, data };
  } catch (error) {
    return { success: false, error: error instanceof Error ? error.message : '卡片格式无效' };
  }
}
