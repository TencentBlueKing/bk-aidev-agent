/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import type { IAgentObservability, IAgentObservabilityApi } from './type';

export const CLOSED_AGENT_OBSERVABILITY: IAgentObservability = {
  enabled: false,
  bkmonitorUrl: '',
  spaceUid: '',
  appName: '',
  traceUrlTemplate: '',
};

export function isValidTraceUrlTemplate(template: string): boolean {
  const raw = template.trim();
  return /^https?:\/\//.test(raw) && raw.includes('{trace_id}');
}

export function canOpenAgentObservation(observability?: IAgentObservability | null): boolean {
  return Boolean(observability?.enabled && isValidTraceUrlTemplate(observability.traceUrlTemplate));
}

/** 只替换 `{trace_id}`；模板里的 space_uid / app_name 字面量保持不变。 */
export function buildObservabilityTraceUrl(template: string, traceId: string): string {
  const id = traceId.trim();
  const raw = template.trim();
  if (!id || !isValidTraceUrlTemplate(raw)) return '';
  const url = raw.replace(/\{trace_id\}/g, encodeURIComponent(id));
  if (!/^https?:\/\//.test(url) || url.includes('{trace_id}')) return '';
  return url;
}

export function transferAgentObservabilityApi(
  data: IAgentObservabilityApi | null | undefined,
): IAgentObservability {
  const template = typeof data?.trace_url_template === 'string' ? data.trace_url_template : '';
  if (data?.enabled !== true || !isValidTraceUrlTemplate(template)) {
    return { ...CLOSED_AGENT_OBSERVABILITY };
  }
  return {
    enabled: true,
    bkmonitorUrl: typeof data.bkmonitor_url === 'string' ? data.bkmonitor_url : '',
    spaceUid: typeof data.space_uid === 'string' ? data.space_uid : '',
    appName: typeof data.app_name === 'string' ? data.app_name : '',
    traceUrlTemplate: template,
  };
}
