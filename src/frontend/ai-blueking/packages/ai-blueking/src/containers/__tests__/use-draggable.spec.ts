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
import { defineComponent, nextTick, watch } from 'vue';

import { mount } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  FLOATING_WINDOW_STORAGE_KEY,
  readFloatingWindowCache,
  writeFloatingWindowCache,
} from '../../utils/floating-window-cache';
import { useDraggable } from '../use-draggable';

import type { UseDraggableOptions, UseDraggableReturn } from '../types';

function mountDraggable(options: UseDraggableOptions = {}) {
  let api!: UseDraggableReturn;
  const wrapper = mount(
    defineComponent({
      setup() {
        api = useDraggable(options);
        return () => null;
      },
    }),
  );
  return { api, wrapper };
}

describe('useDraggable side panel geometry', () => {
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

  it('docked-right expand writes x before width so VDR can grow', async () => {
    const { api, wrapper } = mountDraggable({
      initWidth: 400,
      defaultLeft: 1520,
      maxWidthPercent: 80,
    });

    const promise = api.expandForSidePanel(560);
    expect(api.left.value).toBe(960);
    expect(api.width.value).toBe(400);

    await promise;
    expect(api.left.value).toBe(960);
    expect(api.width.value).toBe(960);
    expect(api.isSidePanelExpanded.value).toBe(true);

    wrapper.unmount();
  });

  it('notifies aside open together with widening after the x write', async () => {
    const events: string[] = [];
    const { api, wrapper } = mountDraggable({
      initWidth: 400,
      defaultLeft: 1520,
      maxWidthPercent: 80,
    });

    watch(
      () => api.left.value,
      () => events.push('left'),
    );
    watch(
      () => api.width.value,
      () => events.push('width'),
    );

    await api.expandForSidePanel(560, {
      onBeforeSizeChange: () => events.push('aside'),
    });

    expect(events).toEqual(['left', 'aside', 'width']);

    wrapper.unmount();
  });

  it('skips geometry when the window is already wide enough for the aside', async () => {
    const onBeforeSizeChange = vi.fn();
    const { api, wrapper } = mountDraggable({
      initWidth: 1000,
      defaultLeft: 920,
      minWidth: 400,
      maxWidthPercent: 80,
    });

    await api.expandForSidePanel(560, { onBeforeSizeChange });
    expect(api.left.value).toBe(920);
    expect(api.width.value).toBe(1000);
    expect(onBeforeSizeChange).toHaveBeenCalledTimes(1);

    const collapsePromise = api.collapseSidePanel();
    await collapsePromise;
    expect(api.left.value).toBe(920);
    expect(api.width.value).toBe(1000);

    wrapper.unmount();
  });

  it('skips shift when there is enough room on the right', async () => {
    const { api, wrapper } = mountDraggable({
      initWidth: 400,
      defaultLeft: 100,
      maxWidthPercent: 80,
    });

    const promise = api.expandForSidePanel(560);
    expect(api.left.value).toBe(100);

    await promise;
    expect(api.left.value).toBe(100);
    expect(api.width.value).toBe(960);

    await api.collapseSidePanel();
    expect(api.left.value).toBe(100);
    expect(api.width.value).toBe(400);

    wrapper.unmount();
  });

  it('collapse shrinks width first then restores the pre-expand position', async () => {
    const { api, wrapper } = mountDraggable({
      initWidth: 400,
      defaultLeft: 1520,
      maxWidthPercent: 80,
    });

    await api.expandForSidePanel(560);
    expect(api.left.value).toBe(960);
    expect(api.width.value).toBe(960);

    const promise = api.collapseSidePanel();
    expect(api.width.value).toBe(400);
    expect(api.left.value).toBe(960);

    await promise;
    expect(api.left.value).toBe(1520);
    expect(api.width.value).toBe(400);
    expect(api.isSidePanelExpanded.value).toBe(false);

    wrapper.unmount();
  });

  it('collapse keeps left edge after user drag while expanded invalidates the snapshot', async () => {
    const { api, wrapper } = mountDraggable({
      initWidth: 400,
      defaultLeft: 1520,
      maxWidthPercent: 80,
    });

    await api.expandForSidePanel(560);
    api.handleDragging(300, 0);
    api.handleDragStop(300, 0);

    await api.collapseSidePanel();
    expect(api.left.value).toBe(300);
    expect(api.width.value).toBe(400);
    expect(api.isSidePanelExpanded.value).toBe(false);

    wrapper.unmount();
  });

  it('collapse still restores docked-right position when clicking the toggle jitters the drag handle', async () => {
    const { api, wrapper } = mountDraggable({
      initWidth: 400,
      defaultLeft: 1520,
      maxWidthPercent: 80,
    });

    await api.expandForSidePanel(560);
    // 侧栏开关画在拖拽手柄（Header）上，点击时鼠标抖几像素也会发出真实的 dragging/dragStop
    api.handleDragging(962, 1);
    api.handleDragStop(962, 1);

    await api.collapseSidePanel();
    expect(api.left.value).toBe(1520);
    expect(api.width.value).toBe(400);

    wrapper.unmount();
  });

  it('clamps expand when viewport cannot fit extra width', async () => {
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 800 });
    const { api, wrapper } = mountDraggable({
      initWidth: 400,
      defaultLeft: 400,
      maxWidthPercent: 100,
    });

    await api.expandForSidePanel(560);
    expect(api.left.value).toBe(0);
    expect(api.width.value).toBe(800);

    wrapper.unmount();
  });

  it('ignores a second expand while already expanded', async () => {
    const { api, wrapper } = mountDraggable({
      initWidth: 400,
      defaultLeft: 1520,
      maxWidthPercent: 80,
    });

    const first = api.expandForSidePanel(560);
    await api.expandForSidePanel(560);
    await first;

    expect(api.left.value).toBe(960);
    expect(api.width.value).toBe(960);

    wrapper.unmount();
  });

  it('abortSidePanelSequence restores the start layout', async () => {
    const { api, wrapper } = mountDraggable({
      initWidth: 400,
      defaultLeft: 1520,
      maxWidthPercent: 80,
    });

    const promise = api.expandForSidePanel(560);
    expect(api.left.value).toBe(960);
    api.abortSidePanelSequence();
    await promise;
    await nextTick();

    expect(api.left.value).toBe(1520);
    expect(api.width.value).toBe(400);
    expect(api.isSidePanelExpanded.value).toBe(false);

    wrapper.unmount();
  });

  it('drag while collapsed discards expanded snapshot so next expand uses current geometry', async () => {
    const { api, wrapper } = mountDraggable({
      initWidth: 400,
      defaultLeft: 1520,
      maxWidthPercent: 80,
    });

    await api.expandForSidePanel(560);
    await api.collapseSidePanel();
    api.handleDragStop(100, 0);
    await api.expandForSidePanel(560);

    expect(api.left.value).toBe(100);
    expect(api.width.value).toBe(960);

    wrapper.unmount();
  });

  it('refuses to shrink the window below the main column plus the open aside', async () => {
    const { api, wrapper } = mountDraggable({
      initWidth: 400,
      defaultLeft: 100,
      minWidth: 400,
      maxWidthPercent: 80,
    });

    await api.expandForSidePanel(560);
    expect(api.minWidth.value).toBe(960);

    api.handleResizing(100, 0, 500, 800);
    expect(api.width.value).toBe(960);

    api.setSidePanelWidth(400);
    expect(api.minWidth.value).toBe(800);
    api.handleResizing(100, 0, 700, 800);
    expect(api.width.value).toBe(800);

    await api.collapseSidePanel();
    expect(api.minWidth.value).toBe(400);
    api.handleResizing(100, 0, 300, 800);
    expect(api.width.value).toBe(400);

    wrapper.unmount();
  });

  it('keeps an already-wide window from being dragged under the main column floor', async () => {
    const { api, wrapper } = mountDraggable({
      initWidth: 1200,
      defaultLeft: 100,
      minWidth: 400,
      maxWidthPercent: 80,
    });

    await api.expandForSidePanel(560);
    expect(api.width.value).toBe(1200);

    api.handleResizeStop(100, 0, 900, 800);
    expect(api.width.value).toBe(960);

    wrapper.unmount();
  });
});

describe('useDraggable floating window cache', () => {
  const originalInnerWidth = window.innerWidth;
  const originalInnerHeight = window.innerHeight;

  function resizeViewport(width: number, height: number): void {
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: width });
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: height });
    window.dispatchEvent(new Event('resize'));
  }

  beforeEach(() => {
    localStorage.removeItem(FLOATING_WINDOW_STORAGE_KEY);
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1920 });
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 1080 });
  });

  afterEach(() => {
    localStorage.removeItem(FLOATING_WINDOW_STORAGE_KEY);
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalInnerWidth });
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: originalInnerHeight });
  });

  it('restores a saved frame and compression before the window is shown', () => {
    writeFloatingWindowCache({
      compressed: true,
      fullscreen: true,
      height: 640,
      width: 480,
      x: 80,
      y: 24,
    });

    const { api, wrapper } = mountDraggable();

    expect(api.left.value).toBe(80);
    expect(api.top.value).toBe(24);
    expect(api.width.value).toBe(480);
    expect(api.height.value).toBe(640);
    expect(api.isCompressed.value).toBe(true);
    expect(readFloatingWindowCache()?.fullscreen).toBe(true);

    wrapper.unmount();
  });

  it('falls back to the default docked placement when the cache is off-screen or corrupt', () => {
    localStorage.setItem(FLOATING_WINDOW_STORAGE_KEY, '{');
    const corrupt = mountDraggable();
    expect(corrupt.api.left.value).toBe(1920 - 400);
    expect(corrupt.api.top.value).toBe(0);
    expect(corrupt.api.height.value).toBe(1080);
    corrupt.wrapper.unmount();

    writeFloatingWindowCache({
      compressed: true,
      fullscreen: true,
      height: 500,
      width: 400,
      x: 1800,
      y: 0,
    });
    const offscreen = mountDraggable();
    expect(offscreen.api.left.value).toBe(1920 - 400);
    expect(offscreen.api.isCompressed.value).toBe(false);
    expect(readFloatingWindowCache()?.fullscreen).toBe(true);
    offscreen.wrapper.unmount();
  });

  it('keeps a restored frame on screen when the viewport shrinks', async () => {
    writeFloatingWindowCache({
      compressed: false,
      height: 640,
      width: 480,
      x: 80,
      y: 24,
    });
    const { api, wrapper } = mountDraggable();

    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1800 });
    window.dispatchEvent(new Event('resize'));
    await nextTick();

    expect(api.left.value).toBeGreaterThanOrEqual(0);
    expect(api.left.value + api.width.value).toBeLessThanOrEqual(1800);
    expect(api.height.value).toBe(640);
    expect(readFloatingWindowCache()?.x ?? 0).toBeLessThan(1800);
    expect(readFloatingWindowCache()?.height).toBe(640);

    wrapper.unmount();
  });

  it('fits an oversized and low window inside the new viewport before saving it', () => {
    writeFloatingWindowCache({ x: 920, y: 640, width: 1000, height: 400 });
    const { api, wrapper } = mountDraggable({ maxWidthPercent: 100 });

    resizeViewport(800, 600);

    expect(api.left.value).toBe(0);
    expect(api.top.value).toBe(200);
    expect(api.width.value).toBe(800);
    expect(api.height.value).toBe(400);
    expect(readFloatingWindowCache()).toMatchObject({ x: 0, y: 200, width: 800, height: 400 });

    resizeViewport(320, 300);
    expect(readFloatingWindowCache()).toMatchObject({ x: 0, y: 0, width: 320, height: 300 });
    api.applyPersistedLayout();
    expect(api.width.value).toBe(320);
    expect(api.height.value).toBe(300);

    wrapper.unmount();
  });

  it('restores the default frame for the current screen after a compressed resize', async () => {
    const { api, wrapper } = mountDraggable();
    api.toggleCompression();
    resizeViewport(1280, 900);
    expect(readFloatingWindowCache()).toMatchObject({ x: 880, y: 100, width: 400, height: 800, compressed: true });

    api.toggleCompression();
    await nextTick();

    expect(api.left.value).toBe(880);
    expect(api.height.value).toBe(900);
    expect(readFloatingWindowCache()).toMatchObject({ x: 880, y: 0, width: 400, height: 900, compressed: false });

    wrapper.unmount();
  });

  it('keeps compressed geometry visible even when the viewport is shorter than the compressed height', () => {
    const { api, wrapper } = mountDraggable({ compressedPadding: 12 });
    api.toggleCompression();
    resizeViewport(800, 600);
    expect(api.height.value).toBe(600);
    expect(readFloatingWindowCache()).toMatchObject({ x: 388, y: 0, width: 400, height: 600, compressed: true });

    wrapper.unmount();
  });

  it('keeps the left edge on a height-only browser resize after resizing the right edge', () => {
    const { api, wrapper } = mountDraggable();
    api.handleDragStop(100, 0);
    api.handleResizeStop(100, 0, 700, 800);

    resizeViewport(1920, 900);

    expect(api.left.value).toBe(100);
    expect(readFloatingWindowCache()).toMatchObject({ x: 100, width: 700 });

    wrapper.unmount();
  });

  it('keeps the compressed frame when closing directly from an expanded aside', async () => {
    const { api, wrapper } = mountDraggable({ maxWidthPercent: 80 });
    await api.expandForSidePanel(560);
    api.toggleCompression();
    await nextTick();
    expect(api.left.value + api.width.value).toBeLessThanOrEqual(1920);
    expect(readFloatingWindowCache()).toMatchObject({ width: 400, height: 800, y: 280, compressed: true });

    api.abortSidePanelSequence();
    api.applyPersistedLayout();

    expect(api.isSidePanelExpanded.value).toBe(false);
    expect(api.isCompressed.value).toBe(true);
    expect(api.height.value).toBe(800);
    expect(api.top.value).toBe(280);
    expect(readFloatingWindowCache()).toMatchObject({ x: 1520, y: 280, width: 400, height: 800, compressed: true });

    wrapper.unmount();
  });

  it('rolls back only the horizontal aside layout after a vertical resize', async () => {
    const { api, wrapper } = mountDraggable({ maxWidthPercent: 80 });
    await api.expandForSidePanel(560);
    api.handleResizeStop(960, 40, 960, 800);
    api.abortSidePanelSequence();
    api.applyPersistedLayout();

    expect(api.height.value).toBe(800);
    expect(api.top.value).toBe(40);
    expect(readFloatingWindowCache()).toMatchObject({ x: 1520, y: 40, width: 400, height: 800, compressed: false });

    wrapper.unmount();
  });

  it('persists only the main column on browser resize after dragging an expanded aside', async () => {
    const { api, wrapper } = mountDraggable({ maxWidthPercent: 80 });
    await api.expandForSidePanel(560);
    api.handleDragStop(300, 0);
    expect(readFloatingWindowCache()).toMatchObject({ x: 300, width: 400 });

    resizeViewport(1920, 900);
    expect(api.width.value).toBe(960);
    expect(readFloatingWindowCache()).toMatchObject({ x: 300, width: 400, height: 900 });
    api.abortSidePanelSequence();
    expect(api.width.value).toBe(400);
    api.applyPersistedLayout();
    expect(api.width.value).toBe(400);
    expect(api.left.value).toBe(300);

    wrapper.unmount();
  });

  it('keeps the collapsed frame on screen when an expanded aside outlives a viewport shrink', async () => {
    const { api, wrapper } = mountDraggable({ maxWidthPercent: 80 });
    await api.expandForSidePanel(560);
    api.toggleCompression();
    resizeViewport(1280, 900);
    expect(readFloatingWindowCache()).toMatchObject({ x: 880, y: 100, width: 400, height: 800, compressed: true });
    api.abortSidePanelSequence();
    api.applyPersistedLayout();
    expect(api.left.value).toBe(880);
    expect(api.isCompressed.value).toBe(true);

    wrapper.unmount();
  });

  it('stores the main column after the open side panel grows and the window is resized', async () => {
    const { api, wrapper } = mountDraggable({
      initWidth: 400,
      defaultLeft: 100,
      minWidth: 400,
      maxWidthPercent: 100,
    });

    await api.expandForSidePanel(560);
    api.setSidePanelWidth(600);
    api.handleResizeStop(100, 0, 1000, 800);

    expect(readFloatingWindowCache()?.width).toBe(400);

    wrapper.unmount();
  });

  it('does not persist the side panel width or replay it over a later compressed frame', async () => {
    const { api, wrapper } = mountDraggable({
      initWidth: 400,
      defaultLeft: 1520,
      defaultHeight: 1080,
      compressedHeight: 800,
      maxWidthPercent: 80,
    });

    await api.expandForSidePanel(560);
    expect(readFloatingWindowCache()?.width).not.toBe(960);

    await api.collapseSidePanel();
    api.toggleCompression();
    await nextTick();
    api.abortSidePanelSequence();

    expect(api.isCompressed.value).toBe(true);
    expect(api.height.value).toBe(800);
    expect(readFloatingWindowCache()).toMatchObject({
      compressed: true,
      height: 800,
    });

    wrapper.unmount();
  });

  it('saves the frame when the user finishes a drag', () => {
    const { api, wrapper } = mountDraggable({ defaultHeight: 800 });

    api.handleDragStop(120, 36);

    expect(readFloatingWindowCache()).toMatchObject({
      compressed: false,
      height: 800,
      width: 400,
      x: 120,
      y: 36,
    });

    wrapper.unmount();
  });

  it('does not save an out-of-bounds offset for a full-height window', () => {
    const { api, wrapper } = mountDraggable();

    api.handleDragStop(120, 36);

    expect(api.top.value).toBe(0);
    expect(readFloatingWindowCache()).toMatchObject({ x: 120, y: 0, width: 400, height: 1080 });

    wrapper.unmount();
  });

  it('reapplies the cache on open and drops it when the viewport can no longer hold it', () => {
    writeFloatingWindowCache({
      compressed: false,
      height: 640,
      width: 480,
      x: 80,
      y: 24,
    });
    const { api, wrapper } = mountDraggable();
    expect(api.left.value).toBe(80);

    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 420 });
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 500 });
    api.applyPersistedLayout();

    expect(api.left.value).toBe(20);
    expect(api.top.value).toBe(0);
    expect(api.width.value).toBe(400);
    expect(api.height.value).toBe(500);
    expect(api.isCompressed.value).toBe(false);

    wrapper.unmount();
  });
});
