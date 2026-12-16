/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { FLOATING_WINDOW_STORAGE_KEY, writeFloatingWindowCache } from '../../utils/floating-window-cache';
import { createComponentManager } from '../component-manager';

describe('ComponentManager floating window restore', () => {
  beforeEach(() => {
    localStorage.removeItem(FLOATING_WINDOW_STORAGE_KEY);
  });

  afterEach(() => {
    localStorage.removeItem(FLOATING_WINDOW_STORAGE_KEY);
  });

  it('restores compressed height from cache so the header icon matches the window', () => {
    writeFloatingWindowCache({ compressed: true });
    const manager = createComponentManager();
    expect(manager.isCompressed.value).toBe(true);
  });

  it('reads an unwrapped position object from the mounted container', () => {
    const manager = createComponentManager();
    manager.setContainerRef({
      toggleCompression: () => undefined,
      positionAndSize: { x: 80, y: 24, width: 480, height: 640 },
    });
    expect(manager.container.positionAndSize.value).toEqual({
      x: 80,
      y: 24,
      width: 480,
      height: 640,
    });
  });

  it('keeps compressed when the mounted container exposes a bare boolean', () => {
    writeFloatingWindowCache({ compressed: true });
    const manager = createComponentManager();
    manager.setContainerRef({
      toggleCompression: () => undefined,
      isCompressed: true,
    });
    expect(manager.isCompressed.value).toBe(true);
  });

  it('restores nimbus minimized from cache ahead of the default', () => {
    writeFloatingWindowCache({ nimbusMinimized: true });
    const manager = createComponentManager({ initialNimbusMinimized: false });
    expect(manager.nimbusMinimized.value).toBe(true);
  });

  it('reads layout and prepare callbacks before the panel becomes visible', () => {
    const manager = createComponentManager();
    const order: string[] = [];
    manager.setContainerRef({
      toggleCompression: () => undefined,
      applyPersistedLayout: () => {
        order.push(manager.panelVisible.value ? 'apply-visible' : 'apply-hidden');
      },
    });
    manager.setPrepareShow(() => {
      order.push(manager.panelVisible.value ? 'prepare-visible' : 'prepare-hidden');
    });

    manager.showPanel();
    expect(manager.panelVisible.value).toBe(true);
    expect(order).toEqual(['apply-hidden', 'prepare-hidden']);

    manager.showPanel();
    expect(order).toEqual(['apply-hidden', 'prepare-hidden']);

    manager.hidePanel();
    manager.showPanel();
    expect(order).toEqual(['apply-hidden', 'prepare-hidden', 'apply-hidden', 'prepare-hidden']);
  });
});
