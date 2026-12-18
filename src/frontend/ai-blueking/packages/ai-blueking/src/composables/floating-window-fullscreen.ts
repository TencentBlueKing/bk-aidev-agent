/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

import { nextTick } from 'vue';

import { readFloatingWindowCache, writeFloatingWindowCache } from '../utils/floating-window-cache';

const FULLSCREEN_TARGET_SELECTOR = '.ai-blueking-v2 .ai-full-screen-wrapper';
const FULLSCREEN_CHANGE_EVENTS = ['fullscreenchange', 'webkitfullscreenchange'] as const;

export interface FloatingFullscreenSync {
  /** 关闭浮窗前调用，避免卸载全屏节点把用户选过的全屏清掉 */
  markPanelClosing: () => void;
  /**
   * 打开浮窗前读取全屏标记。
   * 浏览器要求目标节点可见，因此真正的 requestFullscreen 发生在面板显示之后的下一帧。
   */
  restoreOnOpen: () => Promise<void>;
  start: () => void;
  stop: () => void;
}

export interface FloatingFullscreenSyncOptions {
  /** 全屏按钮所在的侧栏内容，收起时节点不存在 */
  expandForFullscreen: () => Promise<void>;
  getFullscreenElement?: () => Element | null;
  requestFullscreen?: (element: HTMLElement) => Promise<void>;
}

interface FullscreenCapableElement extends HTMLElement {
  webkitRequestFullscreen?: () => Promise<void>;
}

interface PrefixedFullscreenDocument extends Document {
  webkitFullscreenElement?: Element | null;
}

export function createFloatingFullscreenSync(options: FloatingFullscreenSyncOptions): FloatingFullscreenSync {
  const getFullscreenElement = options.getFullscreenElement ?? getDocumentFullscreenElement;
  const requestFullscreen = options.requestFullscreen ?? requestFloatingFullscreen;
  let listening = false;
  let ownsFullscreen = false;
  let ignoreNextExit = false;
  let restoreToken = 0;
  /** 关闭发生在 requestFullscreen 已经发出之后时，成功进入也不许改缓存。 */
  let suppressExitWrite = false;

  const onChange = (): void => {
    const current = getFullscreenElement();
    if (isFloatingFullscreenTarget(current)) {
      ownsFullscreen = true;
      if (suppressExitWrite) {
        ignoreNextExit = true;
        exitDocumentFullscreen();
        return;
      }
      ignoreNextExit = false;
      rememberFullscreen(true);
      return;
    }
    if (!ownsFullscreen || current) {
      return;
    }
    ownsFullscreen = false;
    if (ignoreNextExit) {
      ignoreNextExit = false;
      return;
    }
    rememberFullscreen(false);
  };

  const start = (): void => {
    if (listening || typeof document === 'undefined') {
      return;
    }
    listening = true;
    FULLSCREEN_CHANGE_EVENTS.forEach(eventName => {
      document.addEventListener(eventName, onChange);
    });
  };

  const cancelPendingRestore = (): void => {
    restoreToken += 1;
  };

  const markPanelClosing = (): void => {
    cancelPendingRestore();
    suppressExitWrite = true;
    if (ownsFullscreen || isFloatingFullscreenTarget(getFullscreenElement())) {
      ignoreNextExit = true;
      exitDocumentFullscreen();
    }
  };

  const restoreOnOpen = (): Promise<void> => {
    const cache = readFloatingWindowCache();
    if (cache?.fullscreen !== true) {
      return Promise.resolve();
    }
    const token = restoreToken + 1;
    restoreToken = token;
    suppressExitWrite = false;
    return options.expandForFullscreen().then(
      async () => {
        if (token !== restoreToken) {
          return;
        }
        await nextTick();
        if (token !== restoreToken) {
          return;
        }
        const target = findFloatingFullscreenTarget();
        if (!target) {
          return;
        }
        await requestFullscreen(target);
        if (token !== restoreToken) {
          suppressExitWrite = true;
          ignoreNextExit = true;
          ownsFullscreen = true;
          exitDocumentFullscreen();
        }
      },
      () => undefined,
    );
  };

  const stop = (): void => {
    cancelPendingRestore();
    if (!listening || typeof document === 'undefined') {
      return;
    }
    listening = false;
    FULLSCREEN_CHANGE_EVENTS.forEach(eventName => {
      document.removeEventListener(eventName, onChange);
    });
  };

  return {
    markPanelClosing,
    restoreOnOpen,
    start,
    stop,
  };
}

export function findFloatingFullscreenTarget(root: ParentNode = document): HTMLElement | null {
  const element = root.querySelector(FULLSCREEN_TARGET_SELECTOR);
  return element instanceof HTMLElement ? element : null;
}

export function getDocumentFullscreenElement(): Element | null {
  if (typeof document === 'undefined') {
    return null;
  }
  const prefixed = document as PrefixedFullscreenDocument;
  return document.fullscreenElement ?? prefixed.webkitFullscreenElement ?? null;
}

export function isFloatingFullscreenTarget(element: Element | null): boolean {
  if (!element) {
    return false;
  }
  return element.classList.contains('ai-full-screen-wrapper') && element.closest('.ai-blueking-v2') !== null;
}

function exitDocumentFullscreen(): void {
  if (typeof document === 'undefined' || typeof document.exitFullscreen !== 'function') {
    return;
  }
  void document.exitFullscreen().then(
    () => undefined,
    () => undefined,
  );
}

export function requestFloatingFullscreen(element: HTMLElement): Promise<void> {
  const target = element as FullscreenCapableElement;
  const request =
    typeof target.requestFullscreen === 'function'
      ? target.requestFullscreen.bind(target)
      : typeof target.webkitRequestFullscreen === 'function'
        ? target.webkitRequestFullscreen.bind(target)
        : null;
  if (!request) {
    return Promise.resolve();
  }
  return request().then(
    () => undefined,
    () => undefined,
  );
}

function rememberFullscreen(fullscreen: boolean): void {
  writeFloatingWindowCache({ fullscreen });
}
