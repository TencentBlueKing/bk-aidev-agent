/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { afterEach, describe, expect, it } from 'vitest';

import {
  FLOATING_WINDOW_STORAGE_KEY,
  parseFloatingWindowCache,
  readFloatingWindowCache,
  resolveFloatingWindowGeometry,
  writeFloatingWindowCache,
} from '../floating-window-cache';

import type { FloatingWindowGeometryLimits, FloatingWindowViewport } from '../floating-window-cache';

const viewport: FloatingWindowViewport = { width: 1920, height: 1080 };
const limits: FloatingWindowGeometryLimits = {
  minWidth: 400,
  minHeight: 400,
  maxWidth: 1536,
  maxHeight: 1080,
};

describe('floating window cache', () => {
  afterEach(() => {
    localStorage.removeItem(FLOATING_WINDOW_STORAGE_KEY);
  });

  it('returns null for missing, corrupt, and unknown versions', () => {
    expect(readFloatingWindowCache()).toBeNull();
    expect(parseFloatingWindowCache('{')).toBeNull();
    expect(parseFloatingWindowCache(JSON.stringify({ version: 2, x: 1 }))).toBeNull();
    expect(parseFloatingWindowCache(JSON.stringify(['nope']))).toBeNull();
  });

  it('keeps valid fields when one field has the wrong type', () => {
    const cache = parseFloatingWindowCache(
      JSON.stringify({
        version: 1,
        fullscreen: true,
        x: '12',
        y: 20,
        width: 480,
        height: 640,
      }),
    );

    expect(cache?.fullscreen).toBe(true);
    expect(cache?.x).toBeUndefined();
    expect(resolveFloatingWindowGeometry(cache, viewport, limits)).toBeNull();
  });

  it('accepts a frame that stays fully on screen and rejects ones the user cannot drag', () => {
    const visible = {
      version: 1,
      compressed: false,
      x: 80,
      y: 24,
      width: 480,
      height: 640,
    };
    expect(resolveFloatingWindowGeometry(visible, viewport, limits)).toEqual({
      compressed: false,
      x: 80,
      y: 24,
      width: 480,
      height: 640,
    });

    expect(resolveFloatingWindowGeometry({ ...visible, x: 1800 }, viewport, limits)).toBeNull();
    expect(resolveFloatingWindowGeometry({ ...visible, y: -2 }, viewport, limits)).toBeNull();
    expect(resolveFloatingWindowGeometry({ ...visible, height: 100 }, viewport, limits)).toBeNull();
    expect(resolveFloatingWindowGeometry({ ...visible, width: 1600 }, viewport, limits)).toBeNull();
    expect(resolveFloatingWindowGeometry({ ...visible, y: 40, height: 1080 }, viewport, limits)).toBeNull();
  });

  it('merges later writes without dropping fullscreen or nimbus fields', () => {
    writeFloatingWindowCache({
      fullscreen: true,
      nimbusDragDeltaY: -20,
      nimbusMinimized: true,
    });
    writeFloatingWindowCache({
      compressed: false,
      height: 640,
      width: 480,
      x: 80,
      y: 24,
    });

    expect(readFloatingWindowCache()).toMatchObject({
      compressed: false,
      fullscreen: true,
      height: 640,
      nimbusDragDeltaY: -20,
      nimbusMinimized: true,
      width: 480,
      x: 80,
      y: 24,
    });
  });
});
