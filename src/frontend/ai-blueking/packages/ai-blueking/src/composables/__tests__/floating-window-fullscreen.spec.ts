/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { nextTick } from 'vue';

import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  FLOATING_WINDOW_STORAGE_KEY,
  readFloatingWindowCache,
  writeFloatingWindowCache,
} from '../../utils/floating-window-cache';
import { createFloatingFullscreenSync } from '../floating-window-fullscreen';

describe('floating window fullscreen sync', () => {
  afterEach(() => {
    localStorage.removeItem(FLOATING_WINDOW_STORAGE_KEY);
    document.body.innerHTML = '';
  });

  function mountTarget(): HTMLElement {
    const root = document.createElement('div');
    root.className = 'ai-blueking-v2';
    const target = document.createElement('div');
    target.className = 'ai-full-screen-wrapper';
    root.appendChild(target);
    document.body.appendChild(root);
    return target;
  }

  it('remembers fullscreen and does not clear it when closing unmounts the node', () => {
    const target = mountTarget();
    let current: Element | null = null;
    const sync = createFloatingFullscreenSync({
      expandForFullscreen: async () => undefined,
      getFullscreenElement: () => current,
    });
    sync.start();

    current = target;
    document.dispatchEvent(new Event('fullscreenchange'));
    expect(readFloatingWindowCache()?.fullscreen).toBe(true);

    sync.markPanelClosing();
    current = null;
    document.dispatchEvent(new Event('fullscreenchange'));
    expect(readFloatingWindowCache()?.fullscreen).toBe(true);

    sync.stop();
  });

  it('clears fullscreen when the user exits while the panel is still open', () => {
    const target = mountTarget();
    let current: Element | null = target;
    const sync = createFloatingFullscreenSync({
      expandForFullscreen: async () => undefined,
      getFullscreenElement: () => current,
    });
    sync.start();
    document.dispatchEvent(new Event('fullscreenchange'));

    current = null;
    document.dispatchEvent(new Event('fullscreenchange'));
    expect(readFloatingWindowCache()?.fullscreen).toBe(false);

    sync.stop();
  });

  it('leaves a saved fullscreen flag alone when some other fullscreen exits', () => {
    writeFloatingWindowCache({ fullscreen: true });
    const sync = createFloatingFullscreenSync({
      expandForFullscreen: async () => undefined,
      getFullscreenElement: () => null,
    });
    sync.start();
    document.dispatchEvent(new Event('fullscreenchange'));
    expect(readFloatingWindowCache()?.fullscreen).toBe(true);
    sync.stop();
  });

  it('expands the side panel and requests fullscreen on the existing target', async () => {
    writeFloatingWindowCache({ fullscreen: true });
    const target = mountTarget();
    const requestFullscreen = vi.fn().mockResolvedValue(undefined);
    let expanded = false;
    const sync = createFloatingFullscreenSync({
      expandForFullscreen: async () => {
        expanded = true;
      },
      requestFullscreen,
    });

    await sync.restoreOnOpen();

    expect(expanded).toBe(true);
    expect(requestFullscreen).toHaveBeenCalledWith(target);
  });

  it('keeps the fullscreen flag when close happens after the request was sent', async () => {
    writeFloatingWindowCache({ fullscreen: true });
    mountTarget();
    let finishRequest: () => void = () => undefined;
    const requestFullscreen = vi.fn(
      () =>
        new Promise<void>(resolve => {
          finishRequest = resolve;
        }),
    );
    const exitFullscreen = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(document, 'exitFullscreen', {
      configurable: true,
      value: exitFullscreen,
    });
    const sync = createFloatingFullscreenSync({
      expandForFullscreen: async () => undefined,
      requestFullscreen,
    });

    const restoring = sync.restoreOnOpen();
    await nextTick();
    await nextTick();
    expect(requestFullscreen).toHaveBeenCalledTimes(1);

    sync.markPanelClosing();
    finishRequest();
    await restoring;
    document.dispatchEvent(new Event('fullscreenchange'));

    expect(exitFullscreen).toHaveBeenCalled();
    expect(readFloatingWindowCache()?.fullscreen).toBe(true);
  });

  it('does not request fullscreen after the panel closes during restore', async () => {
    writeFloatingWindowCache({ fullscreen: true });
    mountTarget();
    let finishExpand: () => void = () => undefined;
    const expandForFullscreen = new Promise<void>(resolve => {
      finishExpand = resolve;
    });
    const requestFullscreen = vi.fn().mockResolvedValue(undefined);
    const sync = createFloatingFullscreenSync({
      expandForFullscreen: () => expandForFullscreen,
      requestFullscreen,
    });

    const restoring = sync.restoreOnOpen();
    sync.markPanelClosing();
    finishExpand();
    await restoring;

    expect(requestFullscreen).not.toHaveBeenCalled();
  });

  it('does not expand or request fullscreen when the flag is off', async () => {
    mountTarget();
    const requestFullscreen = vi.fn().mockResolvedValue(undefined);
    let expanded = false;
    const sync = createFloatingFullscreenSync({
      expandForFullscreen: async () => {
        expanded = true;
      },
      requestFullscreen,
    });

    await sync.restoreOnOpen();

    expect(expanded).toBe(false);
    expect(requestFullscreen).not.toHaveBeenCalled();
  });
});
