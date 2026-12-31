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

import { type UIComponentDefinition, defineUICatalog } from '../catalog';

export interface BkuiComponentDefinition {
  description: string;
  events: readonly string[];
  exportPath: readonly string[];
  hostProps?: readonly string[];
  props: string;
  requiredHostProps?: readonly string[];
  slotPatterns?: readonly string[];
  slots: readonly string[];
}

export interface BkuiManifest {
  actions: Record<string, unknown>;
  components: Record<string, BkuiComponentDefinition>;
  id: string;
  version: string;
}

export interface BkuiSchemas {
  $defs: Record<string, Record<string, unknown>>;
}

type JsonSchema = Record<string, unknown>;

export function acceptsHost(name: string, key: string) {
  return name === 'bk.Swiper' && (key === 'list' || key === 'pics');
}

export function loadBkuiCatalog(source: BkuiManifest, schemas: BkuiSchemas) {
  if (
    source.id !== 'chat-x' ||
    typeof source.version !== 'string' ||
    !source.version.trim() ||
    !source.components ||
    !source.actions ||
    Object.keys(source.actions).length
  ) {
    throw new Error('需要包含版本、组件和空 actions 的 chat-x 基础目录');
  }
  const components: Record<string, UIComponentDefinition> = Object.create(null);
  for (const [name, entry] of Object.entries(source.components)) {
    if (!entry.props.startsWith('#/$defs/')) throw new Error(`组件 ${name} 的 props 引用无效`);
    const definition = schemas.$defs[entry.props.slice('#/$defs/'.length)];
    if (definition?.type !== 'object') throw new Error(`找不到组件 ${name} 的属性 Schema`);
    const schema = stripDefaults(definition);
    const props = z.fromJSONSchema(schema);
    if (!(props instanceof z.ZodObject)) throw new Error(`组件 ${name} 需要对象属性 Schema`);
    components[name] = {
      description: entry.description,
      props,
      slots: entry.slots,
      slotPatterns: entry.slotPatterns,
      events: entry.events,
    };
  }
  return defineUICatalog({ id: source.id, version: source.version, components });
}

// default 描述 Vue 组件行为。由 Vue 应用默认值，避免向原来未传该 prop 的组件传入额外参数。
function stripDefaults(schema: JsonSchema): JsonSchema {
  const { default: _default, ...result } = schema;
  if (schema.properties)
    result.properties = Object.fromEntries(
      Object.entries(schema.properties as Record<string, JsonSchema>).map(([name, entry]) => [
        name,
        stripDefaults(entry),
      ]),
    );
  for (const key of ['items', 'additionalProperties']) {
    if (schema[key] && typeof schema[key] === 'object') result[key] = stripDefaults(schema[key] as JsonSchema);
  }
  for (const key of ['anyOf', 'oneOf', 'prefixItems']) {
    if (Array.isArray(schema[key])) result[key] = schema[key].map(stripDefaults);
  }
  return result;
}
