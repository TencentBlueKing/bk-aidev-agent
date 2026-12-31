<template>
  <teleport :to="props.teleportTo">
    <div :class="['ai-blueking-v2', props.extCls, attrs.class]">
      <!-- 可拖拽容器 -->
      <draggable-container
        ref="draggableContainerRef"
        :compressed-padding="props.miniPadding"
        :default-height="props.defaultHeight"
        :default-width="props.defaultWidth"
        :default-x="props.defaultLeft"
        :default-y="props.defaultTop"
        :drag-handle="'.drag-handle'"
        :draggable="props.draggable"
        :max-width="props.maxWidth"
        :max-width-percent="80"
        :min-width="mainColumnMinWidth"
        :visible="panelVisible"
        @compression-change="handleCompressionChange"
        @drag-stop="handleDragStop"
        @dragging="handleDragging"
        @resize-stop="handleResizeStop"
        @resizing="handleResizing"
      >
        <div :class="['ai-blueking-panel', { 'has-messages': !isWelcomeState }]">
          <!-- 独立的 Header 组件 -->
          <AIHeader
            v-if="!props.hideHeader"
            :agent-name="agentName"
            :aside-collapsed="asideCollapsed"
            :auto-generate-loading="autoGenerateLoading"
            :chat-helper="chatHelper"
            :draggable="props.draggable"
            :dropdown-menu-config="props.dropdownMenuConfig"
            :enable-chat-session="effectiveEnableChatSession"
            :has-permission="hasPermission"
            :has-session-contents="hasSessionContents"
            :is-compression-height="isCompressed"
            :render-mode="props.renderMode"
            :selected-llm-code="selectedLlmCode"
            :session-business-manager="sessionBusinessManager"
            :session-name="sessionName"
            :show-compression-icon="props.showCompressionIcon"
            :show-history-icon="props.showHistoryIcon"
            :show-more-icon="props.showMoreIcon"
            :show-new-chat-icon="props.showNewChatIcon"
            :title="props.title"
            @auto-generate-name="handleAutoGenerateName"
            @close="handleClose"
            @help-click="handleHelpClick"
            @history-click="handleHistoryClick"
            @history-session-delete="handleHistorySessionDelete"
            @history-session-rename="handleHistorySessionRename"
            @history-session-switch="handleHistorySessionSwitch"
            @new-chat="handleNewChat"
            @new-chat-created="handleNewChatCreated"
            @rename="handleRename"
            @share="handleShare"
            @toggle-aside="handleToggleAside"
            @toggle-compression="handleToggleCompression"
          >
            <template
              v-if="$slots.headerLeft"
              #headerLeft
            >
              <slot name="headerLeft" />
            </template>
            <template
              v-if="$slots.headerActions"
              #headerActions
            >
              <slot name="headerActions" />
            </template>
          </AIHeader>

          <!-- ChatBot 核心组件（仅聊天区域） -->
          <ChatBot
            ref="chatBotRef"
            :always-create-new-session="props.alwaysCreateNewSession"
            :aside-collapsed="asideCollapsed"
            :auto-load="props.loadRecentSessionOnMount"
            :chat-helper="chatHelper"
            :enable-message-collapse="props.enableMessageCollapse"
            :enable-model-select="props.enableModelSelect"
            :enable-steer="props.enableSteer"
            :error-toast="false"
            :execution-tab-visible="props.executionTabVisible"
            :generative-ui="props.generativeUi"
            :get-side-render-component="props.getSideRenderComponent"
            :get-side-tab-render-component="props.getSideTabRenderComponent"
            :hello-text="props.helloText"
            :message-tools="props.messageTools"
            :model-selection-manager="modelSelection"
            :models="props.models"
            :on-custom-tab-change="props.onCustomTabChange"
            :placeholder="props.placeholder"
            :prompts="props.prompts"
            :render-mode="props.renderMode"
            :request-options="props.requestOptions"
            :resize-props="resolvedResizeProps"
            :resources="props.resources"
            :session-code="props.initialSessionCode"
            :share-loading="isShareLoading"
            :shortcuts="props.shortcuts"
            :size="props.size"
            :style="{ height: props.hideHeader ? '100%' : 'calc(100% - 48px)' }"
            :timezone="props.timezone"
            :update-tools="props.updateTools"
            :url="normalizedUrl"
            :use-agent-name="props.useAgentName"
            @agent-action="(tool, messages) => emit('agent-action', tool, messages)"
            @cancel-share="handleCancelShare"
            @confirm-share="(messages: Message[], source) => handleConfirmShare(messages, source)"
            @error="(err: Error) => handleError(err)"
            @execution-panel-change="handleExecutionPanelChange"
            @receive-end="handleReceiveEnd"
            @receive-start="handleReceiveStart"
            @receive-text="handleReceiveText"
            @rename="handleSessionRenamed"
            @request-share="handleShare"
            @send-message="(msg: string) => handleSendMessage(msg)"
            @session-switched="(session: ISession | null) => handleSessionSwitched(session)"
            @shortcut-click="handleShortcutClick"
            @stop="handleStop"
            @update:aside-collapsed="handleAsideCollapsedUpdate"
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
            <template
              v-if="$slots.codeHeader"
              #codeHeader="slotProps"
            >
              <slot
                name="codeHeader"
                v-bind="slotProps"
              />
            </template>
            <template
              v-if="$slots.message"
              #message="slotProps"
            >
              <slot
                name="message"
                v-bind="slotProps"
              />
            </template>
          </ChatBot>
        </div>
      </draggable-container>

      <!-- Nimbus 悬浮球 -->
      <nimbus-button
        v-if="!props.hideNimbus"
        v-model:is-minimize="nimbusMinimized"
        v-model:is-panel-show="panelVisible"
        :position="props.nimbusPosition"
        :size="props.nimbusSize"
        @click="handleNimbusClick"
      />

      <!-- 划词选择弹窗（使用 chat-x 的 AiSelection 组件） -->
      <AiSelection
        v-if="effectiveEnablePopup"
        v-model:visible="aiSelectionVisible"
        :exclude-selectors="['.draggable-container-wrapper']"
        :max-shortcut-count="props.shortcutLimit"
        :shortcuts="filteredPopupShortcuts"
        @select-shortcut="handleAiSelectionShortcut"
        @selection-change="handleSelectionChange"
      />

      <!-- bkui Message 挂 body 时层级约 6000，会被本浮层挡住，故挂进浮层内部 -->
      <div
        ref="toastHostRef"
        aria-live="polite"
        class="ai-blueking-toast-host"
      />
    </div>
  </teleport>
</template>

<script setup lang="ts">
  import { computed, ref, useAttrs } from 'vue';

  import { type ShowToastOptions, AiSelection, showToast, useToastContainerProvider } from '@blueking/chat-x';

  import AIHeader from './components/ai-header/index.vue';
  import ChatBot from './components/chat-bot.vue';
  import {
    useAiBluekingInit,
    useAiSelection,
    usePanelContainer,
    useSessionHandlers,
    useShareHandlers,
  } from './composables';
  import { defaultProps } from './config';
  import { DraggableContainer } from './containers';
  import NimbusButton from './views/nimbus.vue';

  import type { ChatMessageSlotProps } from './components/types';
  import type { AIBluekingEmits, AIBluekingExpose, AIBluekingProps, ISession } from './types';
  import type { Message } from '@blueking/chat-x';

  // 根节点为 teleport，无法自动继承 class 等透传属性，改为手动合并到内层容器
  defineOptions({ inheritAttrs: false });

  const props = withDefaults(defineProps<AIBluekingProps>(), defaultProps);
  /** 主栏下限。resizeProps.mainMin 优先，否则用浮窗 minWidth */
  const mainColumnMinWidth = computed(() => props.resizeProps?.mainMin ?? props.minWidth);
  const resolvedResizeProps = computed(() => ({
    ...props.resizeProps,
    mainMin: mainColumnMinWidth.value,
  }));
  const emit = defineEmits<AIBluekingEmits>();
  const attrs = useAttrs();
  defineSlots<{
    codeHeader?: (props: { language: string; token: unknown[] }) => unknown;
    headerActions?: () => unknown;
    headerLeft?: () => unknown;
    message?: (props: ChatMessageSlotProps) => unknown;
    welcome?: (props: { openingRemark?: string; welcomeTitle?: string }) => unknown;
  }>();

  // ==================== 0. Toast 挂载点 ====================
  // 子组件（ChatBot / AIHeader / chat-x）经 inject 取用；本组件自身的 composable 无法 inject 自己的 provide，显式传入 toast
  const toastHostRef = ref<HTMLElement>();
  useToastContainerProvider(toastHostRef);
  const toast = (options: ShowToastOptions) => showToast(options, toastHostRef.value);

  // ==================== 1. 核心初始化 ====================
  const {
    chatHelper,
    componentManager,
    modelSelection,
    sessionBusinessManager,
    shareBusinessManager,
    shortcutManager,
    forwarders,
    forwardToManager,
    chatBotRef,
    draggableContainerRef,
    panelVisible,
    nimbusMinimized,
    normalizedUrl,
    agentName,
    currentSession,
    isCompressed,
    isWelcomeState,
    effectiveEnableChatSession,
    effectiveEnablePopup,
    handleError,
    reportSdkError,
    ensureSessionReady,
    updateAgentInfo,
  } = useAiBluekingInit({
    props,
    emit: emit as (event: string, ...args: unknown[]) => void,
    toast,
  });

  /** Header 展示/新建会话用的当前选中模型（与 ChatBot 共享同一管理器） */
  const selectedLlmCode = computed(() => modelSelection.selectedLlmCode.value);

  // ==================== 2. 面板/容器控制 ====================
  const {
    show,
    hide,
    handleShow,
    handleClose,
    handleNimbusClick,
    handleDragging,
    handleResizing,
    handleDragStop,
    handleResizeStop,
    handleToggleCompression,
    handleCompressionChange,
    handleExecutionPanelChange,
    handleToggleAside,
    handleAsideCollapsedUpdate,
    asideCollapsed,
    sendMessage,
    handleReceiveStart,
    handleReceiveText,
    handleReceiveEnd,
    handleStop,
    stopGeneration,
    setCiteText,
    setInputContent,
    focusInput,
    selectShortcut,
    sendShortcut,
    getChatHelper,
    updatePosition,
    updateSize,
    updatePositionAndSize,
    handleShortcutClick,
  } = usePanelContainer({
    componentManager,
    chatBotRef,
    forwarders,
    forwardToManager,
    beforeNimbusClick: props.beforeNimbusClick,
    ensureSessionReady,
  });

  // ==================== 3. 会话管理 ====================
  const {
    sessionName,
    hasPermission,
    hasSessionContents,
    autoGenerateLoading,
    handleNewChat,
    handleNewChatCreated,
    handleHistoryClick,
    handleHistorySessionSwitch,
    handleHistorySessionDelete,
    handleHistorySessionRename,
    handleAutoGenerateName,
    handleHelpClick,
    handleRename,
    handleSessionRenamed,
    handleSessionSwitched,
    addNewSession,
    switchToSession,
    updateSessionName,
  } = useSessionHandlers({
    chatHelper,
    sessionBusinessManager,
    chatBotRef,
    forwarders,
    reportSdkError,
    currentSession,
  });

  // ==================== 4. 分享模式 ====================
  const { isShareLoading, handleShare, handleCancelShare, handleConfirmShare } = useShareHandlers({
    shareBusinessManager,
    chatBotRef,
    emit: (event, messages, source) => emit(event, messages, source),
    forwarders,
    reportSdkError,
    toast,
  });

  // ==================== 5. 划词选择 ====================
  const { aiSelectionVisible, filteredPopupShortcuts, handleSelectionChange, handleAiSelectionShortcut } =
    useAiSelection({
      shortcutManager,
      chatBotRef,
      forwardToManager,
      show,
      props,
    });

  // ==================== 消息发送桥接 ====================
  const handleSendMessage = (message: string) => {
    hasSessionContents.value = true;
    if (currentSession.value?.sessionCode) {
      sessionBusinessManager.markSessionHasContent(currentSession.value.sessionCode);
    }
    forwarders.sendMessage(message);
  };

  // ==================== Expose ====================
  defineExpose<AIBluekingExpose>({
    show,
    handleShow,
    handleClose,
    hide,
    sendMessage,
    selectShortcut,
    sendShortcut,
    getChatHelper,
    stopGeneration,
    addNewSession,
    switchToSession,
    updateSessionName,
    updatePosition,
    updateSize,
    updatePositionAndSize,
    setCiteText,
    setInputContent,
    focusInput,
    updateAgentInfo,
  });
</script>

<style lang="scss" scoped>
  .ai-blueking-v2 {
    position: fixed;
    top: 0;
    left: 0;
    z-index: 10000;
    width: 100vw;
    height: 100vh;
    pointer-events: none;
  }

  /* 全视口透明层：Message absolute 相对此定位 */
  .ai-blueking-toast-host {
    position: absolute;
    inset: 0;
    overflow: visible;
    pointer-events: none;

    /* 外壳 pointer-events: none 会被继承，Message 需显式恢复才能点击关闭 */
    :deep(.bk-message) {
      pointer-events: auto;
    }
  }

  .ai-blueking-panel {
    display: flex;
    flex-direction: column;
    width: 100%;
    height: 100%;

    // overflow: hidden;
    background:
      linear-gradient(
        154deg,
        rgb(163 150 234 / 16%) 0%,
        rgb(187 176 234 / 12%) 8%,
        rgb(95 107 246 / 8%) 13%,
        rgb(35 93 250 / 4%) 35%,
        transparent 50%
      ),
      #fff;
    border-radius: 12px;

    &.has-messages {
      background: #fff;
    }
  }
</style>
