/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { type ComputedRef, computed } from 'vue';

import { canOpenAgentObservation, resolveAssistantTraceId } from '@blueking/chat-helper';

import { t } from '../../lang';

import type { ChatBotProps } from '../types';
import type { IAgentModule } from '@blueking/chat-helper';
import type { ChatFeatures, IToolBtn, MessageToolsConfig } from '@blueking/chat-x';

export interface MessageToolsState {
  effectiveMessageTools: ComputedRef<IToolBtn[] | undefined>;
  effectiveUpdateTools: ComputedRef<MessageToolsConfig | undefined>;
}

// 观测入口由当前消息组统一生成，不能通过宿主配置重复插入或绕过显隐条件。
const isHostTool = (tool: IToolBtn): boolean =>
  tool.id !== 'more' && tool.id !== 'copyRequestId' && tool.id !== 'agentObservation';

function buildObservabilityMoreTool(canObserve: boolean): IToolBtn {
  const copy = t('复制请求ID');
  const menuItems: IToolBtn[] = [{ id: 'copyRequestId', name: copy, description: copy }];
  if (canObserve) {
    const observe = t('Agent观测');
    menuItems.push({ id: 'agentObservation', name: observe, description: observe });
  }
  const more = t('更多');
  return { id: 'more', name: more, description: more, menuItems };
}

export function useMessageTools(
  props: Pick<ChatBotProps, 'messageTools' | 'updateTools'>,
  features: ComputedRef<ChatFeatures>,
  agent: ComputedRef<IAgentModule | undefined>,
): MessageToolsState {
  const effectiveMessageTools = computed(() => props.messageTools?.filter(isHostTool));
  const effectiveUpdateTools = computed<MessageToolsConfig | undefined>(() => {
    const config = props.updateTools;
    if (!features.value.messageObservability) return config;

    // 配置变化时才重建菜单；每个消息组只判断本组是否有可用的请求 ID。
    const more = buildObservabilityMoreTool(canOpenAgentObservation(agent.value?.observability?.value));
    return messages => {
      const tools = typeof config === 'function' ? config(messages) : config;
      const base = tools?.filter(isHostTool) ?? [];
      return resolveAssistantTraceId(messages) ? [...base, more] : base;
    };
  });

  return { effectiveMessageTools, effectiveUpdateTools };
}
