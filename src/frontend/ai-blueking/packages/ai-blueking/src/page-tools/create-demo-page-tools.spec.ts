/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 */

import { describe, expect, it } from 'vitest';

import {
  applyPatch,
  createDemoPageTools,
  createEmptyDemoForm,
} from '../../playground/page-tools/create-demo-page-tools';

describe('playground demo page tools', () => {
  it('rejects unknown keys and enforces length', () => {
    const state = createEmptyDemoForm();
    expect(applyPatch(state, { extra: 'x' } as never).error).toMatch(/unknown keys/);
    expect(applyPatch(state, { name: 'x'.repeat(33) }).error).toMatch(/最多/);
    expect(applyPatch(state, {}).error).toMatch(/at least one/);
    expect(applyPatch(state, { name: '值班助手', welcome: '今天需要什么帮助？' }).next).toMatchObject({
      name: '值班助手',
      welcome: '今天需要什么帮助？',
      submitted: false,
    });
  });

  it('reads allowed fields only and patches after execute', async () => {
    let state = createEmptyDemoForm();
    const tools = createDemoPageTools(
      () => state,
      next => {
        state = next;
      },
      () => undefined,
    );
    const open = tools.find(item => item.name === 'page_open_menu');
    const patch = tools.find(item => item.name === 'page_patch_form');
    const read = tools.find(item => item.name === 'page_read_form');
    const ctx = { origin: '', path: '/' };
    await open?.execute({ menu: 'advanced' }, ctx);
    expect(state.menu).toBe('advanced');
    const deniedUnknown = await read?.execute({ fields: ['not_a_field'] }, ctx);
    expect(deniedUnknown?.ok).toBe(false);
    const patched = await patch?.execute({ name: '值班助手', welcome: '今天需要什么帮助？' }, ctx);
    expect(patched?.ok).toBe(true);
    expect(state.submitted).toBe(false);
    const got = await read?.execute({ fields: ['name', 'welcome'] }, ctx);
    expect(got?.data).toEqual({ name: '值班助手', welcome: '今天需要什么帮助？' });
  });
});
