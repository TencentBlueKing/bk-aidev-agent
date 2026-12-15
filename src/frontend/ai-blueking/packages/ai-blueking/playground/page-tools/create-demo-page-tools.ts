/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 */

import type { PageTool } from '@blueking/chat-helper';

export type DemoMenu = 'advanced' | 'basic';

export interface DemoFormState {
  menu: DemoMenu;
  name: string;
  submitted: boolean;
  welcome: string;
}

export interface DemoActionLog {
  at: string;
  source: 'agent' | 'human';
  text: string;
}

export const NAME_MAX = 32;
export const WELCOME_MAX = 200;
export const ALLOWED_MENUS: DemoMenu[] = ['basic', 'advanced'];
export const ALLOWED_FIELDS = ['name', 'welcome', 'menu'] as const;

export type DemoField = (typeof ALLOWED_FIELDS)[number];

export function createEmptyDemoForm(): DemoFormState {
  return {
    menu: 'basic',
    name: '',
    welcome: '',
    submitted: false,
  };
}

export function validateName(value: string): string | undefined {
  if (value.length > NAME_MAX) {
    return `名称最多 ${NAME_MAX} 个字符`;
  }
  return undefined;
}

export function validateWelcome(value: string): string | undefined {
  if (value.length > WELCOME_MAX) {
    return `欢迎语最多 ${WELCOME_MAX} 个字符`;
  }
  return undefined;
}

export function applyPatch(
  state: DemoFormState,
  args: { name?: unknown; welcome?: unknown },
): { error?: string; next?: DemoFormState } {
  const keys = Object.keys(args);
  const allowed = new Set(['name', 'welcome']);
  const unknown = keys.filter(key => !allowed.has(key));
  if (unknown.length) {
    return { error: `unknown keys: ${unknown.join(',')}` };
  }
  if (!('name' in args) && !('welcome' in args)) {
    return { error: 'at least one of name, welcome is required' };
  }
  const next = { ...state };
  if ('name' in args) {
    if (typeof args.name !== 'string') {
      return { error: 'name must be a string' };
    }
    const invalid = validateName(args.name);
    if (invalid) {
      return { error: invalid };
    }
    next.name = args.name;
  }
  if ('welcome' in args) {
    if (typeof args.welcome !== 'string') {
      return { error: 'welcome must be a string' };
    }
    const invalid = validateWelcome(args.welcome);
    if (invalid) {
      return { error: invalid };
    }
    next.welcome = args.welcome;
  }
  return { next };
}

export function createDemoPageTools(
  getState: () => DemoFormState,
  setState: (next: DemoFormState) => void,
  log: (entry: Omit<DemoActionLog, 'at'>) => void,
): PageTool[] {
  const samePage = () => true;

  const openMenu: PageTool<{ menu?: unknown }> = {
    name: 'page_open_menu',
    description: '打开页面菜单，仅支持 basic 或 advanced',
    parameters: {
      type: 'object',
      properties: {
        menu: { type: 'string', enum: ALLOWED_MENUS, description: '要打开的菜单' },
      },
      required: ['menu'],
      additionalProperties: false,
    },
    effect: 'ui',
    canRun: samePage,
    execute: async args => {
      const menu = args.menu;
      if (menu !== 'basic' && menu !== 'advanced') {
        return { ok: false, error: 'menu must be basic or advanced', hint: '请核对页面' };
      }
      const current = getState();
      setState({ ...current, menu });
      log({ source: 'agent', text: `打开菜单 ${menu}` });
      return { ok: true, data: { menu } };
    },
  };

  const patchForm: PageTool<{ name?: unknown; welcome?: unknown }> = {
    name: 'page_patch_form',
    description: '在确认后写入助手名称和欢迎语，不会提交表单',
    parameters: {
      type: 'object',
      properties: {
        name: { type: 'string', maxLength: NAME_MAX, description: '助手名称' },
        welcome: { type: 'string', maxLength: WELCOME_MAX, description: '欢迎语' },
      },
      additionalProperties: false,
    },
    effect: 'write',
    canRun: samePage,
    preview: (args, _ctx) => {
      const current = getState();
      const diffs = [];
      if (typeof args.name === 'string') {
        diffs.push({ field: 'name', from: current.name, to: args.name });
      }
      if (typeof args.welcome === 'string') {
        diffs.push({ field: 'welcome', from: current.welcome, to: args.welcome });
      }
      return diffs;
    },
    execute: async args => {
      const result = applyPatch(getState(), args);
      if (result.error || !result.next) {
        return { ok: false, error: result.error, hint: '请核对页面' };
      }
      setState(result.next);
      log({ source: 'agent', text: '已写入表单（未提交）' });
      return { ok: true, data: { name: result.next.name, welcome: result.next.welcome, submitted: false } };
    },
  };

  const readForm: PageTool<{ fields?: unknown }> = {
    name: 'page_read_form',
    description: '读取当前表单字段，仅允许 name、welcome、menu',
    parameters: {
      type: 'object',
      properties: {
        fields: {
          type: 'array',
          items: { type: 'string', enum: [...ALLOWED_FIELDS] },
          description: '要读取的字段',
        },
      },
      required: ['fields'],
      additionalProperties: false,
    },
    effect: 'read',
    canRun: samePage,
    execute: async args => {
      const fields = args.fields;
      if (!Array.isArray(fields) || !fields.length) {
        return { ok: false, error: 'fields required', hint: '请核对页面' };
      }
      const unknown = fields.filter(field => !ALLOWED_FIELDS.includes(field as DemoField));
      if (unknown.length) {
        return { ok: false, error: `unknown fields: ${unknown.join(',')}`, hint: '请核对页面' };
      }
      const current = getState();
      const data: Record<string, unknown> = {};
      for (const field of fields) {
        if (field === 'name' || field === 'welcome' || field === 'menu') {
          data[field] = current[field];
        }
      }
      log({ source: 'agent', text: `读取字段 ${fields.join(',')}` });
      return { ok: true, data };
    },
  };

  return [openMenu, patchForm, readForm];
}
