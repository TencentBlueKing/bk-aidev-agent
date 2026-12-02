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

import {
  type Component,
  type InjectionKey,
  type PropType,
  type VNode,
  computed,
  defineComponent,
  h,
  inject,
  markRaw,
  provide,
  ref,
  toHandlerKey,
  watch,
} from 'vue';

import { defineCatalog } from '@json-render/core';
import {
  type BaseComponentProps,
  type ComponentRegistry,
  defineRegistry,
  JSONUIProvider,
  Renderer,
} from '@json-render/vue';
import { schema } from '@json-render/vue/schema';

import { t } from '../lang/lang';
import { type UICatalog, getCardFallbackText, validateUICard } from './catalog';

import type { z } from 'zod';

export interface GenerativeUI {
  catalog: UICatalog;
  handlers: Record<string, (params?: Record<string, unknown>) => Promise<void>>;
  registry: ComponentRegistry;
}

export interface UIAdapterContext extends BaseComponentProps {
  disabled: boolean;
}

export interface UIRegistryPreset {
  components: Record<string, UIImplementation>;
}

type UIImplementation = Component | ReturnType<typeof defineUIAdapter>;

export function defineUIAdapter(renderUI: (context: UIAdapterContext) => null | string | VNode | VNode[]) {
  return { renderUI };
}

const runtimeKey: InjectionKey<{
  readonly: () => boolean;
  runtime: () => GenerativeUI | undefined;
}> = Symbol('chat-x-generative-ui');

export function provideGenerativeUI(runtime: () => GenerativeUI | undefined, readonly = () => false) {
  const parent = inject(runtimeKey, undefined);
  provide(runtimeKey, {
    runtime: () => runtime() ?? parent?.runtime(),
    // 容器可以覆盖目录，仍需遵守上层分享视图的只读状态。
    readonly: () => readonly() || !!parent?.readonly(),
  });
}

const interactionKey: InjectionKey<() => boolean> = Symbol('chat-x-card-interaction');

export function createGenerativeUI<C extends UICatalog>(options: {
  actions?: { [K in keyof C['actions']]: (params: z.output<C['actions'][K]['params']>) => unknown };
  catalog: C;
  components?: Record<string, UIImplementation>;
  presets?: UIRegistryPreset[];
}): GenerativeUI {
  const { catalog, actions } = options;
  const implementations = new Map<string, UIImplementation>();
  for (const group of [...(options.presets ?? []), { components: options.components ?? {} }]) {
    for (const [name, component] of Object.entries(group.components)) {
      if (implementations.has(name)) throw new Error(`重复的组件实现 ${name}`);
      if (!Object.hasOwn(catalog.components, name)) throw new Error(`组件未在目录声明 ${name}`);
      implementations.set(name, component);
    }
  }

  for (const name of Object.keys(actions ?? {})) {
    if (!Object.hasOwn(catalog.actions, name)) throw new Error(`动作未在目录声明 ${name}`);
  }
  const handlers = Object.fromEntries(
    Object.entries(catalog.actions).map(([name, definition]) => {
      const handle = actions?.[name];
      if (!actions || !Object.hasOwn(actions, name) || typeof handle !== 'function')
        throw new Error(`缺少动作处理器 ${name}`);
      return [
        name,
        async (params: Record<string, unknown> = {}) => {
          // 逐项遍历会擦除动作名与参数的类型关联，实际参数始终由同名动作的 schema 校验。
          const validated = definition.params.parse(params) as z.output<C['actions'][string]['params']>;
          await handle(validated);
        },
      ];
    }),
  );

  const upstream = defineCatalog(schema, {
    components: Object.fromEntries(
      Object.entries(catalog.components).map(([name, definition]) => [
        name,
        { ...definition, slots: [...(definition.slots ?? [])] },
      ]),
    ),
    actions: catalog.actions,
  });
  const adapters = Object.fromEntries(
    Object.entries(catalog.components).map(([name, definition]) => {
      const implementation = implementations.get(name);
      if (!implementation) throw new Error(`缺少组件实现 ${name}`);
      return [
        name,
        (context: BaseComponentProps) => {
          // 每张卡独立判断用户激活，初始化和历史回放中组件发出的事件无法触发业务动作。
          const canEmit = inject(interactionKey)!;
          const emit = (event: string) => {
            if (canEmit()) context.emit(event);
          };
          if ('renderUI' in implementation) {
            return implementation.renderUI({
              ...context,
              disabled: !!context.loading,
              emit,
              on: (event: string) => ({ ...context.on(event), emit: () => emit(event) }),
            });
          }
          const listeners = Object.fromEntries(
            (definition.events ?? []).map(event => [toHandlerKey(event), () => emit(event)]),
          );
          return h(implementation, { ...context.props, ...listeners }, context.slots);
        },
      ];
    }),
  );
  const { registry } = defineRegistry(upstream, { components: adapters, actions: handlers });
  return markRaw({ catalog, registry: markRaw(registry), handlers });
}

export const GenerativeUIRenderer = defineComponent({
  name: 'GenerativeUIRenderer',
  props: {
    card: { type: null as unknown as PropType<unknown>, required: true },
    generativeUi: Object as PropType<GenerativeUI>,
    readonly: Boolean,
  },
  setup(props) {
    const inherited = inject(runtimeKey, undefined);
    const runtime = computed(() => props.generativeUi ?? inherited?.runtime());
    const validated = computed(() => runtime.value && validateUICard(runtime.value.catalog, props.card));
    const busy = ref(false);
    const failed = ref(false);
    const disabled = computed(() => busy.value || props.readonly || !!inherited?.readonly());
    // 原生点击的捕获和冒泡之间可能执行微任务，使用事件自身的分发阶段判断这次交互是否仍有效。
    let activation: Event | undefined;
    const activate = (event: Event) => {
      if (disabled.value) {
        event.preventDefault();
        event.stopPropagation();
        return;
      }
      activation = event;
    };
    provide(interactionKey, () => !!activation && activation.eventPhase !== Event.NONE && !disabled.value);

    watch([runtime, () => props.card], () => {
      failed.value = false;
    });
    const handlers = computed(() => {
      const instance = runtime.value;
      if (!instance) return {};
      return Object.fromEntries(
        Object.entries(instance.handlers).map(([name, handle]) => [
          name,
          async (params: Record<string, unknown>) => {
            if (disabled.value) return;
            busy.value = true;
            failed.value = false;
            const card = props.card;
            try {
              await handle(params);
            } catch {
              if (props.card === card && runtime.value === instance) failed.value = true;
            } finally {
              busy.value = false;
            }
          },
        ]),
      );
    });
    return () => {
      const instance = runtime.value;
      const card = validated.value;
      if (!instance || !card?.success) {
        return h(
          'div',
          { class: 'ai-generative-ui-fallback' },
          getCardFallbackText(props.card) || t('卡片暂时无法显示'),
        );
      }
      const registry = instance.registry;
      return h(
        'div',
        {
          class: 'ai-generative-ui-card',
          onClickCapture: activate,
          onKeydownCapture: (event: KeyboardEvent) => {
            if (event.key === 'Enter' || event.key === ' ') activate(event);
          },
        },
        [
          h(
            JSONUIProvider,
            { registry, handlers: handlers.value },
            {
              default: () => h(Renderer, { registry, spec: card.data.spec, loading: disabled.value }),
            },
          ),
          failed.value ? h('div', { role: 'alert' }, t('卡片操作失败，请重试')) : null,
        ],
      );
    };
  },
});
