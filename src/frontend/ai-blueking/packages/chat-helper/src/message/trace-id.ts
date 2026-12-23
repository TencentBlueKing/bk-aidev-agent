/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { MessageRole } from './type';

import type { IMessage, IMessageProperty } from './type';

/** 只依赖两种消息模型共有的字段，取当前组内最后一条带非空 trace_id 的助手消息。 */
export function resolveAssistantTraceId(
  messages: readonly { role: string; property?: Pick<IMessageProperty, 'trace_id'> }[],
): string {
  for (let index = messages.length - 1; index >= 0; index--) {
    const item = messages[index];
    if (item.role !== MessageRole.Assistant) continue;
    const id = typeof item.property?.trace_id === 'string' ? item.property.trace_id.trim() : '';
    if (id) return id;
  }
  return '';
}

/**
 * 从列表尾部向前，给本轮尚未带时间的 assistant 补 trace_id。
 * 已有非空不覆盖；遇到已有 createdAt 的历史消息即停，避免把当前 run 的 id 写到旧消息上。
 */
export function stampTraceIdIfEmpty(messages: IMessage[], traceId: string): void {
  const id = traceId.trim();
  if (!id) return;
  for (let index = messages.length - 1; index >= 0; index--) {
    const item = messages[index];
    if (item.createdAt) {
      break;
    }
    if (item.role !== MessageRole.Assistant) continue;
    item.property ??= {};
    const existing = typeof item.property.trace_id === 'string' ? item.property.trace_id.trim() : '';
    if (!existing) {
      item.property.trace_id = id;
    }
  }
}
