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
  type Slots,
  computed,
  defineComponent,
  h,
  getCurrentInstance,
  inject,
  markRaw,
  provide,
  ref,
  shallowRef,
  toHandlerKey,
  toRaw,
  watch,
} from 'vue';

import { createStateStore, defineCatalog } from '@json-render/core';
import {
  type BaseComponentProps,
  type ComponentRegistry,
  defineRegistry,
  JSONUIProvider,
  Renderer,
  useStateStore,
} from '@json-render/vue';
import { schema } from '@json-render/vue/schema';

import { t } from '../lang/lang';
import { runtimeKey } from './context';
export { provideGenerativeUI } from './context';
import { createBkuiRegistry } from './bkui/vue';
import { type UICatalog, type ChatXUISpec, validateUIActionParams, validateUIProps, validateUISpec, validateUIState } from './catalog';

import type { z } from 'zod';

export interface GenerativeUI {
  catalog: UICatalog;
  handlers: Record<string, (params?: Record<string, unknown>) => Promise<void>>;
  registry: ComponentRegistry;
}

export interface UIAdapterContext extends BaseComponentProps {
  disabled: boolean;
  /** 为用户启动的异步任务保留事件出口，宿主切换只读或卸载后自动失效。 */
  captureUserEvent: () => ((event: string) => void) | undefined;
  /** 把原生 update:<prop> 的值写回绑定状态，再触发声明的事件。 */
  listeners: Record<string, (...args: unknown[]) => void>;
}

export interface UIRegistryPreset {
  components: Record<string, UIImplementation>;
}

type UIImplementation = Component | ReturnType<typeof defineUIAdapter>;

export function defineUIAdapter(renderUI: (context: UIAdapterContext) => null | string | VNode | VNode[]) {
  return { renderUI };
}

const interactionKey: InjectionKey<{
  active: () => boolean;
  enabled: () => boolean;
  write: (path: string, value: unknown, store: ReturnType<typeof useStateStore>) => void;
}> = Symbol('chat-x-spec-interaction');

let defaultRuntime: Promise<GenerativeUI> | undefined;

function loadDefaultRuntime() {
  return defaultRuntime ??= import('./bkui/base-catalog')
    .then(({ getBaseCatalog }) => createGenerativeUI({ catalog: getBaseCatalog() }))
    .catch(error => {
      defaultRuntime = undefined;
      throw error;
    });
}

export function createGenerativeUI<C extends UICatalog>(options: {
  actions?: { [K in keyof C['actions']]: (params: z.output<C['actions'][K]['params']>) => unknown };
  catalog: C;
  components?: Record<string, UIImplementation>;
  /** 注入业务目录内基础组件使用的回调、服务和其他宿主属性。 */
  hostProps?: Record<string, Record<string, unknown>>;
  presets?: UIRegistryPreset[];
}): GenerativeUI {
  const { catalog, actions } = options;
  const implementations = new Map<string, UIImplementation>();
  function register(group: Record<string, UIImplementation>, preset: boolean) {
    for (const [name, component] of Object.entries(group)) {
      if (!Object.hasOwn(catalog.components, name)) {
        if (preset) continue;
        throw new Error(`组件未在目录声明 ${name}`);
      }
      if (implementations.has(name)) throw new Error(`重复的组件实现 ${name}`);
      implementations.set(name, component);
    }
  }
  for (const preset of options.presets ?? []) register(preset.components, true);
  register(options.components ?? {}, false);

  for (const name of Object.keys(options.hostProps ?? {})) {
    if (!Object.hasOwn(catalog.components, name)) throw new Error(`组件未在目录声明 ${name}`);
  }
  const native = createBkuiRegistry({
    names: Object.keys(catalog.components).filter(name => !implementations.has(name)),
    hostProps: options.hostProps,
  });

  for (const name of Object.keys(actions ?? {})) {
    if (!Object.hasOwn(catalog.actions, name)) throw new Error(`动作未在目录声明 ${name}`);
  }
  const handlers = Object.fromEntries(
    Object.keys(catalog.actions).map(name => {
      const handle = actions?.[name];
      if (!actions || !Object.hasOwn(actions, name) || typeof handle !== 'function')
        throw new Error(`缺少动作处理器 ${name}`);
      return [
        name,
        async (params: Record<string, unknown> = {}) => {
          // 逐项遍历会擦除动作名与参数的类型关联，实际参数始终由同名动作的 schema 校验。
          const result = validateUIActionParams(catalog, name, params);
          if (!result.success) throw new Error(result.error);
          await handle(result.data as z.output<C['actions'][string]['params']>);
        },
      ];
    }),
  );

  const upstream = defineCatalog(schema, {
    components: Object.fromEntries(
      Object.entries(catalog.components).map(([name, definition]) => [
        name,
        // json-render 的静态名称列表无法表示模式插槽，其命名校验由 validateUISpec 负责。
        { ...definition, slots: definition.slotPatterns?.length ? undefined : [...(definition.slots ?? [])] },
      ]),
    ),
    actions: catalog.actions,
  });
  const adapters = Object.fromEntries(
    Object.entries(catalog.components).map(([name, definition]) => {
      // 只为当前目录已声明的组件补上内置实现，宿主可以替换其渲染方式。
      const implementation = implementations.get(name) ?? native.components[name];
      if (!implementation) throw new Error(`缺少组件实现 ${name}`);
      return [
        name,
        (context: BaseComponentProps) => {
          const interaction = inject(interactionKey)!;
          const state = useStateStore();
          const resolved = validateUIProps(catalog, name, context.props);
          if (!resolved.success) return h('span', { role: 'alert' }, t('界面暂时无法显示'));
          const emit = (event: string) => {
            // Input 等组件先发 input/change，随后才发 update:modelValue。
            if (interaction.active()) queueMicrotask(() => context.emit(event));
          };
          const listeners = Object.fromEntries((definition.events ?? []).map(event => [
            toHandlerKey(event), (value: unknown) => {
              const path = event.startsWith('update:') && context.bindings?.[event.slice(7)];
              if (path) interaction.write(path, value, state);
              emit(event);
            },
          ]));
          // 上游始终生成 default 函数。BKUI 以插槽是否存在决定是否显示默认文本。
          const slots: Slots = Object.fromEntries(Object.entries(context.slots).filter(([key]) =>
            key !== 'default' || !Array.isArray(context.children) || context.children.length > 0,
          ));
          if ('renderUI' in implementation) {
            const owner = getCurrentInstance();
            return implementation.renderUI({
              captureUserEvent: () => {
                if (!interaction.active()) return undefined;
                return (event: string) => {
                  if (!owner?.isUnmounted && interaction.enabled()) context.emit(event);
                };
              },
              ...context, props: resolved.data, slots, listeners, disabled: !!context.loading, emit,
              on: (event: string) => ({ ...context.on(event), emit: () => emit(event) }),
            });
          }
          return h(implementation, { ...resolved.data, ...listeners }, slots);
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
    spec: { type: null as unknown as PropType<unknown>, required: true },
    generativeUi: Object as PropType<GenerativeUI>,
    readonly: Boolean,
  },
  setup(props) {
    const inherited = inject(runtimeKey, undefined);
    const supplied = computed(() => props.generativeUi ?? inherited?.runtime());
    const fallback = shallowRef<GenerativeUI>();
    const loadFailed = ref(false);
    watch(supplied, async instance => {
      if (instance || fallback.value) return;
      loadFailed.value = false;
      try {
        fallback.value = await loadDefaultRuntime();
      } catch {
        loadFailed.value = true;
      }
    }, { immediate: true });
    const runtime = computed(() => supplied.value ?? fallback.value);
    const validated = computed(() => runtime.value && validateUISpec(runtime.value.catalog, props.spec));
    const busy = ref(false);
    const failed = ref(false);
    const readonly = computed(() => props.readonly || !!inherited?.readonly());
    const disabled = computed(() => busy.value || readonly.value);
    const generation = ref(0);
    // 一个 spec 拥有一个状态容器，更换 spec 时同时隔离旧动作的异步回调。
    watch([runtime, () => props.spec], () => {
      generation.value++;
      busy.value = false;
      failed.value = false;
    });
    let activation: Event | undefined;
    const activate = (event: Event) => {
      if (disabled.value) {
        // 分享页保留浏览器的文本选择、复制、查找与焦点导航，组件仍不能据此执行业务操作。
        const reading = readonly.value && !busy.value && (
          event.type.startsWith('pointer') ||
          (event instanceof KeyboardEvent && (event.key === 'Tab' ||
            ((event.ctrlKey || event.metaKey) && ['a', 'c', 'f'].includes(event.key.toLowerCase()))))
        );
        if (!reading) event.preventDefault();
        event.stopPropagation();
      } else {
        if (event.type === 'submit') event.preventDefault();
        activation = event;
      }
    };
    provide(interactionKey, {
      enabled: () => !disabled.value,
      active: () => !!activation && activation.eventPhase !== Event.NONE && !disabled.value,
      write(path, value, state) {
        const result = validated.value;
        if (disabled.value || !runtime.value || !result?.success) return;
        // 写回前校验读取状态的组件。提交动作的参数约束在执行时检查，允许编辑中的中间值。
        const draft = createStateStore(state.getSnapshot());
        draft.set(path, toRaw(value));
        const check = validateUIState(runtime.value.catalog, result.data, draft.getSnapshot());
        if (check.success) state.set(path, draft.get(path));
      },
    });
    const handlers = computed(() => Object.fromEntries(
      Object.entries(runtime.value?.handlers ?? {}).map(([name, handle]) => [
        name, async (params: Record<string, unknown>) => {
          if (disabled.value) return;
          const current = generation.value;
          busy.value = true;
          failed.value = false;
          try {
            await handle(params);
          } catch {
            if (current === generation.value) failed.value = true;
          } finally {
            if (current === generation.value) busy.value = false;
          }
        },
      ]),
    ));
    return () => {
      const instance = runtime.value;
      const result = validated.value;
      if (!instance && !loadFailed.value) return h('span', t('正在生成界面'));
      if (!instance || !result?.success) {
        return h('div', { class: 'ai-generative-ui-fallback' }, t('界面暂时无法显示'));
      }
      const spec: ChatXUISpec = result.data;
      return h('div', {
        class: 'ai-generative-ui-spec',
        inert: busy.value,
        onClickCapture: activate,
        onDropCapture: activate,
        onInputCapture: activate,
        onChangeCapture: activate,
        onSubmitCapture: activate,
        onKeydownCapture: activate,
        onKeyupCapture: activate,
        onPointerdownCapture: activate,
        onPointerupCapture: activate,
      }, [
        h(JSONUIProvider, {
          key: generation.value,
          registry: instance.registry,
          handlers: handlers.value,
          initialState: spec.state,
        }, {
          default: () => h(Renderer, { registry: instance.registry, spec, loading: disabled.value }),
        }),
        failed.value ? h('div', { role: 'alert' }, t('操作失败，请重试')) : null,
      ]);
    };
  },
});
