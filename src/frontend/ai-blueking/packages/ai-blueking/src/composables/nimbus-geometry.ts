/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

import type { NimbusOffset, NimbusPosition, NimbusSize, NimbusSizePreset } from '../types';

export const DEFAULT_NIMBUS_RIGHT = 16;
export const DEFAULT_NIMBUS_BOTTOM = 40;
export const MIN_NIMBUS_SIZE = 28;
export const MAX_NIMBUS_SIZE = 120;
export const MINIMIZE_OFFSET_RATIO = 0.54;

const PERCENT_OFFSET_RE = /^[+-]?(?:\d+\.?\d*|\.\d+)%$/;
const PX_OFFSET_RE = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:px)?$/i;

export type NimbusDockSide = 'left' | 'right';

export interface NimbusDimensions {
  container: number;
  img: number;
  mini: {
    fontSize: number;
    offset: number;
    size: number;
  };
  minimizeOffset: number;
  wrapper: number;
}

export interface ResolveNimbusLayoutInput {
  dragDeltaY?: number;
  isMinimized?: boolean;
  position?: NimbusPosition;
  size: number;
  viewportHeight: number;
  viewportWidth: number;
}

export interface NimbusLayout {
  baseLeft: number;
  baseTop: number;
  dockSide: NimbusDockSide;
  left: number;
  top: number;
}

const PRESET_DIMENSIONS: Record<NimbusSizePreset, NimbusDimensions> = {
  small: {
    container: 40,
    wrapper: 32,
    img: 24,
    mini: { size: 14, fontSize: 10, offset: -4 },
    minimizeOffset: Math.round(40 * MINIMIZE_OFFSET_RATIO),
  },
  normal: {
    container: 48,
    wrapper: 40,
    img: 32,
    mini: { size: 16, fontSize: 12, offset: -6 },
    minimizeOffset: Math.round(48 * MINIMIZE_OFFSET_RATIO),
  },
  large: {
    container: 56,
    wrapper: 48,
    img: 40,
    mini: { size: 18, fontSize: 14, offset: -6 },
    minimizeOffset: Math.round(56 * MINIMIZE_OFFSET_RATIO),
  },
};

function isNimbusSizePreset(size: NimbusSize): size is NimbusSizePreset {
  return size === 'small' || size === 'normal' || size === 'large';
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function scaleFromNormal(container: number): NimbusDimensions {
  const miniSize = clamp(Math.round((container * 16) / 48), 12, 24);
  const miniFontSize = clamp(Math.round((container * 12) / 48), 8, miniSize - 4);
  return {
    container,
    wrapper: Math.round((container * 40) / 48),
    img: Math.round((container * 32) / 48),
    mini: {
      size: miniSize,
      fontSize: miniFontSize,
      offset: Math.round((container * -6) / 48),
    },
    minimizeOffset: Math.round(container * MINIMIZE_OFFSET_RATIO),
  };
}

export function resolveNimbusDimensions(size?: NimbusSize): NimbusDimensions {
  if (size === undefined) {
    return PRESET_DIMENSIONS.normal;
  }
  if (isNimbusSizePreset(size)) {
    return PRESET_DIMENSIONS[size];
  }
  if (typeof size !== 'number' || !Number.isFinite(size) || size <= 0) {
    return PRESET_DIMENSIONS.normal;
  }
  return scaleFromNormal(Math.round(clamp(size, MIN_NIMBUS_SIZE, MAX_NIMBUS_SIZE)));
}

export function parseNimbusOffset(offset: NimbusOffset | undefined, viewportSpan: number): number | undefined {
  if (typeof offset === 'number') {
    return Number.isFinite(offset) ? offset : undefined;
  }
  if (typeof offset !== 'string') {
    return undefined;
  }

  const trimmed = offset.trim();
  if (!trimmed) {
    return undefined;
  }

  if (PERCENT_OFFSET_RE.test(trimmed)) {
    const percent = Number(trimmed.slice(0, -1));
    return Number.isFinite(percent) ? (viewportSpan * percent) / 100 : undefined;
  }

  if (PX_OFFSET_RE.test(trimmed)) {
    const parsed = Number(trimmed.replace(/px$/i, ''));
    return Number.isFinite(parsed) ? parsed : undefined;
  }

  return undefined;
}

export function resolveNimbusLayout(input: ResolveNimbusLayoutInput): NimbusLayout {
  const { viewportWidth, viewportHeight, size, position, isMinimized = false, dragDeltaY = 0 } = input;
  const normalizedSize = Math.round(size);
  const maxLeft = Math.max(0, Math.round(viewportWidth - normalizedSize));
  const maxTop = Math.max(0, Math.round(viewportHeight - normalizedSize));

  const parsedLeft = parseNimbusOffset(position?.left, viewportWidth);
  const parsedRight = parseNimbusOffset(position?.right, viewportWidth);
  const parsedTop = parseNimbusOffset(position?.top, viewportHeight);
  const parsedBottom = parseNimbusOffset(position?.bottom, viewportHeight);

  const unclampedLeft =
    parsedLeft !== undefined ? parsedLeft : viewportWidth - normalizedSize - (parsedRight ?? DEFAULT_NIMBUS_RIGHT);
  const unclampedTop =
    parsedTop !== undefined ? parsedTop : viewportHeight - normalizedSize - (parsedBottom ?? DEFAULT_NIMBUS_BOTTOM);

  const baseLeft = Math.round(clamp(unclampedLeft, 0, maxLeft));
  const baseTop = Math.round(clamp(unclampedTop, 0, maxTop));
  const dockSide: NimbusDockSide = baseLeft + normalizedSize / 2 < viewportWidth / 2 ? 'left' : 'right';
  const left = isMinimized ? (dockSide === 'left' ? 0 : maxLeft) : baseLeft;
  const top = Math.round(clamp(baseTop + dragDeltaY, 0, maxTop));

  return { baseLeft, baseTop, dockSide, left, top };
}
