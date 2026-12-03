<template>
  <div
    ref="rootRef"
    :class="['ai-chatbot', props.extCls, { 'welcome-state': isWelcomeState }]"
    :style="chatbotStyle"
  >
    <ChatContainer
      ref="chatContainerRef"
      v-model:aside-collapsed="asideCollapsed"
      v-model:cite="cite"
      v-model:render-mode="internalRenderMode"
      v-model:reasoning-effort="reasoningEffort"
      v-model:selected-model="selectedModelName"
      v-model:selected-shortcut="selectedShortcut"
      :chat-loading="effectiveChatLoading"
      :common-tippy-options="effectiveTippyOptions"
      :enable-message-collapse="props.enableMessageCollapse"
      :execution-tab-visible="props.executionTabVisible"
      :generative-ui="props.generativeUi"
      :get-side-render-component="props.getSideRenderComponent"
      :get-side-tab-render-component="props.getSideTabRenderComponent"
      :message-status="messageStatus"
      :message-tools="effectiveMessageTools"
      :message-tools-status="messageToolsStatus"
      :menu-sources="effectiveMenuSources"
      :messages="messages"
      :model-value="userInput"
      :models="displayModels"
      :on-agent-action="handleAgentAction"
      :on-agent-feedback="handleAgentFeedback"
      :on-artifact-click="handleArtifactClick"
      :on-custom-tab-change="effectiveOnCustomTabChange"
      :on-fork-source-click="handleForkSourceClick"
      :on-interrupt-resume="handleInterruptResume"
      :on-send-message="handleSendMessage"
      :on-stop-sending="handleStopSending"
      :on-upload="handleUpload"
      :on-user-action="handleUserAction"
      :on-user-input-confirm="handleUserInputConfirm"
      :on-user-shortcut-confirm="handleUserShortcutConfirm"
      :opening-remark="openingRemark"
      :pending-steers="visibleSteers"
      :placeholder="props.placeholder"
      :resize-props="effectiveResizeProps"
      :send-while-streaming="isSteerEnabled"
      :shortcut-id="selectedShortcut?.id"
      :shortcuts="filteredShortcuts"
      :size="props.size"
      :timezone="props.timezone"
      :support-upload="effectiveSupportUpload"
      :update-tools="effectiveUpdateTools"
      :user-message-tools="effectiveUserMessageTools"
      :welcome-title="welcomeTitle"
      @collapse-change="handleExecutionPanelChange"
      @confirm-share="handleConfirmShare"
      @delete-file="handleDeleteFile"
      @delete-shortcut="handleCloseShortcut"
      @model-change="handleModelChange"
      @reasoning-effort-change="handleReasoningEffortChange"
      @select-shortcut="handleSelectShortcut"
      @shortcut-close="handleCloseShortcut"
      @shortcut-submit="handleShortcutSubmit"
      @stop-streaming="handleStopStreaming"
      @update:model-value="handleUpdateModelValue"
      @upload-files-change="handleUploadFilesChange"
    >
      <template
        v-if="$slots.welcome"
        #welcome="slotProps"
      >
        <slot
          name="welcome"
          v-bind="slotProps"
        />
      </template>
      <template #message="slotProps">
        <!-- 消费方提供了 #message slot 时，优先使用消费方的渲染 -->
        <slot
          v-if="slots.message"
          name="message"
          v-bind="withRenderDefault(slotProps)"
        />
        <!-- 否则使用默认的 MessageRender（与 renderDefault 同一份渲染函数） -->
        <component
          v-else
          :is="renderDefaultMessage(slotProps)"
        />
      </template>
    </ChatContainer>
  </div>
</template>

<script setup lang="ts">
  import { type VNode, computed, h, ref, useSlots, watch } from 'vue';

  import { ChatContainer, ChatInput, MessageRender } from '@blueking/chat-x';
  import { RenderMode } from '@blueking/chat-x';
  // import { Loading } from 'bkui-vue';

  import { useChatbotInit } from './composables/use-chatbot-init';
  import { useChatbotState } from './composables/use-chatbot-state';
  import { useErrorReporter } from './composables/use-error-reporter';
  import { useForkSession } from './composables/use-fork-session';
  import { useInterruptResume } from './composables/use-interrupt-resume';
  import { useMessageSender } from './composables/use-message-sender';
  import { useShareSelection } from './composables/use-share-selection';
  import { useShortcuts } from './composables/use-shortcuts';
  import { useToolActions } from './composables/use-tool-actions';
  // import SelectionFooter from './selection-footer/selection-footer.vue';

  import type { IShortcut } from '../manager/business/types';
  import type { IChatHelper, IRequestOptions } from '../types';
  import type { ChatBotEmits, ChatBotExpose, ChatBotProps, ChatMessageSlotProps, MessageToolsTippyOptions } from './types';
  import type { ILlmItem, ISupportUpload } from '@blueking/chat-helper';
  import type {
    CustomBkFlowTab,
    IModelOption,
    IToolBtn,
    MessageSlotProps,
    ReasoningEffort,
    Shortcut,
    TagSchema,
    UserMessage,
  } from '@blueking/chat-x';

  const props = withDefaults(defineProps<ChatBotProps>(), {
    chatHelper: undefined,
    url: '',
    enableSelection: false,
    enableSteer: true,
    enableMessageCollapse: true,
    enableModelSelect: true,
    executionTabVisible: true,
    errorToast: true,
    shareLoading: false,
    autoLoad: true,
    useAgentName: false,
    shortcuts: () => [],
    resources: () => [],
    models: undefined,
    modelSelectionManager: undefined,
    renderMode: RenderMode.Chat,
    asideCollapsed: undefined,
  });

  /** 侧栏默认宽度 560px；min 是侧栏下限。主栏下限由 ChatContainer 的 mainMin（默认 400）和浮窗 minWidth 共同保住 */
  const DEFAULT_RESIZE_PROPS = {
    initialDivide: 560 as number | string,
    min: 400,
  };

  const effectiveResizeProps = computed(() => ({
    ...DEFAULT_RESIZE_PROPS,
    ...props.resizeProps,
  }));

  const emit = defineEmits<ChatBotEmits>();
  const slots = useSlots();

  const localAsideCollapsed = ref(true);
  const asideCollapsed = computed({
    get: () => props.asideCollapsed ?? localAsideCollapsed.value,
    set: (collapsed: boolean) => {
      if (props.asideCollapsed === undefined) {
        localAsideCollapsed.value = collapsed;
      }
      emit('update:asideCollapsed', collapsed);
    },
  });
  defineSlots<{
    codeHeader?: (props: { language: string; token: unknown[] }) => unknown;
    message?: (props: ChatMessageSlotProps) => unknown;
    welcome?: (props: { openingRemark?: string; welcomeTitle?: string }) => unknown;
  }>();

  // ==================== Template Refs ====================
  const rootRef = ref<HTMLElement>();
  const chatContainerRef = ref<InstanceType<typeof ChatContainer>>();
  const chatInputRef = ref<InstanceType<typeof ChatInput>>();

  /**
   * tippy 浮层默认挂载到 ChatBot 根节点：挂 body 时浮层脱离组件层级，容易被外层弹窗/抽屉遮挡。
   * 外部显式传入 appendTo 时以外部为准。
   */
  const effectiveTippyOptions = computed<MessageToolsTippyOptions>(() => ({
    ...props.messageToolsTippyOptions,
    appendTo: props.messageToolsTippyOptions?.appendTo ?? (() => rootRef.value ?? document.body),
  }));

  // 共享 ref（由组装层创建，注入到多个 composable）
  const selectedShortcut = ref<null | (Shortcut & { supportUpload?: ISupportUpload })>(null);

  // 渲染模式：由 props 驱动，传给 ChatContainer 的 v-model:renderMode
  const internalRenderMode = computed({
    get: () => props.renderMode ?? RenderMode.Chat,
    set: () => {}, // ChatContainer 可能 set，但由父组件 props 控制，忽略
  });

  /** 暴露给父组件：当前选中模型 llm_code（稳定 ComputedRef，便于 unref） */
  const selectedLlmCode = computed(() => chatBusinessManager.value?.selectedLlmCode.value);

  // 聚焦输入框
  const focusInput = () => {
    chatInputRef.value?.focus?.();
  };

  // ==================== Composable 组装 ====================

  // 0. 统一错误出口（所有 catch 与业务管理器失败事件都汇入此处）
  const { reportError, managerErrorBridge } = useErrorReporter(emit, {
    errorToast: () => props.errorToast,
  });

  // 1. 初始化 + 生命周期
  const {
    chatHelper,
    isStandaloneMode,
    isInitialized,
    isReady,
    initError,
    whenReady,
    chatBusinessManager,
    sessionBusinessManager,
    shortcutManager,
  } = useChatbotInit({ props, emit, reportError, managerErrorBridge });

  const { handleInterruptResume, resumeUserQuestionWithInput } = useInterruptResume({
    chatBusinessManager,
    chatHelper,
    reportError,
  });

  // 2. 消息发送（先于 shortcuts，解决循环依赖）
  const {
    isSteerEnabled,
    failedSteers,
    userInput,
    cite,
    handleUpdateModelValue,
    doSendMessage,
    handleSendMessage,
    handleUpload,
    handleUploadFilesChange,
    handleDeleteFile,
    handleArtifactClick,
    handleStopSending,
    setInputContent,
    stopGeneration,
  } = useMessageSender({
    emit,
    enableSteer: () => props.enableSteer,
    chatHelper,
    chatBusinessManager,
    getRequestOptions: () => props.requestOptions as IRequestOptions | undefined,
    reportError,
    resumeUserQuestionWithInput,
    selectedShortcut,
  });

  // 3. 快捷指令
  const {
    handleSelectShortcut,
    handleCloseShortcut,
    handleShortcutSubmit,
    selectShortcutWithText,
    getShortcutFromMessage,
    buildShortcutProperty,
    sendShortcutDirectly,
  } = useShortcuts({ props, emit, chatHelper, shortcutManager, doSendMessage, reportError, selectedShortcut });

  // 4. 派生状态
  const {
    messageStatus,
    messageToolsStatus,
    effectiveMessageTools,
    effectiveUpdateTools,
    effectiveUserMessageTools,
    messages,
    isMessagesLoading,
    isGenerating,
    currentSession,
    isWelcomeState,
    openingRemark,
    pendingSteers,
    effectiveMenuSources,
    effectiveSupportUpload,
    chatbotStyle,
    filteredShortcuts,
  } = useChatbotState({
    props,
    chatHelper,
    chatBusinessManager,
    sessionBusinessManager,
    shortcutManager,
    isStandaloneMode,
    isInitialized,
  });

  const visibleSteers = computed(() => [...(isSteerEnabled.value ? pendingSteers.value : []), ...failedSteers.value]);

  // 5. 分支会话（须在工具栏动作之前，fork 作为内置 tool 处理）
  const { forkFromMessages, handleForkSourceClick } = useForkSession({
    emit,
    chatHelper,
    sessionBusinessManager,
    reportError,
    exitShareMode: () => chatContainerRef.value?.exitShareMode(),
    clearCite: () => {
      cite.value = '';
    },
  });

  // 6. 工具栏动作
  const {
    handleAgentAction,
    handleAgentFeedback,
    handleUserAction,
    handleUserInputConfirm,
    handleUserShortcutConfirm,
    handleStopStreaming,
  } = useToolActions({
    emit,
    chatHelper,
    chatBusinessManager,
    cite,
    focusInput,
    getShortcutFromMessage,
    buildShortcutProperty,
    getRequestOptions: () => props.requestOptions as IRequestOptions | undefined,
    onFork: forkFromMessages,
    reportError,
    stopGeneration,
  });

  /**
   * 默认消息渲染。模板回退和 `#message` 作用域的 renderDefault 共用这一份，
   * 工具回调绑定的是 ChatBot 自己的 effectiveUserMessageTools / handleUserAction 等。
   */
  const renderDefaultMessage = (slotProps: MessageSlotProps): VNode => {
    const { message, messageToolsStatus, onForkSourceClick, onInterruptResume } = slotProps;
    return h(
      MessageRender,
      {
        message,
        messageTools: effectiveUserMessageTools.value,
        messageToolsStatus,
        onAction: (tool: IToolBtn) => handleUserAction(tool, message),
        onForkSourceClick,
        onInputConfirm: (content: UserMessage['content'], docSchema: TagSchema) =>
          handleUserInputConfirm(message, content, docSchema),
        onInterruptResume,
        onShortcutConfirm: (formModel: Record<string, unknown>) => handleUserShortcutConfirm(message, formModel),
        tippyOptions: effectiveTippyOptions.value,
      },
      slots.codeHeader
        ? {
            codeHeader: (codeSlotProps: { language: string; token: unknown[] }) => slots.codeHeader?.(codeSlotProps),
          }
        : undefined,
    );
  };

  const withRenderDefault = (slotProps: MessageSlotProps): ChatMessageSlotProps => ({
    ...slotProps,
    renderDefault: () => renderDefaultMessage(slotProps),
  });

  // 初始化期间（含 URL 变化重新初始化），委托 ChatContainer 内置 loading
  // 独立模式和非独立模式（AIBlueking）统一处理
  const effectiveChatLoading = computed(() => !isInitialized.value || isMessagesLoading.value);

  // 欢迎标题：useAgentName 为 true 时使用 agentName，否则由 ChatContainer 使用默认文案
  const welcomeTitle = computed(() => {
    if (!props.useAgentName) return undefined;
    return chatHelper.value?.agent.info.value?.agentName || undefined;
  });

  // 模型选择：仅在启用且列表非空时传给 ChatContainer（空列表不展示 ModelSelector）
  const displayModels = computed(() => {
    if (props.enableModelSelect === false) {
      return undefined;
    }
    const list = chatBusinessManager.value?.models.value ?? [];
    return list.length > 0 ? (list as IModelOption[]) : undefined;
  });

  const selectedModelName = computed({
    get: () => chatBusinessManager.value?.selectedModelName.value ?? '',
    set: (name: string) => {
      chatBusinessManager.value?.setSelectedModelByName(name);
    },
  });

  const handleModelChange = (model: IModelOption) => {
    chatBusinessManager.value?.setSelectedModel(model as ILlmItem);
  };

  const reasoningEffort = computed<ReasoningEffort | null>({
    get: () => chatBusinessManager.value?.reasoningEffort?.value ?? null,
    set: (effort: ReasoningEffort | null | undefined) => {
      chatBusinessManager.value?.setReasoningEffort(effort ?? null);
    },
  });

  const handleReasoningEffortChange = (_model: IModelOption, effort: ReasoningEffort) => {
    chatBusinessManager.value?.commitReasoningEffort(effort);
  };

  // 外部 models 变更时同步到 manager（初始化后）
  watch(
    () => props.models,
    models => {
      if (props.enableModelSelect === false || !chatBusinessManager.value) {
        return;
      }
      if (models?.length) {
        chatBusinessManager.value.setModels(models as ILlmItem[]);
      }
    },
  );

  // 7. 分享确认（选择模式 UI 由 ChatContainer 内部管理）
  const { handleConfirmShare } = useShareSelection({
    emit,
    chatHelper,
    isStandaloneMode,
  });

  // ==================== 执行情况面板联动 ====================
  const handleExecutionPanelChange = (isCollapse: boolean, resizeAsideWidth?: number) => {
    emit('execution-panel-change', isCollapse, resizeAsideWidth);
  };

  // ==================== 自定义 Tab 数据加载 ====================
  const effectiveOnCustomTabChange = async (tab: CustomBkFlowTab) => {
    if (props.onCustomTabChange) {
      return props.onCustomTabChange(tab);
    }
    const tabProps = tab.data?.props;
    if (tabProps?.task_id != null && tabProps?.node_id) {
      return chatHelper.value?.message.getFlowAgentTaskNodeInfo(tabProps.task_id, tabProps.node_id);
    }
  };

  // ==================== 辅助方法 ====================

  // 刷新 agentInfo 并更新内部状态
  const updateAgentInfo = async () => {
    const helper = chatHelper.value;
    if (!helper) return null;

    try {
      await helper.agent.getAgentInfo();
      const info = helper.agent.info.value ?? null;
      if (info?.conversationSettings?.commands) {
        shortcutManager.value?.setAgentShortcuts(info.conversationSettings.commands as IShortcut[]);
      }
      return info;
    } catch (err) {
      reportError(err, 'Failed to update agentInfo');
      return null;
    }
  };

  // 切换会话
  const switchSession = async (sessionCode: string) => {
    if (!sessionBusinessManager.value) {
      console.error('[ChatBot] Cannot switch session: sessionBusinessManager not initialized');
      return;
    }
    try {
      await sessionBusinessManager.value.switchSession(sessionCode);
      emit('session-switched', sessionBusinessManager.value.currentSession.value);
    } catch (error) {
      reportError(error, 'Failed to switch session');
    }
  };

  // 设置引用文本
  const setCiteText = (text: string) => {
    cite.value = text;
  };

  // 获取 chatHelper 实例
  const getChatHelper = (): IChatHelper | null => chatHelper.value;

  // ==================== Expose ====================
  defineExpose<ChatBotExpose>({
    sendMessage: (message: string) => handleSendMessage(message, [[]]),
    stopGeneration,
    switchSession,
    messages,
    currentSession,
    isGenerating,
    get isReady() {
      return isReady.value;
    },
    whenReady,
    getChatHelper,
    setCiteText,
    setInputContent,
    focusInput,
    enterShareMode: () => chatContainerRef.value?.enterShareMode(),
    exitShareMode: () => chatContainerRef.value?.exitShareMode(),
    selectShortcut: (shortcut: IShortcut, selectedText?: string) => {
      selectShortcutWithText(shortcut as unknown as Shortcut, selectedText);
    },
    sendShortcut: (shortcut: IShortcut, selectedText?: string) => {
      return sendShortcutDirectly(shortcut as unknown as Shortcut, selectedText);
    },
    updateAgentInfo,
    selectedLlmCode,
  });
</script>

<style lang="scss">
  .ai-chatbot {
    display: flex;
    flex-direction: column;
    width: 100%;
    height: 100%;

    // overflow: hidden;
    background: transparent;
    border-radius: 12px;

    .chatbot-welcome {
      display: flex;
      flex-direction: column;
      align-items: center;
      width: 100%;
      max-height: 100%;
      padding: 16px;
      overflow: hidden;

      .welcome-content {
        position: relative;
        display: flex;
        flex-direction: column;
        align-items: center;
        width: 100%;
        padding-top: 80px;
        margin-bottom: 24px;
        text-align: center;
      }

      .welcome-banner {
        position: absolute;
        top: 0;
        left: 50%;
        width: 309px;
        height: auto;
        transform: translateX(-50%);
      }

      .welcome-title {
        position: relative;
        margin: 0 0 16px;
        font-size: 20px;
        font-weight: 600;
        line-height: 28px;
        color: #313238;
      }

      .welcome-remark {
        width: 100%;
        max-height: 200px;
        overflow-y: auto;
        font-size: 12px;
        line-height: 20px;
        color: #63656e;

        &::-webkit-scrollbar {
          width: 4px;
        }

        &::-webkit-scrollbar-thumb {
          background: #dcdee5;
          border-radius: 2px;
        }

        // 覆盖 markdown-content 的样式，内容居中但容器宽度占满
        .markdown-content {
          .markdown-body {
            text-align: center;
          }
        }
      }
    }

    .chatbot-messages {
      flex: 1;
      padding: 16px 0 16px 16px;
      overflow-y: auto;
      scrollbar-color: #dcdee5 transparent;

      // Firefox 滚动条样式
      scrollbar-width: thin;

      // 滚动条样式优化
      &::-webkit-scrollbar {
        width: 6px;
      }

      &::-webkit-scrollbar-track {
        background: transparent;
      }

      &::-webkit-scrollbar-thumb {
        background: #dcdee5;
        border-radius: 3px;
        transition: background 0.2s;

        &:hover {
          background: #c4c6cc;
        }
      }

      .message-group {
        max-width: 1000px;
        padding-right: 16px;
        margin-right: auto;
        margin-left: auto;
      }
    }

    .message-wrapper {
      .message-tools-hover {
        opacity: 0;
        transition: opacity 0.2s ease-in-out;
      }

      &:hover .message-tools-hover {
        opacity: 1;
      }
    }

    .chatbot-loading {
      display: flex;
      align-items: center;
      justify-content: center;
      height: 100%;
      font-size: 12px;
      color: #979ba5;
    }

    .chatbot-error {
      display: flex;
      align-items: center;
      justify-content: center;
      height: 100%;
      padding: 16px;
      font-size: 12px;
      color: #ea3636;
      text-align: center;
    }

    .ai-chat-container-loading,
    .ai-chat-container-resize-layout {
      animation: chatbot-content-fade-in 0.3s ease-out;
    }

    .chatbot-input {
      width: 100%;
      max-width: 1032px;
      padding: 16px;
      margin: 0 auto;
    }
  }

  @keyframes chatbot-content-fade-in {
    from {
      opacity: 0;
    }

    to {
      opacity: 1;
    }
  }
</style>
