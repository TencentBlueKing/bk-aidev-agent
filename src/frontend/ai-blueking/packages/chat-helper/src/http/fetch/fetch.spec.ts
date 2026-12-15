/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';

import { FetchClient } from './fetch';

describe('FetchClient.prepareRequest FormData', () => {
  it('removes Content-Type so the runtime can set multipart boundary', () => {
    const client = new FetchClient();
    const formData = new FormData();
    formData.append('files', new File(['x'], 'a.txt', { type: 'text/plain' }));

    const { fetchConfig } = client.prepareRequest({
      url: 'session/s1/pv_files/upload/',
      method: 'POST',
      data: formData,
    });

    expect(fetchConfig.body).toBe(formData);
    expect((fetchConfig.headers as Headers).has('Content-Type')).toBe(false);
  });

  it('keeps application/json for plain object bodies', () => {
    const client = new FetchClient();
    const { fetchConfig } = client.prepareRequest({
      url: 'session/',
      method: 'POST',
      data: { name: 'chat' },
    });

    expect((fetchConfig.headers as Headers).get('Content-Type')).toBe('application/json');
  });
});

describe('FetchClient.prepareRequest DELETE query', () => {
  it('puts path on query via URLSearchParams without a body', () => {
    const client = new FetchClient({ baseURL: 'https://example.com/' });
    const { url, fetchConfig } = client.prepareRequest({
      url: 'session/s-abc/pv_files/',
      method: 'DELETE',
      params: { path: 'files/report.pdf' },
    });

    expect(url).toBe('https://example.com/session/s-abc/pv_files/?path=files%2Freport.pdf');
    expect(fetchConfig.body).toBeUndefined();
    expect(fetchConfig.method).toBe('DELETE');
  });
});

describe('FetchClient skipGlobalErrorHandler', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('skipGlobalErrorHandler 返回 true 时跳过全局错误处理器，但仍正常 reject', async () => {
    const client = new FetchClient();
    const globalErrorHandler = vi.fn();
    client.onError(globalErrorHandler);

    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            result: false,
            data: null,
            code: '409',
            message: { code: 'STEER_RUN_ENDED', message: '当前运行已结束' },
          }),
          { status: 409, headers: { 'Content-Type': 'application/json' } },
        ),
      ),
    );

    await expect(
      client.post(
        'chat_steer/',
        { session_code: 's1' },
        {
          skipGlobalErrorHandler: err =>
            (err.response?.data as { message?: { code?: string } } | undefined)?.message?.code === 'STEER_RUN_ENDED',
        },
      ),
    ).rejects.toThrow();

    expect(globalErrorHandler).not.toHaveBeenCalled();
  });

  it('skipGlobalErrorHandler 返回 false 时仍触发全局错误处理器', async () => {
    const client = new FetchClient();
    const globalErrorHandler = vi.fn();
    client.onError(globalErrorHandler);

    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            result: false,
            data: null,
            code: '409',
            message: { code: 'NO_ACTIVE_RUN', message: '当前运行无法接收引导消息' },
          }),
          { status: 409, headers: { 'Content-Type': 'application/json' } },
        ),
      ),
    );

    await expect(
      client.post(
        'chat_steer/',
        { session_code: 's1' },
        {
          skipGlobalErrorHandler: err =>
            (err.response?.data as { message?: { code?: string } } | undefined)?.message?.code === 'STEER_RUN_ENDED',
        },
      ),
    ).rejects.toThrow();

    expect(globalErrorHandler).toHaveBeenCalledTimes(1);
  });
});
