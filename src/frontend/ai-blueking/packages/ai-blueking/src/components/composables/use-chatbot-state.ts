/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */

import { computed } from 'vue';
import type { ComputedRef, Ref } from 'vue';

import { isAgentCapabilityEnabled, isSessionSteerEnabled } from '@blueking/chat-helper';
import { MessageStatus, MessageToolsStatus } from '@blueking/chat-x';

import type { ChatBusinessManager } from '../../manager/business/chat-business-manager';
import type { SessionBusinessManager } from '../../manager/business/session-business-manager';
import type { ShortcutManager } from '../../manager/business/shortcut-manager';
import { buildMenuSources } from '../../utils';
import type { IChatHelper, IHostResourceItem, IHostSkillItem } from '../../types';
import type { ChatBotProps } from '../types';
import type { ChatFeatures, IInputMenuItem, IToolBtn, Message, Shortcut, SteerPendingItem } from '@blueking/chat-x';

export interface UseChatbotStateParams {
  chatBusinessManager: Ref<ChatBusinessManager | null>;
  chatHelper: Ref<IChatHelper | null>;
  isInitialized: Ref<boolean>;
  isStandaloneMode: Ref<boolean>;
  props: ChatBotProps;
  sessionBusinessManager: Ref<null | SessionBusinessManager>;
  shortcutManager: Ref<null | ShortcutManager>;
}

export interface UseChatbotStateReturn {
  chatbotStyle: ComputedRef<Record<string, string | undefined>>;
  chatFeatures: ComputedRef<ChatFeatures>;
  currentSession: ComputedRef<any>;
  effectiveMenuSources: ComputedRef<IInputMenuItem[]>;
  effectiveMessageTools: ComputedRef<IToolBtn[] | undefined>;
  effectiveSupportUpload: ComputedRef<boolean>;
  effectiveUpdateTools: ComputedRef<IToolBtn[] | undefined>;
  effectiveUserMessageTools: ComputedRef<IToolBtn[] | undefined>;
  filteredShortcuts: ComputedRef<Shortcut[]>;
  isGenerating: ComputedRef<boolean>;
  isMessagesLoading: ComputedRef<boolean>;
  isWelcomeState: ComputedRef<boolean>;
  messages: ComputedRef<Message[]>;
  messageStatus: ComputedRef<MessageStatus>;
  messageToolsStatus: ComputedRef<MessageToolsStatus | undefined>;
  openingRemark: ComputedRef<string>;
  pendingSteers: ComputedRef<SteerPendingItem[]>;
  // stopLoading: ComputedRef<boolean>;
}

export function useChatbotState(params: UseChatbotStateParams): UseChatbotStateReturn {
  const {
    props,
    chatHelper,
    chatBusinessManager,
    sessionBusinessManager,
    shortcutManager,
    isStandaloneMode,
    isInitialized,
  } = params;

  const messageStatus = computed(() => {
    const agent = (props.chatHelper || chatHelper.value)?.agent;
    return agent?.isChatting?.value ? MessageStatus.Streaming : MessageStatus.Complete;
  });

  const pendingSteers = computed<SteerPendingItem[]>(() => {
    const agent = (props.chatHelper || chatHelper.value)?.agent;
    return (agent?.pendingSteers?.value ?? []) as SteerPendingItem[];
  });

  const messageToolsStatus = computed(() => {
    return messageStatus.value === MessageStatus.Streaming ? MessageToolsStatus.Disabled : undefined;
  });

  const agentInfo = computed(() => (props.chatHelper || chatHelper.value)?.agent?.info.value);
  const isClawAgent = computed(() => agentInfo.value?.agentType === 'claw');

  const effectiveMessageTools = computed(() => props.messageTools);
  const effectiveUpdateTools = computed(() => props.updateTools);
  const effectiveUserMessageTools = computed(() => undefined as IToolBtn[] | undefined);

  /**
   * 文件上传常驻。后端已用工具适配非多模态模型，不再按 support_vision / 快捷指令拦截。
   */
  const effectiveSupportUpload = computed(() => true);

  const chatFeatures = computed<ChatFeatures>(() => {
    const info = agentInfo.value;
    const isClaw = isClawAgent.value;
    return {
      sessionSteer: isSessionSteerEnabled(info) && props.enableSteer !== false,
      sessionFork: isAgentCapabilityEnabled(info, 'sessionFork'),
      messageEdit: isAgentCapabilityEnabled(info, 'messageEdit') && !isClaw,
      messageDelete: isAgentCapabilityEnabled(info, 'messageDelete') && !isClaw,
      messageRebuild: isAgentCapabilityEnabled(info, 'messageRebuild') && !isClaw,
      fileUpload: effectiveSupportUpload.value,
      messageCollapse: props.enableMessageCollapse !== false,
    };
  });

  // TODO: IMessage (chat-helper) 和 Message (chat-x) 类型需要统一
  const messages = computed(() => (chatBusinessManager.value?.messages.value ?? []) as Message[]);
  const isMessagesLoading = computed(() => chatBusinessManager.value?.isMessagesLoading.value ?? false);
  const isGenerating = computed(() => chatBusinessManager.value?.isGenerating.value ?? false);
  // const stopLoading = computed(() => chatBusinessManager.value?.isStopLoading.value ?? false);
  const currentSession = computed(() => sessionBusinessManager.value?.currentSession.value ?? null);

  /**
   * 是否为欢迎状态（新会话，无消息）
   * 独立模式下，初始化完成前不进入欢迎状态，避免页面闪动
   */
  const isWelcomeState = computed(() => {
    if (isStandaloneMode.value && !isInitialized.value) return false;
    return !isMessagesLoading.value && messages.value.length === 0;
  });

  /**
   * 获取欢迎语（markdown 格式）
   */
  const openingRemark = computed(() => {
    return chatHelper.value?.agent.info.value?.conversationSettings?.openingRemark || '';
  });

  /**
   * 输入菜单数据源：props 优先，否则回退 agent.info，再映射为 chat-x menuSources。
   */
  const hostResources = computed<IHostResourceItem[]>(() => {
    if (props.resources?.length) return props.resources;
    return (chatHelper.value?.agent.info.value?.resources ?? []) as IHostResourceItem[];
  });

  const hostPrompts = computed<string[]>(() => {
    if (props.prompts?.length) return props.prompts;
    return chatHelper.value?.agent.info.value?.conversationSettings?.predefinedQuestions ?? [];
  });

  const hostSkills = computed<IHostSkillItem[]>(() => {
    if (props.skills?.length) return props.skills;
    return (chatHelper.value?.agent.info.value?.relatedSkills ?? []).map(skill => ({
      skill_name: skill.skill_name,
      skill_code: skill.skill_code,
      description: skill.description,
      icon: skill.icon,
    }));
  });

  const effectiveMenuSources = computed(() =>
    buildMenuSources({
      skills: hostSkills.value,
      resources: hostResources.value,
      prompts: hostPrompts.value,
    }),
  );

  const chatbotStyle = computed(() => ({
    height: typeof props.height === 'number' ? `${props.height}px` : props.height,
    maxWidth: typeof props.maxWidth === 'number' ? `${props.maxWidth}px` : props.maxWidth,
  }));

  const filteredShortcuts = computed(() => (shortcutManager.value?.shortcuts.value ?? []) as Shortcut[]);

  return {
    messageStatus,
    messageToolsStatus,
    chatFeatures,
    effectiveMessageTools,
    effectiveUpdateTools,
    effectiveUserMessageTools,
    messages,
    isMessagesLoading,
    isGenerating,
    // stopLoading,
    currentSession,
    isWelcomeState,
    openingRemark,
    pendingSteers,
    effectiveMenuSources,
    effectiveSupportUpload,
    chatbotStyle,
    filteredShortcuts,
  };
}
