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
import { type Component, type PropType, defineComponent, h } from 'vue';

import * as bkui from 'bkui-vue';
import hljs from 'highlight.js/lib/core';

import manifest from '../../../generative-ui/catalog.json';
import { type BkuiManifest, acceptsHost } from './load-catalog';

import type { UIAdapterContext, UIRegistryPreset } from '../runtime';

interface RegistryOptions {
  hostProps?: Record<string, Record<string, unknown>>;
  names?: readonly string[];
}

function displayProps(name: string, context: UIAdapterContext, trusted: Record<string, unknown>) {
  const props: Record<string, unknown> = { ...context.props };
  // 浮层留在本界面内，沿用同一套用户激活、只读和提交边界。
  if (['bk.Dialog', 'bk.Modal', 'bk.ColorPicker', 'bk.Sideslider'].includes(name)) props.transfer = false;
  if (name === 'bk.Popover') props.disableTeleport = true;
  if (name === 'bk.DatePicker' || name === 'bk.TimePicker') props.appendToBody = false;
  if (['bk.Select', 'bk.Dropdown', 'bk.Cascader', 'bk.PopConfirm', 'bk.OverflowTitle'].includes(name)) {
    props.popoverOptions = { disableTeleport: true };
  }
  if (name === 'bk.TagInput') {
    props.popoverProps = { disableTeleport: true };
    // BKUI 的高亮模板使用 HTML；文本建议项交给 Vue 创建文本节点。
    props.tpl = (node: Record<string, unknown>) => String(node[String(props.displayKey ?? 'name')] ?? '');
  }
  if (name === 'bk.Timeline') {
    props.list = plainEntries(props.list).map(({ tag, content, type, size, color, filled, border }) => ({
      tag: String(tag ?? ''),
      content: String(content ?? ''),
      type,
      size,
      color,
      filled,
      border,
      nodeType: 'vnode',
    }));
  }
  if (name === 'bk.Process' || name === 'bk.Steps') {
    const key = name === 'bk.Process' ? 'list' : 'steps';
    if (Array.isArray(props[key]))
      props[key] = props[key].map(item => {
        if (typeof item !== 'object' || item === null) return item;
        const { icon: _icon, ...fields } = item;
        return fields;
      });
  }
  if (name === 'bk.FixedNavbar' && Array.isArray(props.navItems)) {
    props.navItems = plainEntries(props.navItems).map(({ text }) => ({ text: String(text ?? '') }));
  }
  if (name === 'bk.Table' || name === 'bk.Table.Column') {
    if (typeof props.showOverflowTooltip === 'object') props.showOverflowTooltip = true;
    if (Array.isArray(props.columns))
      props.columns = plainEntries(props.columns).map(column => ({
        ...column,
        showOverflowTooltip: typeof column.showOverflowTooltip === 'object' || column.showOverflowTooltip,
      }));
  }
  Object.assign(props, trusted);
  if (name === 'bk.Upload' && !trusted.customRequest && !trusted.url) props.disabled = true;
  if (context.disabled) {
    if (name === 'bk.Rate') props.editable = false;
    if (name === 'bk.Link') delete props.href;
  }
  return props;
}

function plainEntries(value: unknown) {
  return (Array.isArray(value) ? value : []).filter(
    (entry): entry is Record<string, unknown> => entry !== null && typeof entry === 'object' && !Array.isArray(entry),
  );
}

function resolveComponent(path: readonly string[]) {
  let value: unknown = bkui;
  for (const key of path) {
    if (!value || !Object.hasOwn(value, key)) return undefined;
    value = (value as Record<string, unknown>)[key];
  }
  return value && (typeof value === 'object' || typeof value === 'function') ? (value as Component) : undefined;
}

// 文件相关的完成事件发生在原生 change/drop 分发结束后。仅转发本组件从用户操作中收取的文件。
const UploadWithEvents = defineComponent({
  inheritAttrs: false,
  props: { context: { type: Object as PropType<UIAdapterContext>, required: true } },
  setup(input, { attrs, slots }) {
    const uploads = new WeakMap<File, (event: string) => void>();
    return () =>
      h(
        bkui.Upload,
        {
          ...attrs,
          beforeUpload(file: File, files: File[]) {
            const emit = input.context.captureUserEvent();
            if (!emit) return false;
            uploads.set(file, emit);
            const check = attrs.beforeUpload as ((file: File, files: File[]) => boolean | Promise<boolean>) | undefined;
            return check ? check(file, files) : true;
          },
          onProgress: (_progress: unknown, file: File) => uploads.get(file)?.('progress'),
          onSuccess: (_result: unknown, file: File) => uploads.get(file)?.('success'),
          onError: (file: File) => {
            const emit = uploads.get(file);
            if (emit) emit('error');
            else input.context.emit('error'); // 原生文件校验在 beforeUpload 之前同步失败。
          },
          onDone: (files: { raw?: File }[]) => {
            let file: File | undefined;
            for (let i = files.length - 1; i >= 0; i -= 1) {
              const raw = files[i]?.raw;
              if (raw && uploads.has(raw)) {
                file = raw;
                break;
              }
            }
            if (file) uploads.get(file)?.('done');
          },
        },
        slots,
      );
  },
});

/** 按组件原生导出路径注册。网络请求、函数、DOM 等能力仅在宿主创建预设时注入。 */
export function createBkuiRegistry(options: RegistryOptions = {}, source: BkuiManifest = manifest): UIRegistryPreset {
  for (const name of Object.keys(options.hostProps ?? {})) {
    if (!Object.hasOwn(source.components, name)) throw new Error(`未声明的 bkui-vue 组件 ${name}`);
  }
  const components: UIRegistryPreset['components'] = Object.create(null);
  for (const name of options.names ?? Object.keys(source.components)) {
    if (!Object.hasOwn(source.components, name)) continue;
    const entry = source.components[name]!;
    const implementation = resolveComponent(entry.exportPath);
    if (!implementation) throw new Error(`缺少 bkui-vue 原生组件 ${name} (${entry.exportPath.join('.')})`);
    const trusted = { ...(name === 'bk.CodeDiff' ? { hljs } : {}), ...options.hostProps?.[name] };
    const nativeProps = (implementation as { props?: object }).props ?? {};
    for (const key of Object.keys(trusted)) {
      if (!entry.hostProps?.includes(key) && !(Object.hasOwn(nativeProps, key) && acceptsHost(name, key))) {
        throw new Error(`${name} 未声明宿主属性 ${key}`);
      }
    }
    for (const key of entry.requiredHostProps ?? []) {
      if (!Object.hasOwn(trusted, key)) throw new Error(`${name} 缺少宿主属性 ${key}`);
    }
    components[name] = {
      renderUI(context: UIAdapterContext) {
        const props = displayProps(name, context, trusted);
        if (context.disabled && Object.hasOwn(nativeProps, 'disabled')) props.disabled = true;
        const attrs = { ...props, ...context.listeners };
        if (name === 'bk.Upload') return h(UploadWithEvents, { ...attrs, context }, context.slots);
        return h(implementation, attrs, context.slots);
      },
    };
  }
  return { components };
}
