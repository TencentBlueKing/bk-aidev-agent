import { defineComponent, nextTick, ref } from 'vue';

/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { mount } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { FLOATING_WINDOW_STORAGE_KEY } from '../../utils/floating-window-cache';
import NimbusButton from '../nimbus.vue';

import type { NimbusPosition, NimbusSize } from '../../types';

function createMouseEvent(type: string, x: number, y: number): MouseEvent {
  const event = new MouseEvent(type, { bubbles: true, button: 0, clientX: x, clientY: y });
  Object.defineProperty(event, 'pageX', { configurable: true, value: x });
  Object.defineProperty(event, 'pageY', { configurable: true, value: y });
  return event;
}

function parseTranslate(styleTransform: string): { x: number; y: number } {
  const match = /translate\((-?\d+(?:\.\d+)?)px,\s*(-?\d+(?:\.\d+)?)px\)/.exec(styleTransform);
  if (!match) {
    throw new Error(`Unexpected transform value: "${styleTransform}"`);
  }
  return { x: Number(match[1]), y: Number(match[2]) };
}

describe('NimbusButton with real vue-draggable-resizable', () => {
  const originalInnerWidth = window.innerWidth;
  const originalInnerHeight = window.innerHeight;
  const originalAttachEvent = (document.documentElement as unknown as { attachEvent?: unknown }).attachEvent;
  const originalDetachEvent = (document.documentElement as unknown as { detachEvent?: unknown }).detachEvent;
  let hostEl: HTMLDivElement;

  beforeEach(() => {
    localStorage.removeItem(FLOATING_WINDOW_STORAGE_KEY);
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1000 });
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 800 });
    // happy-dom 实现了已废弃的 IE8 attachEvent（冒泡阶段），会导致 vue-draggable-resizable 绕过现代浏览器 capture 路径
    Object.defineProperty(document.documentElement, 'attachEvent', { configurable: true, value: undefined });
    Object.defineProperty(document.documentElement, 'detachEvent', { configurable: true, value: undefined });

    hostEl = document.createElement('div');
    document.body.appendChild(hostEl);
  });

  afterEach(() => {
    localStorage.removeItem(FLOATING_WINDOW_STORAGE_KEY);
    hostEl.remove();
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalInnerWidth });
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: originalInnerHeight });
    Object.defineProperty(document.documentElement, 'attachEvent', { configurable: true, value: originalAttachEvent });
    Object.defineProperty(document.documentElement, 'detachEvent', { configurable: true, value: originalDetachEvent });
  });

  it('keeps vdr dimensions and bottom drag bound accurate after growing from 48 to 120', async () => {
    const size = ref<NimbusSize>('normal');
    const wrapper = mount(
      defineComponent({
        setup() {
          return { size };
        },
        components: { NimbusButton },
        template:
          '<div style="position: relative; width: 1000px; height: 800px;"><NimbusButton :is-panel-show="false" :is-minimize="false" :size="size" /></div>',
      }),
      { attachTo: hostEl },
    );
    await nextTick();

    // 确认初始尺寸和位置（1000x800, right:16, bottom:40）
    let vdrEl = wrapper.find('.vdr').element as HTMLElement;
    expect(vdrEl.style.width).toBe('48px');
    expect(vdrEl.style.height).toBe('48px');
    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 936, y: 712 });

    // 运行时放大到 120px
    size.value = 120;
    await nextTick();
    await nextTick();

    vdrEl = wrapper.find('.vdr').element as HTMLElement;
    expect(vdrEl.style.width).toBe('120px');
    expect(vdrEl.style.height).toBe('120px');
    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 864, y: 640 });

    // 向下拖拽越过底部，验证被钳制在 800 - 120 = 680（而非旧的 712）
    vdrEl.dispatchEvent(createMouseEvent('mousedown', 900, 660));
    document.documentElement.dispatchEvent(createMouseEvent('mousemove', 900, 950));
    await nextTick();

    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 864, y: 680 });

    document.documentElement.dispatchEvent(createMouseEvent('mouseup', 900, 950));
    await nextTick();

    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 864, y: 680 });

    wrapper.unmount();
  });

  it('applies mid-drag position change cleanly once dragStop fires', async () => {
    const position = ref<NimbusPosition | undefined>(undefined);
    const wrapper = mount(
      defineComponent({
        setup() {
          return { position };
        },
        components: { NimbusButton },
        template:
          '<div style="position: relative; width: 1000px; height: 800px;"><NimbusButton :is-panel-show="false" :is-minimize="false" :position="position" /></div>',
      }),
      { attachTo: hostEl },
    );
    await nextTick();

    let vdrEl = wrapper.find('.vdr').element as HTMLElement;
    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 936, y: 712 });

    // 开始竖向拖拽
    vdrEl.dispatchEvent(createMouseEvent('mousedown', 950, 730));
    document.documentElement.dispatchEvent(createMouseEvent('mousemove', 950, 600));
    await nextTick();

    // 拖拽过程中把位置切到左侧
    position.value = { left: 20, top: 80 };
    await nextTick();

    // 松手后 vdr 重建并落到新位置
    document.documentElement.dispatchEvent(createMouseEvent('mouseup', 950, 580));
    await nextTick();
    await nextTick();

    vdrEl = wrapper.find('.vdr').element as HTMLElement;
    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 20, y: 80 });
    expect(wrapper.find('.nimbus-hit-area').classes()).toContain('dock-left');

    wrapper.unmount();
  });

  it('preserves vertical drag offset across minimize and restore on the left edge', async () => {
    const isMinimize = ref(false);
    const wrapper = mount(
      defineComponent({
        setup() {
          return { isMinimize };
        },
        components: { NimbusButton },
        template:
          '<div style="position: relative; width: 1000px; height: 800px;"><NimbusButton :is-panel-show="false" v-model:is-minimize="isMinimize" :position="{ left: 24, bottom: 40 }" /></div>',
      }),
      { attachTo: hostEl },
    );
    await nextTick();

    const vdrEl = wrapper.find('.vdr').element as HTMLElement;
    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 24, y: 712 });
    expect(wrapper.find('.nimbus-hit-area').classes()).toContain('dock-left');

    // 点击最小化缩到左边缘 x = 0
    await wrapper.find('.nimbus-mini').trigger('click');
    await nextTick();
    expect(isMinimize.value).toBe(true);
    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 0, y: 712 });

    // 最小化状态下向上拖动 200px
    vdrEl.dispatchEvent(createMouseEvent('mousedown', 10, 720));
    document.documentElement.dispatchEvent(createMouseEvent('mousemove', 10, 520));
    document.documentElement.dispatchEvent(createMouseEvent('mouseup', 10, 520));
    await nextTick();
    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 0, y: 512 });

    // 恢复展开，水平回到 left: 24，竖向保持 512
    await wrapper.find('.nimbus-mini').trigger('click');
    await nextTick();
    expect(isMinimize.value).toBe(false);
    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 24, y: 512 });

    wrapper.unmount();
  });

  it('keeps drag delta relative to gesture-start baseline when viewport resizes mid-drag', async () => {
    const parentStyle = ref('position: relative; width: 1000px; height: 800px;');
    const wrapper = mount(
      defineComponent({
        setup() {
          return { parentStyle };
        },
        components: { NimbusButton },
        template: '<div :style="parentStyle"><NimbusButton :is-panel-show="false" :is-minimize="false" /></div>',
      }),
      { attachTo: hostEl },
    );
    await nextTick();

    let vdrEl = wrapper.find('.vdr').element as HTMLElement;
    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 936, y: 712 });

    // 向上拖 130px 到 y = 582
    vdrEl.dispatchEvent(createMouseEvent('mousedown', 950, 730));
    document.documentElement.dispatchEvent(createMouseEvent('mousemove', 950, 600));
    await nextTick();
    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 936, y: 582 });

    // 拖拽期间视口增高 100px（800 -> 900），新基准 baseTop = 812
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 900 });
    parentStyle.value = 'position: relative; width: 1000px; height: 900px;';
    window.dispatchEvent(new Event('resize'));
    await nextTick();

    // 松手后按旧基准计算偏移 -130，落在新基准 812 - 130 = 682
    document.documentElement.dispatchEvent(createMouseEvent('mouseup', 950, 600));
    await nextTick();
    await nextTick();

    vdrEl = wrapper.find('.vdr').element as HTMLElement;
    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 936, y: 682 });

    wrapper.unmount();
  });

  it('commits pending mid-drag layout when touchcancel interrupts a drag', async () => {
    const position = ref<NimbusPosition | undefined>(undefined);
    const wrapper = mount(
      defineComponent({
        setup() {
          return { position };
        },
        components: { NimbusButton },
        template:
          '<div style="position: relative; width: 1000px; height: 800px;"><NimbusButton :is-panel-show="false" :is-minimize="false" :position="position" /></div>',
      }),
      { attachTo: hostEl },
    );
    await nextTick();

    let vdrEl = wrapper.find('.vdr').element as HTMLElement;
    vdrEl.dispatchEvent(createMouseEvent('mousedown', 950, 730));
    document.documentElement.dispatchEvent(createMouseEvent('mousemove', 950, 600));
    await nextTick();

    position.value = { left: 20, top: 80 };
    await nextTick();

    // 系统中断触摸手势，不触发 mouseup / touchend
    window.dispatchEvent(new Event('touchcancel'));
    await nextTick();
    await nextTick();

    vdrEl = wrapper.find('.vdr').element as HTMLElement;
    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 20, y: 80 });
    expect(wrapper.find('.nimbus-hit-area').classes()).toContain('dock-left');

    wrapper.unmount();
  });

  it('freezes visual size and minimize state during drag and commits atomically on release', async () => {
    const size = ref<NimbusSize>('normal');
    const isMinimize = ref(false);
    const wrapper = mount(
      defineComponent({
        setup() {
          return { size, isMinimize };
        },
        components: { NimbusButton },
        template:
          '<div style="position: relative; width: 1000px; height: 800px;"><NimbusButton :is-panel-show="false" :is-minimize="isMinimize" :size="size" /></div>',
      }),
      { attachTo: hostEl },
    );
    await nextTick();

    let vdrEl = wrapper.find('.vdr').element as HTMLElement;
    expect(vdrEl.style.width).toBe('48px');
    expect(wrapper.find('img').attributes('width')).toBe('32');

    // 开始拖拽到 y = 582（偏移 -130）
    vdrEl.dispatchEvent(createMouseEvent('mousedown', 950, 730));
    document.documentElement.dispatchEvent(createMouseEvent('mousemove', 950, 600));
    await nextTick();

    // 拖拽期间同时放大到 120px 并切换最小化：松手前视觉与拖拽层保持 48px 且未最小化
    size.value = 120;
    isMinimize.value = true;
    await nextTick();

    expect(vdrEl.style.width).toBe('48px');
    expect(wrapper.find('img').attributes('width')).toBe('32');
    expect(wrapper.find('.nimbus-hit-area').classes()).not.toContain('is-minimize');

    // 松手后原子提交 120px + 最小化 + 新基准偏移（640 - 130 = 510）
    document.documentElement.dispatchEvent(createMouseEvent('mouseup', 950, 600));
    await nextTick();
    await nextTick();

    vdrEl = wrapper.find('.vdr').element as HTMLElement;
    expect(vdrEl.style.width).toBe('120px');
    expect(vdrEl.style.height).toBe('120px');
    expect(wrapper.find('img').attributes('width')).toBe('80');
    expect(wrapper.find('.nimbus-hit-area').classes()).toContain('is-minimize');
    expect(parseTranslate(vdrEl.style.transform)).toEqual({ x: 880, y: 510 });

    wrapper.unmount();
  });
});
