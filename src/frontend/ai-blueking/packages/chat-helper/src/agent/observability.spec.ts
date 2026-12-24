/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { describe, expect, it } from 'vitest';

import {
  CLOSED_AGENT_OBSERVABILITY,
  buildObservabilityTraceUrl,
  canOpenAgentObservation,
  transferAgentObservabilityApi,
} from './observability';

const VALID_TEMPLATE =
  'https://bkmonitor.example.com/?space_uid=bksaas__demo#/trace/home?app_name=bkapp_demo_prod&search_type=accurate&sceneMode=trace&trace_id={trace_id}';

describe('buildObservabilityTraceUrl', () => {
  it('only replaces {trace_id} and keeps space_uid / app_name literals', () => {
    const url = buildObservabilityTraceUrl(VALID_TEMPLATE, 'abc-123');
    expect(url).toBe(
      'https://bkmonitor.example.com/?space_uid=bksaas__demo#/trace/home?app_name=bkapp_demo_prod&search_type=accurate&sceneMode=trace&trace_id=abc-123',
    );
  });

  it('encodes special characters in trace_id', () => {
    const url = buildObservabilityTraceUrl(VALID_TEMPLATE, 'a b/c');
    expect(url).toContain('trace_id=a%20b%2Fc');
    expect(url).toContain('space_uid=bksaas__demo');
  });

  it('rejects javascript: templates, missing placeholder, and empty ids', () => {
    expect(buildObservabilityTraceUrl('javascript:alert(1)', 'abc')).toBe('');
    expect(buildObservabilityTraceUrl('https://bkmonitor.example.com/trace', 'abc')).toBe('');
    expect(buildObservabilityTraceUrl(VALID_TEMPLATE, '  ')).toBe('');
  });
});

describe('canOpenAgentObservation', () => {
  it('requires enabled and a valid http(s) template containing {trace_id}', () => {
    expect(canOpenAgentObservation(undefined)).toBe(false);
    expect(canOpenAgentObservation(CLOSED_AGENT_OBSERVABILITY)).toBe(false);
    expect(
      canOpenAgentObservation({
        ...CLOSED_AGENT_OBSERVABILITY,
        enabled: true,
        traceUrlTemplate: VALID_TEMPLATE,
      }),
    ).toBe(true);
    expect(
      canOpenAgentObservation({
        ...CLOSED_AGENT_OBSERVABILITY,
        enabled: true,
        traceUrlTemplate: 'ftp://example.com/{trace_id}',
      }),
    ).toBe(false);
  });
});

describe('transferAgentObservabilityApi', () => {
  it('keeps fields when enabled and the template is a valid http(s) url', () => {
    expect(
      transferAgentObservabilityApi({
        enabled: true,
        bkmonitor_url: 'https://bkmonitor.example.com',
        space_uid: 'bksaas__demo',
        app_name: 'bkapp_demo_prod',
        trace_url_template: VALID_TEMPLATE,
      }),
    ).toEqual({
      enabled: true,
      bkmonitorUrl: 'https://bkmonitor.example.com',
      spaceUid: 'bksaas__demo',
      appName: 'bkapp_demo_prod',
      traceUrlTemplate: VALID_TEMPLATE,
    });
  });

  it('fails closed when enabled is missing, false, or the template is invalid', () => {
    expect(transferAgentObservabilityApi(undefined)).toEqual(CLOSED_AGENT_OBSERVABILITY);
    expect(transferAgentObservabilityApi({ enabled: false, trace_url_template: VALID_TEMPLATE })).toEqual(
      CLOSED_AGENT_OBSERVABILITY,
    );
    expect(transferAgentObservabilityApi({ enabled: true, trace_url_template: 'not-a-url' })).toEqual(
      CLOSED_AGENT_OBSERVABILITY,
    );
  });
});
