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
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  FLOATING_WINDOW_STORAGE_KEY,
  readFloatingWindowCache,
  writeFloatingWindowCache,
} from '../../utils/floating-window-cache';
import { parseNimbusOffset, resolveNimbusDimensions, resolveNimbusLayout } from '../nimbus-geometry';
import { useNimbus } from '../use-nimbus';

import type { NimbusPosition, NimbusSize } from '../../types';
import type { UseNimbusOptions, UseNimbusReturn } from '../use-nimbus';

function expectedCustomDimensions(container: number) {
  const miniSize = Math.min(24, Math.max(12, Math.round((container * 16) / 48)));
  const miniFontSize = Math.min(miniSize - 4, Math.max(8, Math.round((container * 12) / 48)));
  return {
    container,
    wrapper: Math.round((container * 40) / 48),
    img: Math.round((container * 32) / 48),
    mini: {
      size: miniSize,
      fontSize: miniFontSize,
      offset: Math.round((container * -6) / 48),
    },
    minimizeOffset: Math.round(container * 0.54),
  };
}

describe('resolveNimbusDimensions', () => {
  it('maps small/normal/large presets to existing pixel values', () => {
    expect(resolveNimbusDimensions('small')).toEqual({
      container: 40,
      wrapper: 32,
      img: 24,
      mini: { size: 14, fontSize: 10, offset: -4 },
      minimizeOffset: Math.round(40 * 0.54),
    });
    expect(resolveNimbusDimensions('normal')).toEqual({
      container: 48,
      wrapper: 40,
      img: 32,
      mini: { size: 16, fontSize: 12, offset: -6 },
      minimizeOffset: 26,
    });
    expect(resolveNimbusDimensions('large')).toEqual({
      container: 56,
      wrapper: 48,
      img: 40,
      mini: { size: 18, fontSize: 14, offset: -6 },
      minimizeOffset: Math.round(56 * 0.54),
    });
  });

  it('falls back to normal when size is omitted or invalid', () => {
    const normal = resolveNimbusDimensions('normal');
    expect(resolveNimbusDimensions()).toEqual(normal);
    expect(resolveNimbusDimensions(0)).toEqual(normal);
    expect(resolveNimbusDimensions(-8)).toEqual(normal);
    expect(resolveNimbusDimensions(Number.NaN)).toEqual(normal);
    expect(resolveNimbusDimensions(Number.POSITIVE_INFINITY)).toEqual(normal);
  });

  it('clamps, rounds fractional custom pixel sizes, and keeps mini font inside button bounds', () => {
    expect(resolveNimbusDimensions(60)).toEqual(expectedCustomDimensions(60));
    expect(resolveNimbusDimensions(44.6)).toEqual(expectedCustomDimensions(45));
    expect(resolveNimbusDimensions(20)).toEqual(expectedCustomDimensions(28));

    const maxDims = resolveNimbusDimensions(200);
    expect(maxDims).toEqual(expectedCustomDimensions(120));
    expect(maxDims.mini.fontSize).toBeLessThanOrEqual(maxDims.mini.size - 4);
  });
});

describe('parseNimbusOffset', () => {
  it('parses px numbers, strict px/numeric strings, and viewport percentages', () => {
    expect(parseNimbusOffset(16, 1000)).toBe(16);
    expect(parseNimbusOffset(0, 1000)).toBe(0);
    expect(parseNimbusOffset('0', 1000)).toBe(0);
    expect(parseNimbusOffset('0px', 1000)).toBe(0);
    expect(parseNimbusOffset(' 24px ', 1000)).toBe(24);
    expect(parseNimbusOffset('20%', 1000)).toBe(200);
    expect(parseNimbusOffset('10.5%', 2000)).toBe(210);
    expect(parseNimbusOffset('-10%', 1000)).toBe(-100);
    expect(parseNimbusOffset(-12, 1000)).toBe(-12);
  });

  it('rejects invalid units and trailing garbage', () => {
    expect(parseNimbusOffset(undefined, 1000)).toBeUndefined();
    expect(parseNimbusOffset('abc', 1000)).toBeUndefined();
    expect(parseNimbusOffset('', 1000)).toBeUndefined();
    expect(parseNimbusOffset('24pxxx', 1000)).toBeUndefined();
    expect(parseNimbusOffset('20%abc', 1000)).toBeUndefined();
    expect(parseNimbusOffset('12rem', 1000)).toBeUndefined();
    expect(parseNimbusOffset(Number.NaN, 1000)).toBeUndefined();
    expect(parseNimbusOffset(Number.POSITIVE_INFINITY, 1000)).toBeUndefined();
  });
});

describe('resolveNimbusLayout', () => {
  const viewport = { viewportWidth: 1920, viewportHeight: 1080, size: 48 };

  it('defaults to bottom-right with a 16x40 inset', () => {
    const layout = resolveNimbusLayout(viewport);
    expect(layout.left).toBe(1920 - 48 - 16);
    expect(layout.top).toBe(1080 - 48 - 40);
    expect(layout.baseLeft).toBe(layout.left);
    expect(layout.baseTop).toBe(layout.top);
    expect(layout.dockSide).toBe('right');
  });

  it('prefers left over right and top over bottom, falling back when priority edge is invalid', () => {
    const layout = resolveNimbusLayout({
      ...viewport,
      position: { left: 20, right: 80, top: 100, bottom: 40 },
    });
    expect(layout.left).toBe(20);
    expect(layout.top).toBe(100);
    expect(layout.dockSide).toBe('left');

    const fallback = resolveNimbusLayout({
      ...viewport,
      position: { left: '12rem', right: 16, top: 'bad%', bottom: 50 },
    });
    expect(fallback.left).toBe(1920 - 48 - 16);
    expect(fallback.top).toBe(1080 - 48 - 50);
    expect(fallback.dockSide).toBe('right');
  });

  it('parses and rounds px and percent offsets to integer viewport coordinates', () => {
    const layout = resolveNimbusLayout({
      viewportWidth: 1001,
      viewportHeight: 801,
      size: 48,
      position: { left: '10.5%', bottom: '20%' },
    });
    expect(Number.isInteger(layout.left)).toBe(true);
    expect(Number.isInteger(layout.top)).toBe(true);
    expect(layout.left).toBe(Math.round(1001 * 0.105));
    expect(layout.top).toBe(Math.round(801 - 48 - 801 * 0.2));
  });

  it('clamps expanded coordinates inside the viewport', () => {
    const overflow = resolveNimbusLayout({
      ...viewport,
      position: { left: 99999, top: -40 },
    });
    expect(overflow.left).toBe(1920 - 48);
    expect(overflow.top).toBe(0);
  });

  it('docks to the nearest horizontal edge using the expanded center', () => {
    const leftish = resolveNimbusLayout({ ...viewport, position: { left: 20 } });
    const rightish = resolveNimbusLayout({ ...viewport, position: { left: 1800 } });
    expect(leftish.dockSide).toBe('left');
    expect(rightish.dockSide).toBe('right');
  });

  it('minimizes to the docked edge without leaving the parent bounds', () => {
    const rightMin = resolveNimbusLayout({ ...viewport, isMinimized: true });
    expect(rightMin.left).toBe(1920 - 48);
    expect(rightMin.dockSide).toBe('right');

    const leftMin = resolveNimbusLayout({
      ...viewport,
      position: { left: 20 },
      isMinimized: true,
    });
    expect(leftMin.left).toBe(0);
    expect(leftMin.dockSide).toBe('left');
  });

  it('applies vertical drag delta then reclamps after restore', () => {
    const dragged = resolveNimbusLayout({ ...viewport, dragDeltaY: 20 });
    expect(dragged.top).toBe(1080 - 48 - 40 + 20);

    const overflow = resolveNimbusLayout({ ...viewport, dragDeltaY: 4000 });
    expect(overflow.top).toBe(1080 - 48);
  });
});

function mountNimbus(options: UseNimbusOptions) {
  let api!: UseNimbusReturn;
  const wrapper = mount(
    defineComponent({
      setup() {
        api = useNimbus(options);
        return () => null;
      },
    }),
  );
  return { api, wrapper };
}

describe('useNimbus', () => {
  const originalInnerWidth = window.innerWidth;
  const originalInnerHeight = window.innerHeight;

  beforeEach(() => {
    localStorage.removeItem(FLOATING_WINDOW_STORAGE_KEY);
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1920 });
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 1080 });
  });

  afterEach(() => {
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalInnerWidth });
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: originalInnerHeight });
  });

  it('places the default ball at bottom-right and follows size/position refs', async () => {
    const size = ref<NimbusSize>('normal');
    const position = ref<NimbusPosition | undefined>(undefined);
    const emit = vi.fn();
    const { api, wrapper } = mountNimbus({
      emit,
      size,
      position,
    });

    expect(api.nimbusLeft.value).toBe(1920 - 48 - 16);
    expect(api.nimbusTop.value).toBe(1080 - 48 - 40);
    expect(api.dockSide.value).toBe('right');
    expect(api.dimensions.value.container).toBe(48);

    const revBefore = api.layoutRevision.value;
    size.value = 60;
    await nextTick();
    expect(api.dimensions.value.container).toBe(60);
    expect(api.nimbusLeft.value).toBe(1920 - 60 - 16);
    expect(api.nimbusTop.value).toBe(1080 - 60 - 40);
    expect(api.layoutRevision.value).toBe(revBefore + 1);

    // 同外径（40px）在预设 'small' 与数字 40 之间切换时，内部图标尺寸同步更新且无需重建拖拽层
    size.value = 'small';
    await nextTick();
    expect(api.dimensions.value.container).toBe(40);
    expect(api.dimensions.value.img).toBe(24);
    const revAtSmall = api.layoutRevision.value;

    size.value = 40;
    await nextTick();
    expect(api.dimensions.value.container).toBe(40);
    expect(api.dimensions.value.img).toBe(27);
    expect(api.layoutRevision.value).toBe(revAtSmall);

    position.value = { left: 24, top: 80 };
    await nextTick();
    expect(api.nimbusLeft.value).toBe(24);
    expect(api.nimbusTop.value).toBe(80);
    expect(api.dockSide.value).toBe('left');

    wrapper.unmount();
  });

  it('keeps vertical drag offset across resize and resets it when position changes', async () => {
    const position = ref<NimbusPosition | undefined>(undefined);
    const { api, wrapper } = mountNimbus({
      emit: vi.fn(),
      position,
    });

    const baseTop = api.nimbusTop.value;
    api.handleMouseDown();
    api.handleDragging(api.nimbusLeft.value, baseTop - 120);
    api.handleDragStop(api.nimbusLeft.value, baseTop - 120);
    expect(api.nimbusTop.value).toBe(baseTop - 120);

    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 900 });
    window.dispatchEvent(new Event('resize'));
    await nextTick();
    expect(api.nimbusTop.value).toBe(900 - 48 - 40 - 120);

    position.value = { left: 20, bottom: 40 };
    await nextTick();
    expect(api.nimbusLeft.value).toBe(20);
    expect(api.nimbusTop.value).toBe(900 - 48 - 40);

    wrapper.unmount();
  });

  it('defers container remount until dragStop and ignores stale gesture Y after mid-drag position change', async () => {
    const position = ref<NimbusPosition | undefined>(undefined);
    const { api, wrapper } = mountNimbus({
      emit: vi.fn(),
      position,
    });

    const revBefore = api.layoutRevision.value;
    api.handleMouseDown();
    api.handleDragging(api.nimbusLeft.value, 500);

    // 拖拽期间切换位置到左侧
    position.value = { left: 20, top: 80 };
    await nextTick();
    expect(api.layoutRevision.value).toBe(revBefore);

    // 旧手势继续派发 dragging 与 dragStop，不能把已重置的 top 写回 520
    api.handleDragging(api.nimbusLeft.value, 520);
    api.handleDragStop(api.nimbusLeft.value, 520);

    expect(api.layoutRevision.value).toBe(revBefore + 1);
    expect(api.nimbusLeft.value).toBe(20);
    expect(api.nimbusTop.value).toBe(80);
    expect(api.dockSide.value).toBe('left');

    wrapper.unmount();
  });

  it('distinguishes click vs drag by displacement instead of press duration', () => {
    const emit = vi.fn();
    const { api, wrapper } = mountNimbus({ emit });

    // 长按不移动仍触发 click
    api.handleMouseDown();
    api.handleMouseUp();
    api.handleClick();
    expect(emit).toHaveBeenCalledTimes(1);
    expect(emit).toHaveBeenCalledWith('click');

    // 快速拖拽后抑制紧随其后的那一次 click
    api.handleMouseDown();
    api.handleDragging(api.nimbusLeft.value, api.nimbusTop.value - 20);
    api.handleDragStop(api.nimbusLeft.value, api.nimbusTop.value - 20);
    api.handleClick();
    expect(emit).toHaveBeenCalledTimes(1);

    // 下一次正常点击恢复触发
    api.handleMouseDown();
    api.handleMouseUp();
    api.handleClick();
    expect(emit).toHaveBeenCalledTimes(2);

    wrapper.unmount();
  });

  it('minimizes to the docked edge and restores the configured inset', async () => {
    const emit = vi.fn();
    const { api, wrapper } = mountNimbus({
      emit,
      position: { left: 32, bottom: 40 },
    });

    expect(api.dockSide.value).toBe('left');
    api.handleMinimize();
    expect(api.isMinimize.value).toBe(true);
    expect(api.nimbusLeft.value).toBe(0);
    expect(emit).toHaveBeenCalledWith('minimize', true);

    api.handleMinimize();
    expect(api.isMinimize.value).toBe(false);
    expect(api.nimbusLeft.value).toBe(32);

    wrapper.unmount();
  });

  it('syncs minimize state from an external getter', async () => {
    const isMinimize = ref(false);
    const { api, wrapper } = mountNimbus({
      emit: vi.fn(),
      isMinimize,
    });

    isMinimize.value = true;
    await nextTick();
    expect(api.isMinimize.value).toBe(true);
    expect(api.nimbusLeft.value).toBe(1920 - 48);

    wrapper.unmount();
  });

  it('restores minimized dock and vertical offset from cache', () => {
    writeFloatingWindowCache({
      nimbusDragDeltaY: -100,
      nimbusMinimized: true,
    });
    const { api, wrapper } = mountNimbus({ emit: vi.fn() });

    expect(api.isMinimize.value).toBe(true);
    expect(api.dockSide.value).toBe('right');
    expect(api.nimbusLeft.value).toBe(1920 - 48);
    expect(api.nimbusTop.value).toBe(1080 - 48 - 40 - 100);

    wrapper.unmount();
  });

  it('saves minimize and vertical drag into the same cache', () => {
    const { api, wrapper } = mountNimbus({ emit: vi.fn() });
    const baseTop = api.nimbusTop.value;

    api.handleDragStop(api.nimbusLeft.value, baseTop - 40);
    api.handleMinimize();

    expect(readFloatingWindowCache()).toMatchObject({
      nimbusDragDeltaY: -40,
      nimbusMinimized: true,
    });

    wrapper.unmount();
  });

  it('does not throw during setup when window is undefined (SSR)', () => {
    const savedWindow = globalThis.window;
    vi.stubGlobal('window', undefined);
    try {
      const api = useNimbus({ emit: vi.fn(), size: 60, position: { left: 10, top: 20 } });
      expect(api.dimensions.value.container).toBe(60);
      expect(api.nimbusLeft.value).toBe(0);
      expect(api.nimbusTop.value).toBe(0);
    } finally {
      vi.stubGlobal('window', savedWindow);
    }
  });
});
