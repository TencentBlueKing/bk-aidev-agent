/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

/** 浮窗布局缓存。只存在当前浏览器，刷新后仍可恢复。 */
export const FLOATING_WINDOW_STORAGE_KEY = 'bk-ai-blueking:floating-window';

export const FLOATING_WINDOW_CACHE_VERSION = 1;

/** 贴边时允许的亚像素误差，避免浮点把可见窗口判成越界 */
const EDGE_EPSILON = 1;

export interface FloatingWindowCache {
  /** 缩小高度 */
  compressed?: boolean;
  /** 侧栏内容的浏览器全屏 */
  fullscreen?: boolean;
  height?: number;
  /** 悬浮球相对配置位置的竖向偏移 */
  nimbusDragDeltaY?: number;
  nimbusMinimized?: boolean;
  version: number;
  width?: number;
  x?: number;
  y?: number;
}

export interface FloatingWindowCachePatch {
  compressed?: boolean;
  fullscreen?: boolean;
  height?: number;
  nimbusDragDeltaY?: number;
  nimbusMinimized?: boolean;
  width?: number;
  x?: number;
  y?: number;
}

export interface FloatingWindowGeometry {
  compressed: boolean;
  height: number;
  width: number;
  x: number;
  y: number;
}

export interface FloatingWindowGeometryLimits {
  maxHeight: number;
  maxWidth: number;
  minHeight: number;
  minWidth: number;
}

export interface FloatingWindowViewport {
  height: number;
  width: number;
}

/**
 * 保存的矩形必须完整落在当前视口内，且不小于/不大于浮窗允许的尺寸。
 * 贴边、越界或换了更小的屏幕时返回 false，调用方改用默认可见位置。
 */
export function isRestorableFloatingGeometry(
  frame: Pick<FloatingWindowGeometry, 'height' | 'width' | 'x' | 'y'>,
  viewport: FloatingWindowViewport,
  limits: FloatingWindowGeometryLimits,
): boolean {
  const { x, y, width, height } = frame;
  const numbers = [x, y, width, height, limits.minWidth, limits.minHeight, limits.maxWidth, limits.maxHeight];
  if (!numbers.every(Number.isFinite)) {
    return false;
  }
  if (width < limits.minWidth || height < limits.minHeight) {
    return false;
  }
  if (width > limits.maxWidth || height > limits.maxHeight) {
    return false;
  }
  if (width > viewport.width || height > viewport.height) {
    return false;
  }
  if (x < -EDGE_EPSILON || y < -EDGE_EPSILON) {
    return false;
  }
  if (x + width > viewport.width + EDGE_EPSILON || y + height > viewport.height + EDGE_EPSILON) {
    return false;
  }
  return true;
}

/**
 * 解析缓存文本。版本不对、JSON 损坏或根节点不是对象时返回 null。
 * 单个字段类型不对时丢掉该字段，其它字段仍可用。
 */
export function parseFloatingWindowCache(raw: string): FloatingWindowCache | null {
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!isRecord(parsed) || parsed.version !== FLOATING_WINDOW_CACHE_VERSION) {
      return null;
    }

    const cache: FloatingWindowCache = { version: FLOATING_WINDOW_CACHE_VERSION };
    assignBoolean(cache, 'compressed', readBoolean(parsed, 'compressed'));
    assignBoolean(cache, 'fullscreen', readBoolean(parsed, 'fullscreen'));
    assignBoolean(cache, 'nimbusMinimized', readBoolean(parsed, 'nimbusMinimized'));
    assignNumber(cache, 'height', readFiniteNumber(parsed, 'height'));
    assignNumber(cache, 'nimbusDragDeltaY', readFiniteNumber(parsed, 'nimbusDragDeltaY'));
    assignNumber(cache, 'width', readFiniteNumber(parsed, 'width'));
    assignNumber(cache, 'x', readFiniteNumber(parsed, 'x'));
    assignNumber(cache, 'y', readFiniteNumber(parsed, 'y'));
    return cache;
  } catch {
    return null;
  }
}

export function readFloatingWindowCache(): FloatingWindowCache | null {
  try {
    if (typeof localStorage === 'undefined') {
      return null;
    }
    const raw = localStorage.getItem(FLOATING_WINDOW_STORAGE_KEY);
    if (!raw) {
      return null;
    }
    return parseFloatingWindowCache(raw);
  } catch {
    return null;
  }
}

/**
 * 读出可恢复的位置和尺寸。缺字段、越界或完全落到屏幕外时返回 null。
 */
export function resolveFloatingWindowGeometry(
  cache: FloatingWindowCache | null,
  viewport: FloatingWindowViewport,
  limits: FloatingWindowGeometryLimits,
): FloatingWindowGeometry | null {
  if (!cache || !isPositiveViewport(viewport)) {
    return null;
  }
  const { x, y, width, height } = cache;
  if (x === undefined || y === undefined || width === undefined || height === undefined) {
    return null;
  }
  const frame: FloatingWindowGeometry = {
    compressed: cache.compressed === true,
    height,
    width,
    x,
    y,
  };
  if (!isRestorableFloatingGeometry(frame, viewport, limits)) {
    return null;
  }
  return frame;
}

/** 合并写入。失败时保持已有缓存，不抛到界面。 */
export function writeFloatingWindowCache(patch: FloatingWindowCachePatch): void {
  try {
    if (typeof localStorage === 'undefined') {
      return;
    }
    const current = readFloatingWindowCache();
    const next: FloatingWindowCache = {
      ...current,
      ...patch,
      version: FLOATING_WINDOW_CACHE_VERSION,
    };
    localStorage.setItem(FLOATING_WINDOW_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // 隐私模式或配额不足时，本次会话仍使用内存中的布局
  }
}

function assignBoolean(
  cache: FloatingWindowCache,
  key: 'compressed' | 'fullscreen' | 'nimbusMinimized',
  value: boolean | undefined,
): void {
  if (value !== undefined) {
    cache[key] = value;
  }
}

function assignNumber(
  cache: FloatingWindowCache,
  key: 'height' | 'nimbusDragDeltaY' | 'width' | 'x' | 'y',
  value: number | undefined,
): void {
  if (value !== undefined) {
    cache[key] = value;
  }
}

function isPositiveViewport(viewport: FloatingWindowViewport): boolean {
  return (
    Number.isFinite(viewport.width) && Number.isFinite(viewport.height) && viewport.width > 0 && viewport.height > 0
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function readBoolean(record: Record<string, unknown>, key: string): boolean | undefined {
  const value = record[key];
  return typeof value === 'boolean' ? value : undefined;
}

function readFiniteNumber(record: Record<string, unknown>, key: string): number | undefined {
  const value = record[key];
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}
