/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { type MaybeRefOrGetter, type Ref, computed, onMounted, onUnmounted, ref, toValue, watch } from 'vue';

import { readFloatingWindowCache, writeFloatingWindowCache } from '../utils/floating-window-cache';
import { resolveNimbusDimensions, resolveNimbusLayout } from './nimbus-geometry';

import type { NimbusPosition, NimbusSize } from '../types';
import type { NimbusDimensions, NimbusDockSide, NimbusLayout } from './nimbus-geometry';

/** 竖向位移达到该阈值（px）视为拖拽，抑制紧随其后的 click 误触 */
const DRAG_CLICK_THRESHOLD = 3;

export interface UseNimbusEmit {
  (e: 'click'): void;
  (e: 'minimize', value: boolean): void;
}

export interface UseNimbusOptions {
  defaultMinimize?: boolean;
  emit: UseNimbusEmit;
  isMinimize?: MaybeRefOrGetter<boolean | undefined>;
  position?: MaybeRefOrGetter<NimbusPosition | undefined>;
  size?: MaybeRefOrGetter<NimbusSize | undefined>;
}

export interface UseNimbusReturn {
  /** 已提交到视图与拖拽层的尺寸（拖拽期间冻结，松手/取消后原子生效） */
  dimensions: Ref<NimbusDimensions>;
  dockSide: Ref<NimbusDockSide>;
  isDragging: Ref<boolean>;
  isHovering: Ref<boolean>;
  /** 逻辑最小化状态（双向绑定对外同步） */
  isMinimize: Ref<boolean>;
  layoutRevision: Ref<number>;
  nimbusLeft: Ref<number>;
  nimbusTop: Ref<number>;
  /** 已提交到视图的最小化状态（拖拽期间冻结，松手/取消后与坐标/尺寸原子生效） */
  renderedMinimize: Ref<boolean>;
  handleClick: () => void;
  handleDragCancel: () => void;
  handleDragging: (x: number, y: number) => void;
  handleDragStop: (x: number, y: number) => void;
  handleMinimize: () => void;
  handleMouseDown: () => void;
  handleMouseEnter: () => void;
  handleMouseLeave: () => void;
  handleMouseUp: () => void;
}

export function useNimbus(options: UseNimbusOptions): UseNimbusReturn {
  const { emit, defaultMinimize = false } = options;

  const targetDimensions = computed(() => resolveNimbusDimensions(toValue(options.size)));
  const dimensions = ref<NimbusDimensions>(targetDimensions.value);
  const cachedNimbus = readFloatingWindowCache();
  const isMinimize = ref(
    typeof cachedNimbus?.nimbusMinimized === 'boolean'
      ? cachedNimbus.nimbusMinimized
      : (toValue(options.isMinimize) ?? defaultMinimize),
  );
  const renderedMinimize = ref(isMinimize.value);
  const isHovering = ref(false);
  const isDragging = ref(false);
  const dragDeltaY = ref(cachedNimbus?.nimbusDragDeltaY ?? 0);

  const persistNimbus = (): void => {
    writeFloatingWindowCache({
      nimbusDragDeltaY: dragDeltaY.value,
      nimbusMinimized: isMinimize.value,
    });
  };
  const nimbusLeft = ref(0);
  const nimbusTop = ref(0);
  const dockSide = ref<NimbusDockSide>('right');
  /** 递增时通知视图重建拖拽容器，确保尺寸放大或拖拽中配置变更后的内部边界完全同步 */
  const layoutRevision = ref(0);

  let isPointerDragging = false;
  let dragStartTop: null | number = null;
  /** 手势开始时的展开态 baseTop 快照，避免拖拽期间视口/尺寸变化污染本轮偏移计算 */
  let gestureBaseTop: null | number = null;
  let suppressNextClick = false;
  let hasPendingLayout = false;
  let ignoreGestureY = false;

  const resolveLayout = (overrides?: { dragDeltaY?: number; isMinimized?: boolean; size?: number }): NimbusLayout => {
    const { width: viewportWidth, height: viewportHeight } = getViewportSize();
    return resolveNimbusLayout({
      viewportWidth,
      viewportHeight,
      size: overrides?.size ?? targetDimensions.value.container,
      position: toValue(options.position),
      isMinimized: overrides?.isMinimized ?? isMinimize.value,
      dragDeltaY: overrides?.dragDeltaY ?? dragDeltaY.value,
    });
  };

  const applyLayout = (applyOptions?: { remountIfIdle?: boolean }): void => {
    if (isPointerDragging) {
      hasPendingLayout = true;
      return;
    }

    const nextDimensions = targetDimensions.value;
    const sizeChanged = dimensions.value.container !== nextDimensions.container;
    const layout = resolveLayout({ size: nextDimensions.container });

    dimensions.value = nextDimensions;
    renderedMinimize.value = isMinimize.value;
    nimbusLeft.value = layout.left;
    nimbusTop.value = layout.top;
    dockSide.value = layout.dockSide;

    if (applyOptions?.remountIfIdle || sizeChanged) {
      layoutRevision.value += 1;
    }
  };

  const handleClick = (): void => {
    if (suppressNextClick) {
      suppressNextClick = false;
      return;
    }
    emit('click');
  };

  const handleMinimize = (): void => {
    isMinimize.value = !isMinimize.value;
    emit('minimize', isMinimize.value);
    applyLayout();
    persistNimbus();
  };

  const handleDragging = (_x: number, y: number): void => {
    if (!isPointerDragging) {
      isPointerDragging = true;
      if (dragStartTop === null) {
        dragStartTop = nimbusTop.value;
      }
      if (gestureBaseTop === null) {
        gestureBaseTop = resolveLayout({
          isMinimized: false,
          dragDeltaY: 0,
          size: dimensions.value.container,
        }).baseTop;
      }
    }

    if (dragStartTop !== null && Math.abs(y - dragStartTop) >= DRAG_CLICK_THRESHOLD) {
      isDragging.value = true;
      suppressNextClick = true;
    }

    if (ignoreGestureY) {
      return;
    }

    const baselineTop =
      gestureBaseTop ?? resolveLayout({ isMinimized: false, dragDeltaY: 0, size: dimensions.value.container }).baseTop;
    dragDeltaY.value = y - baselineTop;
    nimbusTop.value = Math.round(y);
  };

  const finishDragGesture = (finalY?: number): void => {
    const hadPendingLayout = hasPendingLayout;
    const shouldIgnoreGestureY = ignoreGestureY;
    const baselineTop = gestureBaseTop;
    const gestureSize = dimensions.value.container;

    isPointerDragging = false;
    isDragging.value = false;
    dragStartTop = null;
    gestureBaseTop = null;
    hasPendingLayout = false;
    ignoreGestureY = false;

    if (!shouldIgnoreGestureY && typeof finalY === 'number') {
      const effectiveBaseTop =
        baselineTop ?? resolveLayout({ isMinimized: false, dragDeltaY: 0, size: gestureSize }).baseTop;
      dragDeltaY.value = finalY - effectiveBaseTop;
    }

    applyLayout({ remountIfIdle: hadPendingLayout || finalY === undefined });
    persistNimbus();
  };

  const handleDragStop = (_x: number, y: number): void => {
    finishDragGesture(y);
  };

  const handleDragCancel = (): void => {
    if (!isPointerDragging) {
      return;
    }
    finishDragGesture();
  };

  const handleMouseEnter = (): void => {
    isHovering.value = true;
  };

  const handleMouseLeave = (): void => {
    isHovering.value = false;
  };

  const handleMouseDown = (): void => {
    dragStartTop = nimbusTop.value;
    gestureBaseTop = resolveLayout({
      isMinimized: false,
      dragDeltaY: 0,
      size: dimensions.value.container,
    }).baseTop;
    suppressNextClick = false;
    isDragging.value = false;
  };

  const handleMouseUp = (): void => {
    if (!isPointerDragging) {
      dragStartTop = null;
      gestureBaseTop = null;
      isDragging.value = false;
    }
  };

  const handleResize = (): void => {
    applyLayout();
  };

  watch(
    () => snapshotPosition(toValue(options.position)),
    () => {
      dragDeltaY.value = 0;
      persistNimbus();
      if (isPointerDragging) {
        ignoreGestureY = true;
      }
      applyLayout();
    },
  );

  watch(
    targetDimensions,
    () => {
      applyLayout();
    },
    { flush: 'sync' },
  );

  watch(
    () => toValue(options.isMinimize),
    value => {
      if (typeof value !== 'boolean' || value === isMinimize.value) {
        return;
      }
      isMinimize.value = value;
      persistNimbus();
      applyLayout();
    },
  );

  onMounted(() => {
    if (typeof window !== 'undefined') {
      window.addEventListener('resize', handleResize);
      window.addEventListener('touchcancel', handleDragCancel);
    }
    applyLayout();
  });

  onUnmounted(() => {
    if (typeof window !== 'undefined') {
      window.removeEventListener('resize', handleResize);
      window.removeEventListener('touchcancel', handleDragCancel);
    }
  });

  applyLayout();

  return {
    dimensions,
    dockSide,
    layoutRevision,
    nimbusLeft,
    nimbusTop,
    isMinimize,
    renderedMinimize,
    isHovering,
    isDragging,
    handleClick,
    handleDragCancel,
    handleMinimize,
    handleDragging,
    handleDragStop,
    handleMouseEnter,
    handleMouseLeave,
    handleMouseDown,
    handleMouseUp,
  };
}

function getViewportSize(): { height: number; width: number } {
  if (typeof window === 'undefined') {
    return { width: 0, height: 0 };
  }
  return { width: window.innerWidth, height: window.innerHeight };
}

function snapshotPosition(position: NimbusPosition | undefined): string {
  if (!position) {
    return '';
  }
  return `${String(position.left ?? '')}|${String(position.right ?? '')}|${String(position.top ?? '')}|${String(position.bottom ?? '')}`;
}
