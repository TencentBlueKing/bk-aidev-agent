/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue';

import {
  readFloatingWindowCache,
  resolveFloatingWindowGeometry,
  writeFloatingWindowCache,
} from '../utils/floating-window-cache';

import type { FloatingWindowGeometry, FloatingWindowGeometryLimits } from '../utils/floating-window-cache';
import type { PositionAndSize, SidePanelGeometryHooks, UseDraggableOptions, UseDraggableReturn } from './types';

/** 小于该像素的位移视为点击抖动，而非用户主动挪窗 */
const USER_MOVE_EPSILON = 3;

/**
 * 可拖拽容器的逻辑 Hook
 *
 * 封装了容器的拖拽、缩放、位置管理等逻辑
 * 可独立使用，也可与 DraggableContainer 组件配合使用
 *
 * @param options 配置选项
 * @param callbacks 回调函数
 */
export function useDraggable(
  options: UseDraggableOptions = {},
  callbacks?: {
    onDragging?: (position: PositionAndSize) => void;
    onDragStop?: (position: PositionAndSize) => void;
    onResizeStop?: (position: PositionAndSize) => void;
    onResizing?: (position: PositionAndSize) => void;
  },
): UseDraggableReturn {
  // 初始化参数
  const initWidth = options.initWidth || 400;
  /** 收起侧栏时的窗口下限，同时作为侧栏打开后主聊天区的最小宽度 */
  const baseMinWidth = options.minWidth || 400;
  const minHeight = options.minHeight || 400;
  const maxWidthPercent = options.maxWidthPercent || 40;
  const compressedHeight = options.compressedHeight || 800;
  const compressedPadding = options.compressedPadding !== undefined ? options.compressedPadding : 0;

  const geometryLimits = (): FloatingWindowGeometryLimits => ({
    minWidth: Math.min(baseMinWidth, window.innerWidth),
    minHeight: Math.min(minHeight, window.innerHeight),
    maxWidth: Math.min(window.innerWidth, Math.max(window.innerWidth * (maxWidthPercent / 100), baseMinWidth, initWidth)),
    maxHeight: window.innerHeight,
  });

  /** 先限制尺寸，再按剩余空间限制坐标；视口比最小尺寸还小时以视口为准。 */
  const clampToViewport = (target: PositionAndSize): PositionAndSize => {
    const limits = geometryLimits();
    const w = Math.max(limits.minWidth, Math.min(target.width, limits.maxWidth));
    const h = Math.max(limits.minHeight, Math.min(target.height, limits.maxHeight));
    return {
      x: Math.max(0, Math.min(target.x, window.innerWidth - w)),
      y: Math.max(0, Math.min(target.y, window.innerHeight - h)),
      width: w,
      height: h,
    };
  };

  /** 压缩开关回到当前视口下的配置默认值，不复用挂载时的坐标。 */
  const currentDefaultFrame = (): PositionAndSize => {
    const y = options.defaultTop ?? 0;
    return clampToViewport({
      x: options.defaultLeft ?? window.innerWidth - initWidth,
      y,
      width: initWidth,
      height: options.defaultHeight ?? window.innerHeight - y,
    });
  };

  const readRestorableFrame = (): FloatingWindowGeometry | null =>
    resolveFloatingWindowGeometry(
      readFloatingWindowCache(),
      { width: window.innerWidth, height: window.innerHeight },
      geometryLimits(),
    );

  const restoredFrame = readRestorableFrame();
  const startFrame = restoredFrame ?? currentDefaultFrame();

  // 状态管理。刷新后先用上次落在屏幕内的位置，避免先闪到默认位置
  const top = ref(startFrame.y);
  const left = ref(startFrame.x);
  const width = ref(startFrame.width);
  const height = ref(startFrame.height);
  const maxWidth = ref(geometryLimits().maxWidth);
  const isCompressed = ref(restoredFrame?.compressed ?? false);
  const leftDiff = ref(startFrame.x - (window.innerWidth - startFrame.width));

  // 侧面板展开状态：记忆收起/展开两种布局
  let collapsedPosition: null | Pick<PositionAndSize, 'width' | 'x'> = null;
  let expandedPosition: null | PositionAndSize = null;
  let lastExtraWidth = 0;
  let sequenceId = 0;
  /** 本次展开是否因右侧空间不足而挪动了窗口 */
  let shiftedForSidePanel = false;
  /** 最近一次编程式布局的落点，用于识别「用户真的挪了窗」 */
  let committedLayout: null | PositionAndSize = null;
  const isSidePanelExpanded = ref(false);
  /** 当前侧栏宽度。只在展开时计入窗口下限，收起后主栏回到 baseMinWidth */
  const sidePanelWidth = ref(0);
  const reserveSidePanel = (asideWidth: number): void => {
    sidePanelWidth.value = Math.max(0, asideWidth);
    isSidePanelExpanded.value = true;
  };
  /** 必须先于 updateSize 调用，否则缩宽会被侧栏打开时的下限卡住 */
  const releaseSidePanel = (): void => {
    isSidePanelExpanded.value = false;
    sidePanelWidth.value = 0;
  };
  /**
   * 传给拖拽层的最小宽度。
   * 侧栏打开时是「主栏下限 + 侧栏宽度」，避免整窗被拉到只剩侧栏、主聊天区被挤没。
   * 视口或 maxWidth 放不下时停在上限，不再把 min 抬到比窗口还大。
   */
  const minWidth = computed(() => {
    const reserved = isSidePanelExpanded.value ? sidePanelWidth.value : 0;
    const floor = baseMinWidth + reserved;
    return Math.min(floor, maxWidth.value);
  });

  const clampWidth = (w: number): number => Math.max(minWidth.value, Math.min(w, maxWidth.value));

  /**
   * 获取当前位置和大小
   */
  const getPositionAndSize = (): PositionAndSize => ({
    x: left.value,
    y: top.value,
    width: width.value,
    height: height.value,
  });

  /** 收起、关闭和缓存都只回滚侧栏的横向占位，保留最新的高度和纵坐标。 */
  const getUserFrame = (): PositionAndSize => {
    const frame = getPositionAndSize();
    if (collapsedPosition) {
      frame.width = collapsedPosition.width;
      if (shiftedForSidePanel) frame.x = collapsedPosition.x;
    } else if (isSidePanelExpanded.value && lastExtraWidth > 0) {
      frame.width -= sidePanelWidth.value;
    }
    return clampToViewport(frame);
  };

  const persistUserFrame = (): void => {
    writeFloatingWindowCache({ ...getUserFrame(), compressed: isCompressed.value });
  };

  /** 应用可见矩形并同步右侧偏移，不直接写缓存。 */
  const applyFrame = (frame: PositionAndSize, compressed: boolean): void => {
    maxWidth.value = geometryLimits().maxWidth;
    const visible = clampToViewport({ ...frame, width: clampWidth(frame.width) });
    left.value = visible.x;
    top.value = visible.y;
    width.value = visible.width;
    height.value = visible.height;
    isCompressed.value = compressed;
    syncLeftDiff();
  };

  /**
   * 再次读取缓存。点击悬浮球打开浮窗前调用，换过屏幕后越界的值会回到当前默认位置。
   */
  const applyPersistedLayout = (): void => {
    const restored = readRestorableFrame();
    if (restored) {
      applyFrame(restored, restored.compressed);
      return;
    }
    applyFrame(currentDefaultFrame(), false);
  };

  /**
   * 用户真的挪窗才让展开前快照失效。
   *
   * 侧栏开关画在 Header 上，而 Header 就是拖拽手柄：点开关时鼠标抖动几像素，
   * vue-draggable-resizable 也会发出真实的 dragging / dragStop。用与上次编程式落点的
   * 偏移量区分「抖动」和「真的挪窗」，否则收起时会误判成用户已选好位置而不再归位。
   */
  const noteUserAdjustment = (x: number, w: number): void => {
    if (!isSidePanelExpanded.value) return;
    const isJitter =
      committedLayout !== null &&
      Math.abs(x - committedLayout.x) <= USER_MOVE_EPSILON &&
      Math.abs(w - committedLayout.width) <= USER_MOVE_EPSILON;
    if (isJitter) return;
    collapsedPosition = null;
    shiftedForSidePanel = false;
  };

  /**
   * 处理拖拽中
   */
  const handleDragging = (x: number, y: number): void => {
    left.value = x;
    top.value = y;
    leftDiff.value = x - (window.innerWidth - width.value);
    noteUserAdjustment(x, width.value);

    callbacks?.onDragging?.(getPositionAndSize());
  };

  /**
   * 处理调整大小中
   */
  const handleResizing = (x: number, y: number, w: number, h: number): void => {
    left.value = x;
    top.value = y;
    width.value = clampWidth(w);
    height.value = h;
    noteUserAdjustment(x, width.value);

    callbacks?.onResizing?.(getPositionAndSize());
  };

  /**
   * 处理拖拽停止
   */
  const handleDragStop = (x: number, y: number): void => {
    applyFrame({ x, y, width: width.value, height: height.value }, isCompressed.value);
    noteUserAdjustment(left.value, width.value);
    if (isSidePanelExpanded.value) {
      expandedPosition = getPositionAndSize();
    } else {
      expandedPosition = null;
    }
    persistUserFrame();
    callbacks?.onDragStop?.(getPositionAndSize());
  };

  /**
   * 处理调整大小停止
   */
  const handleResizeStop = (x: number, y: number, w: number, h: number): void => {
    applyFrame({ x, y, width: w, height: h }, isCompressed.value);
    noteUserAdjustment(left.value, width.value);
    if (isSidePanelExpanded.value) {
      expandedPosition = getPositionAndSize();
    } else {
      expandedPosition = null;
    }
    persistUserFrame();
    callbacks?.onResizeStop?.(getPositionAndSize());
  };

  /**
   * 窗口大小变化处理器
   */
  const handleWindowResize = (): void => {
    const frame = clampToViewport(getPositionAndSize());
    // leftDiff 是相对右贴边的偏移。缩小态则保持右下角留白。
    frame.x = window.innerWidth - frame.width + (isCompressed.value ? -compressedPadding : leftDiff.value);
    if (isCompressed.value) {
      frame.y = window.innerHeight - frame.height - compressedPadding;
    }
    applyFrame(frame, isCompressed.value);
    if (isSidePanelExpanded.value) committedLayout = getPositionAndSize();
    persistUserFrame();
  };

  const applyCompression = (compressed: boolean): void => {
    const frame = currentDefaultFrame();
    if (compressed) {
      frame.x -= compressedPadding;
      frame.y = window.innerHeight - compressedHeight - compressedPadding;
      frame.height = compressedHeight;
    }
    if (isSidePanelExpanded.value) {
      frame.x = left.value;
      frame.width = width.value;
    }
    applyFrame(frame, compressed);
    persistUserFrame();
  };

  const toggleCompression = (): void => {
    if (!isCompressed.value) {
      applyCompression(true);
      return;
    }
    // 拖拽组件按当前 top 计算可用高度，恢复时先上移，再增高。
    top.value = currentDefaultFrame().y;
    isCompressed.value = false;
    nextTick(() => {
      if (!isCompressed.value) applyCompression(false);
    });
  };

  /**
   * 编程式更新位置
   */
  const updatePosition = (x: number, y: number, persist = true): void => {
    left.value = x;
    top.value = y;
    leftDiff.value = x - (window.innerWidth - width.value);
    if (persist) {
      persistUserFrame();
    }
  };

  /**
   * 编程式更新大小
   */
  const updateSize = (w: number, h: number, persist = true): void => {
    // 确保宽度不超过最大值和最小值
    width.value = clampWidth(w);
    height.value = Math.min(window.innerHeight, Math.max(minHeight, h));
    syncLeftDiff();
    if (persist) {
      persistUserFrame();
    }
  };

  /**
   * 同时更新位置和大小
   */
  const updatePositionAndSize = (x: number, y: number, w: number, h: number): void => {
    updatePosition(x, y);
    updateSize(w, h);
  };

  const syncLeftDiff = (): void => {
    leftDiff.value = left.value - (window.innerWidth - width.value);
  };

  /**
   * vue-draggable-resizable 的 changeWidth 用当前 left 计算宽度。
   * 同帧改 x+w 时宽度会被钳在贴边旧位置上（窗口加不宽，侧栏叠在主栏上）。
   * 展开必须先 x 后 width；收起必须先 width 后 x。CSS 同时过渡 transform/width 做成推开。
   */
  const commitLayout = async (
    current: PositionAndSize,
    target: PositionAndSize,
    id: number,
    hooks?: SidePanelGeometryHooks,
    order: 'collapse' | 'expand' = 'expand',
  ): Promise<void> => {
    const xChanged = target.x !== current.x;
    const sizeChanged = target.width !== current.width;

    const applyX = async (): Promise<void> => {
      if (!xChanged) return;
      updatePosition(target.x, top.value, false);
      await nextTick();
    };
    const applyWidth = async (): Promise<void> => {
      hooks?.onBeforeSizeChange?.();
      if (id !== sequenceId || !sizeChanged) return;
      updateSize(target.width, height.value, false);
      await nextTick();
    };

    try {
      if (order === 'expand') {
        await applyX();
        if (id !== sequenceId) return;
        await applyWidth();
        return;
      }

      await applyWidth();
      if (id !== sequenceId) return;
      await applyX();
    } finally {
      if (id === sequenceId) {
        syncLeftDiff();
        committedLayout = getPositionAndSize();
      }
    }
  };

  /**
   * 为侧面板展开扩展容器宽度。
   * 已能放下主栏+侧栏时不改几何；贴边则先写入 x，再与侧栏同帧加宽。
   */
  const expandForSidePanel = async (extraWidth: number, hooks?: SidePanelGeometryHooks): Promise<void> => {
    if (isSidePanelExpanded.value) return;
    const current = getPositionAndSize();
    collapsedPosition = { x: current.x, width: current.width };
    reserveSidePanel(extraWidth);
    const id = ++sequenceId;

    const viewportWidth = window.innerWidth;
    const minExpandedWidth = baseMinWidth + extraWidth;

    if (current.width >= minExpandedWidth) {
      lastExtraWidth = 0;
      shiftedForSidePanel = false;
      expandedPosition = { ...current };
      committedLayout = { ...current };
      hooks?.onBeforeSizeChange?.();
      return;
    }

    let targetWidth = expandedPosition?.width ?? current.width + extraWidth;
    targetWidth = Math.min(targetWidth, maxWidth.value, viewportWidth);
    targetWidth = Math.max(targetWidth, minExpandedWidth, baseMinWidth);

    const needed = Math.max(0, targetWidth - current.width);
    const rightSpace = viewportWidth - (current.x + current.width);
    const shift = Math.max(0, needed - rightSpace);
    const nextX = Math.max(0, current.x - shift);
    targetWidth = Math.min(targetWidth, viewportWidth - nextX);
    const target = clampToViewport({
      x: nextX,
      y: current.y,
      width: targetWidth,
      height: current.height,
    });
    lastExtraWidth = Math.max(0, target.width - current.width);
    shiftedForSidePanel = target.x !== current.x;

    await commitLayout(current, target, id, hooks, 'expand');
    if (id !== sequenceId) return;
    expandedPosition = getPositionAndSize();
  };

  /**
   * 折叠侧面板：先从右侧缩宽；若展开时因右侧空间不足挪过窗，再移回挪窗前的位置。
   * 展开态被用户拖动/缩放过（快照已失效）时保持左边缘不动，只缩宽。
   */
  const collapseSidePanel = async (hooks?: SidePanelGeometryHooks): Promise<void> => {
    if (!isSidePanelExpanded.value) return;
    const current = getPositionAndSize();
    expandedPosition = { ...current };
    const target = getUserFrame();
    releaseSidePanel();
    const id = ++sequenceId;

    await commitLayout(current, target, id, hooks, 'collapse');
    if (id !== sequenceId) return;
    shiftedForSidePanel = false;
    collapsedPosition = null;
    persistUserFrame();
  };

  /**
   * 侧栏宽度变化时更新窗口下限，使主栏始终不少于 baseMinWidth。
   * 收起过程中的 0 不写入，避免把下限提前打掉。
   */
  const setSidePanelWidth = (asideWidth: number): void => {
    if (!Number.isFinite(asideWidth) || asideWidth <= 0) return;
    sidePanelWidth.value = asideWidth;
  };

  /**
   * 中止进行中的展开/收起，移除侧栏的临时宽度和位移。
   */
  const abortSidePanelSequence = (): void => {
    sequenceId += 1;
    const frame = isSidePanelExpanded.value || collapsedPosition ? getUserFrame() : null;
    releaseSidePanel();
    shiftedForSidePanel = false;
    collapsedPosition = null;
    if (frame) {
      applyFrame(frame, isCompressed.value);
      persistUserFrame();
    }
    committedLayout = getPositionAndSize();
  };

  // 生命周期
  onMounted(() => {
    window.addEventListener('resize', handleWindowResize);
  });

  onBeforeUnmount(() => {
    window.removeEventListener('resize', handleWindowResize);
  });

  return {
    // 基本属性
    minWidth,
    minHeight,
    maxWidth,
    top,
    left,
    width,
    height,
    isCompressed,
    isSidePanelExpanded,

    // 事件处理方法
    handleDragging,
    handleResizing,
    handleDragStop,
    handleResizeStop,
    toggleCompression,
    applyPersistedLayout,

    // 编程式控制方法
    updatePosition,
    updateSize,
    updatePositionAndSize,
    expandForSidePanel,
    collapseSidePanel,
    setSidePanelWidth,
    abortSidePanelSequence,
  };
}
