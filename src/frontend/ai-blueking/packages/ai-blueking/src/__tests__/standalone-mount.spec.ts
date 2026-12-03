/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { DOMWrapper } from '@vue/test-utils';
import { GenerativeUIRenderer } from '@blueking/chat-x';
import { baseCatalog, defineUICatalog } from '@blueking/chat-x/generative-ui/catalog';
import { defineComponent, h, nextTick } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  buildStandaloneListeners,
  mountStandaloneComponent,
  resolveMountContainer,
} from '../standalone-mount-core';
import { createGenerativeUI as createStandaloneUI } from '../standalone';
import { createGenerativeUI as createVue2UI } from '../vue2';
import { createVue2Wrapper, emitNameToListenerProp } from '../vue2-wrapper';

interface StubExpose {
  getLabel: () => string;
  ping: () => void;
}

const StubHost = defineComponent({
  name: 'StubHost',
  props: {
    label: {
      type: String,
      default: '',
    },
  },
  emits: ['ping'],
  setup(props, { emit, expose }) {
    expose({
      getLabel: () => props.label,
      ping: () => emit('ping', 'pong'),
    });
    return () => h('div', { class: 'stub-host' }, props.label);
  },
});

describe('standalone-mount-core', () => {
  afterEach(() => {
    document.body.innerHTML = '';
  });

  describe('resolveMountContainer', () => {
    it('should resolve element container', () => {
      const el = document.createElement('div');
      expect(resolveMountContainer(el)).toBe(el);
    });

    it('should resolve selector string', () => {
      const el = document.createElement('div');
      el.id = 'ai-root';
      document.body.appendChild(el);
      expect(resolveMountContainer('#ai-root')).toBe(el);
    });

    it('should throw when selector not found', () => {
      expect(() => resolveMountContainer('#missing-root')).toThrow(
        '[ai-blueking] mount container not found: #missing-root',
      );
    });
  });

  describe('buildStandaloneListeners', () => {
    it('should map kebab-case emit to onXxx listener props', () => {
      const handler = vi.fn();
      const listeners = buildStandaloneListeners({
        'send-message': handler,
      });
      expect(listeners[emitNameToListenerProp('send-message')]).toBe(handler);
    });

    it('should keep onXxx keys as-is', () => {
      const handler = vi.fn();
      const listeners = buildStandaloneListeners({
        onSendMessage: handler,
      });
      expect(listeners.onSendMessage).toBe(handler);
    });
  });

  describe('mountStandaloneComponent', () => {
    it('should mount, emit events, update props, expose API and unmount', async () => {
      const container = document.createElement('div');
      document.body.appendChild(container);

      const onPing = vi.fn();
      const handle = mountStandaloneComponent<{ label: string }, StubExpose>(container, StubHost, {
        props: { label: 'hello' },
        on: { ping: onPing },
      });

      await nextTick();
      expect(container.querySelector('.stub-host')?.textContent).toBe('hello');
      expect(handle.getExpose()?.getLabel()).toBe('hello');

      handle.getExpose()?.ping();
      expect(onPing).toHaveBeenCalledWith('pong');

      handle.updateProps({ label: 'world' });
      await nextTick();
      expect(container.querySelector('.stub-host')?.textContent).toBe('world');

      handle.unmount();
      await nextTick();
      expect(container.querySelector('.stub-host')).toBeNull();
      expect(handle.getExpose()).toBeNull();
    });
  });
});

describe('内嵌入口的生成式 UI', () => {
  const button = baseCatalog.components['bk.Button']!;
  const catalog = defineUICatalog({
    id: 'test', version: '1', components: { 'bk.Button': button },
    actions: { open: { description: '打开详情', params: button.props.pick({}) } },
  });
  const spec = {
    root: 'open',
    elements: { open: { type: 'bk.Button', props: { title: '打开' }, children: [], on: { click: { action: 'open', params: {} } } } },
  };

  afterEach(() => vi.unstubAllGlobals());

  it.each([
    ['vue2', 'ai-bk', createVue2UI],
    ['standalone', 'bk', createStandaloneUI],
  ] as const)('%s 入口的按钮使用宿主前缀并触发动作', async (entry, prefix, factory) => {
    vi.stubGlobal('BKUI_PREFIX', prefix);
    const open = vi.fn();
    const generativeUi = factory({ catalog, actions: { open } });
    const el = document.createElement('div');
    const props = { spec, generativeUi };
    let unmount: () => void;
    if (entry === 'vue2') {
      const bridge = createVue2Wrapper(GenerativeUIRenderer, {
        name: 'EmbeddedUI', props: { spec: Object, generativeUi: Object }, emitNames: [], exposeKeys: [],
      }) as { created(): void; mounted(): void; beforeDestroy(): void };
      const host = { ...props, $attrs: {}, $el: el, $emit: vi.fn(), $nextTick: vi.fn(), unWatchStack: [] };
      bridge.created.call(host);
      bridge.mounted.call(host);
      unmount = () => bridge.beforeDestroy.call(host);
    } else {
      unmount = mountStandaloneComponent(el, GenerativeUIRenderer, { props }).unmount;
    }
    try {
      const control = await vi.waitFor(() => {
        const button = el.querySelector<HTMLButtonElement>(`button.${prefix}-button`);
        expect(button).toBeTruthy();
        return button!;
      });
      expect(open).not.toHaveBeenCalled();
      await new DOMWrapper(control).trigger('click');
      await vi.waitFor(() => expect(open).toHaveBeenCalledExactlyOnceWith({}));
    } finally {
      unmount();
    }
  });
});
