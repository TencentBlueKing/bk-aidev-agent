<template>
  <div
    ref="containerRef"
    class="ai-chat-container"
    :data-ai-size="size"
    :style="{
      '--resize-main-width': resizeMainWidth,
      '--resize-aside-width': resizeAsideWidthVar,
    }"
  >
    <div
      v-if="chatLoading"
      class="ai-chat-container-loading"
    >
      <MessageLoading />
    </div>
    <ResizeLayout
      v-else
      class="ai-chat-container-resize-layout"
      :class="{
        'ai-is-collapse': isCollapse || displayTabs.length === 0,
        'ai-is-welcome': !messages?.length,
        'is-resizing': isResizing,
      }"
      v-bind="resizeProps"
      @after-resize="handleAfterResize"
      @resizing="handleResizing"
    >
      <template #aside>
        <Transition name="ai-aside-content">
          <div
            v-if="!isCollapse && displayTabs.length > 0"
            ref="fullScreenRef"
            class="ai-full-screen-wrapper"
          >
            <Tab
              :active="selectedTab.name"
              class="ai-chat-container-tab"
              :label-height="40"
              type="unborder-card"
              @change="handleUpdateTabActive"
            >
              <TabPanel
                v-for="tab in displayTabs"
                :key="tab.name"
                class="ai-chat-container-tab-panel"
                :label="
                  () =>
                    h(
                      'div',
                      {
                        class: 'ai-side-tab-label',
                        onVnodeMounted: (node: VNode) => {
                          if (selectedTab.name === tab.name) {
                            scrollActiveTabLabelIntoView(node.el);
                          }
                        },
                      },
                      getSideTabRenderComponent?.(h, tab, { removeCustomTab }) ?? [
                        h(tab.icon ?? NodeTabIcon, {
                          class: 'ai-side-tab-icon',
                        }),
                        withDirectives(
                          h(
                            'span',
                            {
                              class: 'ai-side-tab-label-text',
                            },
                            tab.label ?? '',
                          ),
                          [[vOverflowTips, { ...commonTippyOptions, text: tab.label ?? '' }]],
                        ),
                        tab.closable !== false
                          ? h(CloseIcon, {
                              class: 'ai-side-tab-close-icon',
                              onClick: () => {
                                removeCustomTab(tab.name);
                              },
                            })
                          : null,
                      ],
                    )
                "
                :name="tab.name"
              />
              <template #setting>
                <div class="screen-wrapper">
                  <ToolBtn
                    class="screen-btn"
                    :tippy-options="{
                      ...commonTippyOptions,
                      content: isFullScreen ? t('退出全屏') : t('全屏'),
                    }"
                  >
                    <FullScreenIcon
                      v-if="!isFullScreen"
                      @click="enter"
                    />
                    <UnFullScreenIcon
                      v-else
                      @click="exit"
                    />
                  </ToolBtn>
                </div>
              </template>
            </Tab>
            <div
              v-if="selectedTab && sideRenderComponent"
              :key="selectedTab.name"
              class="ai-chat-container-message-slot"
            >
              <component
                :is="sideRenderComponent"
                :key="selectedTab.name"
                v-bind="selectedTab?.data?.props"
              >
                <template #locateButton>
                  <Button
                    class="ai-locate-button"
                    size="small"
                    text
                    theme="primary"
                    @click="handleLocateMessageGroup(selectedTab?.data?.messageUid)"
                  >
                    {{ t('在对话中定位') }}
                  </Button>
                </template>
              </component>
            </div>
          </div>
        </Transition>
      </template>
      <template #main>
        <!-- 内置消息容器挂上后才显示；业务换掉默认消息槽时没有滚动容器 -->
        <MessageMinimap
          v-if="resolvedFeatures.messageMinimap && messages?.length && messageScrollElement"
          :container="messageScrollElement"
          :message-groups="minimapMessageGroups"
          @locate="handleMinimapLocate"
        />
        <slot
          v-if="messages?.length"
          name="default"
          v-bind="{
            messages,
            features: resolvedFeatures,
            goalCard: goalMode.card,
            pendingSteers: directSteers,
            messageStatus,
            messageGroups,
            selectedUserMessages,
            messageToolsStatus,
            isShareMode,
            commonTippyOptions,
            handleAgentAction,
            onAgentFeedback: onAgentFeedback && messageActions.onAgentFeedback,
            onForkSourceClick,
            onInterruptResume,
            onUserAction: onUserAction && messageActions.onUserAction,
            onUserInputConfirm: onUserInputConfirm && messageActions.onUserInputConfirm,
            onUserShortcutConfirm: onUserShortcutConfirm && messageActions.onUserShortcutConfirm,
          }"
        >
          <MessageContainer
            v-if="messages?.length"
            ref="messageContainerRef"
            v-model:selected-user-messages="selectedUserMessages"
            :enable-selection="isShareMode"
            :features="resolvedFeatures"
            :message-groups="messageGroups"
            :message-status="inputStatus"
            :message-tools="messageTools"
            :message-tools-status="messageToolsStatus"
            :message-tools-tippy-options="commonTippyOptions"
            :messages="messages"
            :on-agent-action="handleAgentAction"
            :on-agent-feedback="onAgentFeedback"
            :on-fork-source-click="onForkSourceClick"
            :on-interrupt-resume="onInterruptResume"
            :on-user-action="onUserAction"
            :on-user-input-confirm="onUserInputConfirm"
            :on-user-shortcut-confirm="onUserShortcutConfirm"
            :pending-steers="directSteers"
            :render-mode="renderMode"
            :steer-retry-disabled="steerRetryDisabled"
            :update-tools="updateTools"
            :user-message-tools="userMessageTools"
            @stop-streaming="handleStopStreaming"
          >
            <template #group="{ group }">
              <slot
                name="group"
                v-bind="{ group }"
              />
            </template>
            <template
              v-if="$slots.message"
              #default="slotProps"
            >
              <slot
                name="message"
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
          </MessageContainer>
        </slot>
        <div
          v-else
          class="ai-welcome-content"
        >
          <slot
            name="welcome"
            v-bind="{ openingRemark, welcomeTitle }"
          >
            <AIBluekingBannerIcon />
            <h2 class="ai-welcome-title">{{ welcomeTitle ?? t('你好，我是小鲸') }}</h2>
            <div
              v-if="openingRemark"
              class="ai-welcome-remark"
            >
              <ContentRender :content="openingRemark" />
            </div>
          </slot>
        </div>
        <template v-if="renderMode !== RenderMode.Share">
          <template v-if="isShareMode">
            <SelectionFooter
              :is-all-selected="isAllSelected"
              :loading="false"
              :selected-count="selectedUserMessages.length"
              @cancel="handleCancelShare"
              @confirm="handleConfirmShare"
              @toggle-all="onToggleShareAll"
            />
          </template>
          <!-- 临时禁用时移出表单并保留草稿。关闭或更换指令时销毁缓存，避免带入下一次填写。 -->
          <KeepAlive
            v-else-if="shortcutForm && !goalMode.composer"
            :key="shortcutForm.id"
          >
            <ShortcutRender
              v-if="resolvedFeatures.shortcuts"
              v-bind="shortcutForm"
              :class="{ 'is-welcome-overlay': !messages?.length }"
              :submit-disabled="shortcutBlocked"
              @close="handleShortcutRenderClose"
              @submit="handleShortcutRenderSubmit"
            />
          </KeepAlive>
          <template v-if="!isShareMode && (goalMode.composer || !shortcutFormVisible)">
            <ChatInput
              ref="chatInputRef"
              v-model:cite="cite"
              v-model:reasoning-effort="reasoningEffort"
              v-model:selected-model="selectedModel"
              :default-upload-files="defaultUploadFiles"
              :features="resolvedFeatures"
              :goal-composer="goalMode.composer"
              :input-max-height="inputMaxHeight"
              :menu-sources="resolvedMenuSources"
              :message-status="inputStatus"
              :model-value="modelValue"
              :models="models"
              :on-send-message="handleSendMessage"
              :on-stop-sending="onStopSending"
              :on-upload="onUpload"
              :placeholder="placeholder"
              :send-disabled-tip="
                pendingApprovalTipText ||
                (activeUserQuestionInterrupt && goalMode.composer?.submit ? t('当前不可操作') : sendDisabledTip)
              "
              :shortcut-id="resolvedFeatures.shortcuts ? selectedShortcut?.id : undefined"
              :shortcuts="shortcuts"
              :tippy-options="commonTippyOptions"
              @delete-file="emits('deleteFile', $event)"
              @delete-shortcut="handleCloseShortcut"
              @model-change="emits('modelChange', $event)"
              @reasoning-effort-change="handleReasoningEffortChange"
              @select-shortcut="handleSelectShortcut"
              @update:model-value="handleUpdateModelValue"
              @upload-files-change="emits('uploadFilesChange', $event)"
            >
              <template
                v-if="$slots['menu-item']"
                #menu-item="scope"
              >
                <slot
                  name="menu-item"
                  v-bind="scope"
                />
              </template>
              <template
                v-if="goalMode.editing || (goalMode.composer && shortcutFormVisible)"
                #panel
              >
                <GoalEditor
                  v-if="goalMode.editing"
                  v-model="goalMode.editText"
                  :busy="goalMode.busy"
                  :disabled="!goalMode.canEdit"
                  :max-height="inputMaxHeight"
                  @cancel="goalMode.cancelEdit"
                  @save="goalMode.saveEdit"
                />
              </template>
              <template #interrupt>
                <UserQuestionCard
                  v-if="activeUserQuestionInterrupt"
                  :interrupt="activeUserQuestionInterrupt"
                  :on-resume="onInterruptResume"
                >
                  <template #question="{ question, qIndex, answer, setAnswer, confirm }">
                    <slot
                      name="interruptQuestion"
                      v-bind="{ question, qIndex, answer, setAnswer, confirm }"
                    />
                  </template>
                </UserQuestionCard>
                <InputInfoAlert
                  v-if="pendingApprovalTipText"
                  :content="pendingApprovalTipText"
                />
                <SteerPendingList
                  v-if="pendingSteers?.length && !directSteers"
                  :items="pendingSteers"
                  :retry-disabled="steerRetryDisabled"
                />
                <GoalBar
                  v-if="goalMode.card || goalMode.error"
                  :mode="goalMode"
                  :tippy-options="commonTippyOptions"
                />
                <!-- 表单缓存随指令切换而重建。功能临时关闭时释放 panel，让用户继续输入。 -->
                <KeepAlive
                  v-if="goalMode.composer && shortcutForm"
                  :key="shortcutForm.id"
                >
                  <ShortcutRender
                    v-if="resolvedFeatures.shortcuts && !goalMode.editing"
                    ref="goalShortcutRef"
                    v-bind="shortcutForm"
                    :submit-disabled="shortcutBlocked"
                    @close="handleShortcutRenderClose"
                    @submit="handleShortcutRenderSubmit"
                  />
                </KeepAlive>
              </template>
            </ChatInput>
          </template>
        </template>
      </template>
    </ResizeLayout>
  </div>
</template>
<script setup lang="ts">
  import {
    type VNode,
    computed,
    ref as deepRef,
    h,
    nextTick,
    onUnmounted,
    shallowRef,
    toValue,
    useTemplateRef,
    watch,
    withDirectives,
  } from 'vue';

  import { Button, ResizeLayout, Tab } from 'bkui-vue';
  import cloneDeep from 'lodash/cloneDeep';

  import { type Message, type UserMessage, MessageRole, MessageStatus } from '../../ag-ui/types';
  import { LOADING_MESSAGE_ID, RenderMode } from '../../common';
  import { type MessageGroup, useMessageGroup } from '../../composables';
  import { FILE_ARTIFACT_TAB_NAME, useArtifactPreviewProvider } from '../../composables/use-artifact-preview';
  import { useCommonTippyProvider, useRenderModeProvider } from '../../composables/use-common';
  import { useCustomTabProvider } from '../../composables/use-custom-tab';
  import { useFullScreen } from '../../composables/use-full-screen';
  import { type AiSizeMode, useGlobalConfig } from '../../composables/use-global-config';
  import { useGoalMode } from '../../composables/use-goal-mode';
  import { useInputMentionProvider } from '../../composables/use-input-mention';
  import { useToastContainerInject, useToastContainerProvider } from '../../composables/use-toast';
  import { OverflowTips as vOverflowTips } from '../../directives';
  import { FullScreenIcon, UnFullScreenIcon } from '../../icons';
  import { CloseIcon, NodeTabIcon } from '../../icons';
  import { AIBluekingBannerIcon, ArtifactTabIcon } from '../../icons';
  import { t } from '../../lang/lang';
  import { collectMessageArtifacts } from '../../utils';
  import { type ResolvedChatFeatures, isMessageToolEnabled, resolveChatFeatures } from '../../utils/chat-features';
  import ToolBtn from '../ai-buttons/tool-btn/tool-btn.vue';
  import ShortcutRender from '../ai-shortcut/shortcut-render/shortcut-render.vue';
  import ContentRender from '../chat-content/content-render/content-render.vue';
  import ChatInput, { type ChatInputEmits, type ChatInputProps } from '../chat-input/chat-input.vue';
  import InputInfoAlert from '../chat-input/input-info-alert.vue';
  import { isComposerSendBlocked } from '../chat-input/send-status';
  import { type SteerPendingItem, SteerPendingList } from '../chat-input/steer-pending-list';
  import FileArtifactPanel from '../chat-message/assistant-message/message-artifacts/file-artifact-panel.vue';
  import { buildSkipResumePayload, UserQuestionCard } from '../chat-message/interrupt-message/user-question';
  import { getVisibleMessageGroups } from '../chat-message/message-container/get-visible-message-groups';
  import { guardMessageActions } from '../chat-message/message-container/message-actions';
  import MessageContainer, {
    type MessageContainerEmits,
    type MessageContainerProps,
  } from '../chat-message/message-container/message-container.vue';
  import MessageMinimap from '../chat-message/message-minimap/message-minimap.vue';
  import { isMessageGenerating } from '../chat-message/message-process/message-process-status';
  import GoalBar from '../goal/goal-bar.vue';
  import GoalEditor from '../goal/goal-editor.vue';
  import MessageLoading from '../message-loading/message-loading.vue';
  import SelectionFooter from '../selection-footer/selection-footer.vue';
  import { scrollLocateTarget } from './locate-message-scroll';
  import { type ChatContainerResizeProps, useAsideResizeProps } from './use-aside-resize-props';

  import type { OnArtifactClick } from '../../ag-ui/types/file';
  import type { GoalActivityMessage } from '../../ag-ui/types/goal';
  import type {
    AITippyProps,
    ChatFeatures,
    CustomBkFlowTabData,
    CustomTab,
    IInputMenuItem,
    IToolBtn,
    MessageSlotProps,
    Shortcut,
    TagSchema,
  } from '../../types';
  import type { OnGoalAction } from '../../types/goal';
  import type { IModelOption, ReasoningEffort } from '../chat-input/model-selector';
  import type { UserQuestionCardSlots } from '../chat-message/interrupt-message/user-question/user-question-card.vue';
  import type { Token } from 'markdown-it/index.js';
  export type ChatContainerProps = {
    /**
     * 侧栏折叠态，受控：传入后一律以外部值为准，
     * 内部展开动作只发 `update:asideCollapsed`，外部不改则不展开；不传时由组件内部自持。
     */
    asideCollapsed?: boolean;
    chatLoading?: boolean;
    commonTippyOptions?: AITippyProps;
    /** 当前聊天实例的常驻功能。未指定的键使用组件默认值。 */
    features?: ChatFeatures;
    // 用于获取侧边栏组件的渲染
    getSideRenderComponent?: (createElement: typeof h, props?: Record<string, unknown>) => undefined | VNode;
    // 用于获取侧边栏 tab 的渲染
    getSideTabRenderComponent?: (
      createElement: typeof h,
      tab: CustomTab<Record<string, unknown>>,
      events: { removeCustomTab: typeof removeCustomTab },
    ) => undefined | VNode;
    /** 点击文件产物时异步获取 download_url / preview_url；未传则隐藏下载、预览无数据 */
    onArtifactClick?: OnArtifactClick;
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    onCustomTabChange?: (tab: CustomTab<CustomBkFlowTabData>) => Promise<any>;
    /** 提供回调时开放目标入口，已有目标和进度直接从 messages 渲染。 */
    onGoalAction?: OnGoalAction;
    openingRemark?: string;
    /** 运行中已提交、尚未被后端吸收的 Agent Steering 指令列表 */
    pendingSteers?: SteerPendingItem[];
    resizeProps?: ChatContainerResizeProps;
    /** 字号主题档位：small(默认 12px) / normal(14px) */
    size?: AiSizeMode;
    /** 消息时间展示所用的 IANA 时区名（如 Asia/Shanghai）；未配置时按浏览器时区展示 */
    timezone?: string;
    welcomeTitle?: string;
  };
  const TabPanel = Tab.TabPanel;
  const slots = defineSlots<{
    codeHeader: (props: { language: string; token: Token[] }) => null | undefined | VNode;
    default: (props: {
      commonTippyOptions?: AITippyProps;
      features: ResolvedChatFeatures;
      goalCard?: GoalActivityMessage;
      handleAgentAction: typeof handleAgentAction;
      isShareMode: boolean;
      messageGroups: MessageContainerProps['messageGroups'];
      messages: Message[];
      messageStatus: MessageContainerProps['messageStatus'];
      messageToolsStatus: MessageContainerProps['messageToolsStatus'];
      onAgentFeedback?: MessageContainerProps['onAgentFeedback'];
      onForkSourceClick?: MessageContainerProps['onForkSourceClick'];
      onInterruptResume?: MessageContainerProps['onInterruptResume'];
      onUserAction?: MessageContainerProps['onUserAction'];
      onUserInputConfirm?: (message: Message, content: UserMessage['content'], docSchema: TagSchema) => Promise<void>;
      onUserShortcutConfirm?: (message: Message, formModel: Record<string, unknown>) => Promise<void>;
      pendingSteers?: SteerPendingItem[];
      selectedUserMessages: Message[];
    }) => null | undefined | VNode;
    group: (props: { group: MessageGroup }) => unknown;
    interruptQuestion: UserQuestionCardSlots['question'];
    'menu-item'?: InstanceType<typeof ChatInput>['$slots']['menu-item'];
    message: (props: MessageSlotProps) => null | undefined | VNode;
    welcome: (props: {
      openingRemark: ChatContainerProps['openingRemark'];
      welcomeTitle: ChatContainerProps['welcomeTitle'];
    }) => null | undefined | VNode;
  }>();
  const props = withDefaults(
    defineProps<
      ChatContainerProps &
        Omit<ChatInputProps, 'features' | 'goalComposer'> &
        Omit<
          MessageContainerProps,
          | 'enableSelection'
          | 'features'
          | 'messageGroups'
          | 'messageToolsTippyOptions'
          | 'pendingSteers'
          | 'steerRetryDisabled'
        >
    >(),
    {
      // 显式给 undefined，避免 Boolean 类型 prop 在未传时被 Vue 转成 false，从而无法区分「外部受控」与「内部自持」
      asideCollapsed: undefined,
      size: 'small',
    },
  );
  const renderMode = defineModel<RenderMode>('renderMode', {
    required: false,
    default: RenderMode.Chat,
  });
  const resolvedFeatures = computed(() => resolveChatFeatures(props.features, renderMode.value));
  const messageActions = guardMessageActions(props, resolvedFeatures);
  const fullScreenRef = useTemplateRef<HTMLElement>('fullScreenRef');
  const { isFullScreen, enter, exit } = useFullScreen(fullScreenRef);

  useRenderModeProvider({ renderMode });

  const containerRef = useTemplateRef<HTMLElement>('containerRef');
  const resizeProps = useAsideResizeProps(containerRef, () => props.resizeProps);

  const sideRenderComponent = computed(() => {
    const tab = selectedTab.value;
    // 自持内容的 Tab（如文件产物）不走业务渲染器，避免空 props 被通用实现吃掉
    if (tab.loadOnSelect === false) {
      return tab.data?.component;
    }
    return props.getSideRenderComponent?.(h, tab.data?.props ?? {}) ?? tab.data?.component;
  });
  /**
   * 输入框菜单数据源：会话产物默认由容器从消息里自动收集；
   * 业务方在 menuSources 里自行传入 artifact 时以传入的为准。
   */
  const resolvedMenuSources = computed(() => {
    const sources = props.menuSources ?? [];
    if (sources.some(item => item.type === 'artifact')) {
      return sources;
    }
    return [...sources, ...collectMessageArtifacts(props.messages)];
  });
  // 消息区文件卡片、侧栏产物面板据此把文件「@ 进输入框」
  const chatInputRef = useTemplateRef<InstanceType<typeof ChatInput>>('chatInputRef');
  useInputMentionProvider({
    insertMention: item => chatInputRef.value?.insertMention?.(item),
  });
  useGlobalConfig({
    // 消息编辑态会就地渲染 ChatInput，菜单与上传经此下发，避免逐层透传
    get menuItemSlot() {
      return slots['menu-item'];
    },
    menuSources: resolvedMenuSources,
    onDeleteFile: file => emits('deleteFile', file),
    onUpload: props.onUpload,
    size: computed(() => props.size ?? 'small'),
    features: resolvedFeatures,
    timezone: computed(() => props.timezone),
  });
  // 浮层（tippy / Teleport 内容）会挂载到 body，脱离 .ai-chat-container 的 data-ai-size 作用域。
  // 将当前 size 同步到 body，使这些浮层也能继承字号主题变量；容器内内容仍由更近的容器属性控制。
  watch(
    () => props.size ?? 'small',
    size => {
      if (typeof document !== 'undefined') {
        document.body.dataset.aiSize = size;
      }
    },
    { immediate: true },
  );
  const selectedShortcut = defineModel<null | Shortcut>('selectedShortcut', {
    required: false,
  });
  const shortcutForm = computed(() =>
    selectedShortcut.value?.components?.length ? selectedShortcut.value : undefined,
  );
  const shortcutFormVisible = computed(() => resolvedFeatures.value.shortcuts && !!shortcutForm.value);
  const cite = defineModel<string>('cite', {
    required: false,
    default: '',
  });
  // 当前选中的模型（值为 llm_name），透传给 ChatInput 的模型选择器（v-model:selectedModel）
  const selectedModel = defineModel<string>('selectedModel', {
    required: false,
  });
  // 当前模型生效的思考深度档位，透传给 ChatInput 的模型选择器（v-model:reasoningEffort）
  const reasoningEffort = defineModel<null | ReasoningEffort>('reasoningEffort', {
    required: false,
  });

  const emits = defineEmits<
    ChatInputEmits &
      MessageContainerEmits & {
        (e: 'shortcutClose'): void;
        (e: 'shortcutSubmit', formModel: Record<string, unknown>): void;
        (e: 'confirmShare', messages: Message[], source?: IToolBtn): void;
        (e: 'collapseChange', isCollapse: boolean, resizeAsideWidth: number): void;
        (e: 'update:asideCollapsed', collapsed: boolean): void;
      }
  >();

  /** 外部未绑定 asideCollapsed 时的兜底状态 */
  const localAsideCollapsed = shallowRef(true);
  /**
   * 侧栏折叠态：严格受控。外部传入时读写都以外部为准，
   * 内部展开动作（文件卡片预览、addCustomTab）只发出 update 事件，外部不改则不展开。
   */
  const asideCollapsed = computed<boolean>({
    get: () => props.asideCollapsed ?? localAsideCollapsed.value,
    set: (collapsed: boolean) => {
      if (props.asideCollapsed === undefined) {
        localAsideCollapsed.value = collapsed;
      }
      emits('update:asideCollapsed', collapsed);
    },
  });

  // 全屏时 tippy 默认挂 body 会跑出全屏层，此时才强制把 appendTo 切到全屏容器；
  // 非全屏原样透传，外部未传时不写入 appendTo 字段，避免 undefined 覆盖各浮层组件自身的挂载点默认值
  const commonTippyOptions = computed<AITippyProps>(() => {
    if (isFullScreen.value && fullScreenRef.value) {
      return { ...props.commonTippyOptions, appendTo: fullScreenRef.value };
    }
    return { ...props.commonTippyOptions };
  });
  useCommonTippyProvider({ tippyOptions: commonTippyOptions });

  // 浏览器全屏只渲染全屏元素子树，toast 同样需要挂进全屏容器才能看到
  const parentToastContainer = useToastContainerInject();
  useToastContainerProvider(() =>
    isFullScreen.value && fullScreenRef.value ? fullScreenRef.value : toValue(parentToastContainer),
  );

  /**
   * 「文件产物」Tab 元信息：侧栏常驻默认 Tab，order 最小排在最前、不可关闭，
   * 不随产物有无增删，无产物时由面板展示空态。内容与图标都挂在 Tab 上，容器不再按 name 特判。
   */
  const FILE_ARTIFACT_TAB = {
    closable: false,
    data: { component: FileArtifactPanel },
    icon: ArtifactTabIcon,
    label: t('文件产物'),
    loadOnSelect: false,
    name: FILE_ARTIFACT_TAB_NAME,
    order: -1,
  };

  const { displayTabs, tabs, selectedTab, isCollapse, addCustomTab, removeCustomTab, selectCustomTab, resetCustomTab } =
    useCustomTabProvider<CustomBkFlowTabData>({
      collapsed: asideCollapsed,
      defaultTab: FILE_ARTIFACT_TAB,
      onTabChange: async tab => {
        // 自持数据的 Tab（如文件产物）不走自定义拉取
        if (tab.loadOnSelect === false) {
          return;
        }
        const tabProps = selectedTab.value.data?.props || {
          loading: true,
          data: {},
        };
        selectedTab.value.data = {
          ...selectedTab.value.data,
          props: tabProps,
        };
        const data = await props.onCustomTabChange?.(tab);
        selectedTab.value.data = {
          ...selectedTab.value.data,
          props: {
            ...tabProps,
            loading: false,
            data,
          },
        };
      },
    });

  const selectedUserMessages = deepRef<Message[]>([]);
  // 记录触发多选态的按钮（share 或标记 triggerSelection 的自定义按钮），确认时作为来源参数回传
  const selectionSource = shallowRef<IToolBtn>();
  const resolveInitialAsideWidth = () => {
    const divide = props.resizeProps?.initialDivide;
    return typeof divide === 'number' ? divide : 400;
  };
  const resizeAsideWidth = shallowRef<number>(resolveInitialAsideWidth());
  /** 展开态宽度：折叠时 resizeAsideWidth 归零，动画与再次展开都要用它还原 */
  const lastExpandedAsideWidth = shallowRef<number>(resolveInitialAsideWidth());
  const isResizing = shallowRef(false);
  const resizeMainWidth = computed(() => {
    return `calc(100% - ${resizeAsideWidth.value}px)`;
  });
  const resizeAsideWidthVar = computed(() => `${lastExpandedAsideWidth.value}px`);

  const {
    messageGroups: groupedMessages,
    sessionArtifacts: messageArtifacts,
    isShareMode,
    isAllSelected,
    onToggleShareAll,
    onCancelShare,
    onConfirmShare,
    pendingApprovalTipText,
    activeUserQuestionInterrupt,
  } = useMessageGroup({
    messages: computed(() => props.messages),
    renderMode: computed(() => renderMode.value),
    selectedUserMessages,
  });

  const readOnly = computed(() => isShareMode.value || renderMode.value === RenderMode.Share);
  const goalMode = useGoalMode(props, {
    readOnly: () => readOnly.value,
    interrupted: () => Boolean(pendingApprovalTipText.value || activeUserQuestionInterrupt.value),
  });
  const messageGroups = computed(() => {
    const groups = groupedMessages.value;
    const tail = groups.at(-1);
    // 暂停或删除时可能只剩目标原文和用户补充。只过滤自动占位，不用历史气泡恢复目标模式。
    if (
      tail?.type !== MessageRole.Loading ||
      tail.messages[0]?.id !== LOADING_MESSAGE_ID ||
      goalMode.latestGoalStatus === 'running' ||
      isMessageGenerating(props.messageStatus)
    )
      return groups;
    if (goalMode.latestGoalStatus) return groups.slice(0, -1);
    if (props.messageStatus === MessageStatus.Complete) {
      // 只检查末尾连续的用户输入。更早一轮的目标不应影响后续普通提问的等待提示。
      for (let index = props.messages.length - 1; index >= 0; index--) {
        const message = props.messages[index];
        if (message.role !== MessageRole.User) break;
        if (message.property?.goal_mode === true) return groups.slice(0, -1);
      }
    }
    return groups;
  });
  // 与输入区共用当前目标的暂停回调和提交锁。暂停被拒绝时不再触发普通停止。
  function handleStopStreaming() {
    if (!resolvedFeatures.value.stopGeneration) return;
    const pause = goalMode.composer?.pause;
    if (pause) return pause();
    emits('stopStreaming');
  }
  const directSteers = computed(() => (goalMode.card && !readOnly.value ? props.pendingSteers : undefined));

  watch(
    () => goalMode.editing,
    editing => {
      if (!editing) nextTick(() => chatInputRef.value?.focus?.());
    },
  );
  const messageContainerRef = useTemplateRef<InstanceType<typeof MessageContainer>>('messageContainerRef');
  const messageScrollElement = shallowRef<HTMLElement | null>(null);

  // 定位器挂在主栏上，可视区判断和点击滚动仍走消息容器
  watch(
    messageContainerRef,
    () => {
      messageScrollElement.value = messageContainerRef.value?.getScrollElement() ?? null;
    },
    { flush: 'post' },
  );

  const handleMinimapLocate = (uid: string) => {
    messageContainerRef.value?.locate(uid);
  };

  // 与消息列表共用同一过滤规则，不回读子组件派生状态
  const minimapMessageGroups = computed(() =>
    getVisibleMessageGroups(messageGroups.value, renderMode.value, props.messageStatus),
  );

  // 输入框里上传成功但尚未发送的文件也可立即预览，移除附件后同步移出侧栏。
  const sessionArtifacts = computed(() => {
    const files = new Map(messageArtifacts.value.map(file => [file.outputId, file]));
    for (const file of chatInputRef.value?.uploadedArtifacts ?? []) {
      files.set(file.outputId, file);
    }
    return [...files.values()];
  });

  // 文件卡片点击 → 命中文件并展开侧栏、切到「文件产物」Tab
  const { activeArtifactId, setActiveArtifactId } = useArtifactPreviewProvider({
    artifacts: sessionArtifacts,
    getOnArtifactClick: () => props.onArtifactClick,
    onOpen: () => {
      addCustomTab(FILE_ARTIFACT_TAB);
    },
  });

  /** 产物列表变化时维护命中态：无产物清空命中，命中项失效时回落到第一个 */
  watch(
    sessionArtifacts,
    list => {
      if (!list.length) {
        setActiveArtifactId('');
        return;
      }
      if (!list.some(item => item.outputId === activeArtifactId.value)) {
        setActiveArtifactId(list[0].outputId);
      }
    },
    { immediate: true },
  );

  watch(isCollapse, newVal => {
    if (newVal) {
      resizeAsideWidth.value = 0;
    } else {
      // 展开时还原宽度，避免折叠时置 0 后主区宽度停留在 100%
      resizeAsideWidth.value = lastExpandedAsideWidth.value;
    }
    emits('collapseChange', newVal, resizeAsideWidth.value);
  });
  const inputStatus = computed(() => {
    // StopLoading 优先级最高，确保停止接口调用期间 UI 立即响应
    if (props.messageStatus === MessageStatus.StopLoading) {
      return MessageStatus.StopLoading;
    }
    if (messageGroups.value?.some(group => group.messages.some(message => message.id === LOADING_MESSAGE_ID))) {
      return MessageStatus.Fetching;
    }
    return props.messageStatus;
  });
  const steerRetryDisabled = computed(
    () =>
      Boolean(pendingApprovalTipText.value || activeUserQuestionInterrupt.value) ||
      isComposerSendBlocked({
        messageStatus: inputStatus.value,
        sessionSteer: resolvedFeatures.value.sessionSteer,
      }),
  );
  const goalShortcutRef = useTemplateRef<InstanceType<typeof ShortcutRender>>('goalShortcutRef');
  const shortcutOptions = () => ({
    model: selectedModel.value,
    reasoningEffort: reasoningEffort.value,
    cite: cite.value,
  });
  const shortcutBlocked = computed(() => {
    if (!resolvedFeatures.value.shortcuts) return true;
    const composer = goalMode.composer;
    if (!composer) return steerRetryDisabled.value;
    if (goalMode.editing || chatInputRef.value?.sendDisabledTip) return true;
    // 目标表单和直发指令使用同一套目标操作权限，普通表单沿用消息发送限制。
    return composer.submit ? composer.disabled : steerRetryDisabled.value;
  });
  const submitShortcut = async (shortcut: Shortcut) => {
    if (shortcutBlocked.value || !goalMode.composer?.submit || selectedShortcut.value?.components?.length) return false;
    return goalMode.composer.submit({ entry: 'shortcut', shortcut: cloneDeep(shortcut), ...shortcutOptions() });
  };
  const handleShortcutRenderClose = () => {
    selectedShortcut.value = null;
    emits('shortcutClose');
  };
  const handleShortcutRenderSubmit = async (formModel: Record<string, unknown>) => {
    if (shortcutBlocked.value) return;
    const shortcut = selectedShortcut.value;
    const submit = goalMode.composer?.submit;
    if (submit) {
      if (!shortcut) return;
      const snapshot = cloneDeep(formModel);
      const form = goalShortcutRef.value;
      const accepted = await submit({
        entry: 'form',
        shortcut: cloneDeep(shortcut),
        formModel: snapshot,
        ...shortcutOptions(),
      });
      if (
        accepted &&
        selectedShortcut.value === shortcut &&
        goalShortcutRef.value === form &&
        form?.matchesForm(snapshot)
      ) {
        selectedShortcut.value = null;
      }
      return;
    }
    emits('shortcutSubmit', formModel);
  };
  const handleCloseShortcut = () => {
    emits('deleteShortcut');
  };
  const handleSelectShortcut = (shortcut: Shortcut) => {
    if (resolvedFeatures.value.shortcuts) emits('selectShortcut', shortcut);
  };
  const handleUpdateModelValue = (value: string | TagSchema, selectedResourceList: IInputMenuItem[]) => {
    emits('update:modelValue', value, selectedResourceList);
  };
  const handleReasoningEffortChange = (model: IModelOption, effort: ReasoningEffort) => {
    emits('reasoningEffortChange', model, effort);
  };

  /**
   * 发送拦截：存在激活的 UserQuestion 中断且为自由文本时，按 resume 回传而非发送新消息。
   * @param content - 输入内容（字符串文本或文件数组）
   * @param docSchema - 富文本结构
   */
  const handleSendMessage = async (content: UserMessage['content'], docSchema: TagSchema) => {
    const activeQuestion = activeUserQuestionInterrupt.value;
    return props.onSendMessage?.(
      content,
      docSchema,
      activeQuestion
        ? {
            payload: buildSkipResumePayload(activeQuestion), // 跳过中断时回传空答案
            interrupt: activeQuestion, // 跳过中断时回传中断对象
          }
        : undefined,
    );
  };

  /**
   * 定位消息组。同一轮提问吸附在顶部时，滚动位置留出提问高度，避免盖住回答开头。
   */
  const handleLocateMessageGroup = (uid?: string) => {
    if (!uid) {
      return;
    }
    const dom = document.getElementById(uid);
    if (!dom) {
      const group = messageGroups.value.find(group => group.messages.some(message => message.uid === uid));
      const groupDom = group ? document.getElementById(group.uid) : null;
      if (groupDom) {
        scrollLocateTarget(groupDom);
      }
      return;
    }
    scrollLocateTarget(dom);
  };
  /**
   * 把选中的侧栏 Tab 标签滚进 tab 栏。
   * 标签不在视口内时跳过：scrollIntoView 会带动 window，文档页多个示例会把页面拖到最后一个容器。
   */
  const scrollActiveTabLabelIntoView = (el: unknown) => {
    if (!(el instanceof HTMLElement)) return;
    const rect = el.getBoundingClientRect();
    if (rect.bottom < 0 || rect.top > window.innerHeight) return;
    el.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'nearest' });
  };
  const handleUpdateTabActive = (name: string) => {
    selectCustomTab(tabs.value.find(tab => tab.name === name)!);
  };

  /**
   * 从当前助手组定位这一轮的用户消息，供分享/多选默认勾选。
   * 找不到对应用户组时返回空数组，仍进入多选态但不预选。
   */
  const resolveCurrentTurnUserMessages = (assistantMessages: Message[]): Message[] => {
    const messageIdSet = new Set(assistantMessages.map(message => message.id).filter(Boolean));
    if (!messageIdSet.size) {
      return [];
    }
    const groupIndex = messageGroups.value.findIndex(group =>
      group.messages.some(message => messageIdSet.has(message.id)),
    );
    if (groupIndex <= 0) {
      return [];
    }
    const prevGroup = messageGroups.value[groupIndex - 1];
    if (prevGroup?.type !== MessageRole.User) {
      return [];
    }
    return [...prevGroup.messages];
  };

  /**
   * 点击Agent 消息工具操作
   * @param tool - 工具
   * @param messages - 消息
   */
  const handleAgentAction = (tool: IToolBtn, messages: Message[]) => {
    if (!isMessageToolEnabled(resolvedFeatures.value, 'assistant', tool)) return;
    // 点击分享，或业务标记了 triggerSelection 的自定义按钮（如保存），进入多选态；确认复用 confirmShare
    if (tool.id === 'share' || tool.triggerSelection) {
      selectionSource.value = tool;
      selectedUserMessages.value = resolveCurrentTurnUserMessages(messages);
      isShareMode.value = true;
      return;
    }
    return props.onAgentAction?.(tool, messages);
  };
  /**
   * 点击确认分享
   */
  const handleConfirmShare = () => {
    if (selectionSource.value?.id === 'share' && !resolvedFeatures.value.messageShare) return;
    // 第二个参数为来源按钮对象，业务据此区分 share / save 等不同确认场景
    emits('confirmShare', onConfirmShare(), selectionSource.value);
    nextTick(() => {
      isShareMode.value = false;
      selectedUserMessages.value = [];
      selectionSource.value = undefined;
    });
  };
  // 取消多选态时同步清理来源标记
  const handleCancelShare = () => {
    onCancelShare();
    selectionSource.value = undefined;
  };

  // 自定义工具和手动多选也使用 SelectionFooter，关闭消息分享时只退出内置分享。
  watch(
    () => resolvedFeatures.value.messageShare,
    enabled => {
      if (!enabled && selectionSource.value?.id === 'share') handleCancelShare();
    },
  );

  // 拖拽期间关闭侧栏宽度过渡，避免动画与鼠标不跟手
  const handleResizing = (w: number) => {
    isResizing.value = true;
    resizeAsideWidth.value = w;
    lastExpandedAsideWidth.value = w;
    emits('collapseChange', isCollapse.value, w);
  };
  const handleAfterResize = () => {
    isResizing.value = false;
  };
  onUnmounted(() => {
    resetCustomTab();
    // 卸载时清理 body 上的字号主题标记，避免残留影响其他场景
    if (typeof document !== 'undefined') {
      delete document.body.dataset.aiSize;
    }
  });

  defineExpose({
    submitShortcut,
    selectedTab,
    addCustomTab,
    removeCustomTab,
    selectCustomTab,
    enterShareMode: () => {
      // 手动进入时不覆盖已经触发多选的工具来源。
      if (isShareMode.value) return;
      selectionSource.value = undefined;
      isShareMode.value = true;
    },
    exitShareMode: handleCancelShare,
  });
</script>
<style lang="scss">
  .ai-chat-container {
    display: flex;
    flex-direction: column;
    width: 100%;
    height: 100%;
    font-size: var(--ai-font-size, 12px);
    border: none;

    &-loading {
      display: flex;
      align-items: center;
      justify-content: center;
      width: 100%;
      height: 100%;
    }

    &-tab {
      padding: 0 16px;

      .bk-tab-header-nav {
        &::-webkit-scrollbar {
          display: inline;
          width: unset;
          height: 0;
        }
      }

      .bk-tab-content {
        display: none;
      }

      .bk-tab-header-item {
        padding: 0 16px;
        font-size: 14px;
      }

      .ai-side-tab-label {
        display: flex;
        gap: 4px;
        align-items: center;
        justify-content: center;

        .ai-side-tab-icon {
          flex-shrink: 0;
          width: 16px;
          height: 16px;
          font-size: 16px;
        }

        .ai-side-tab-label-text {
          max-width: 100px;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
      }

      .ai-side-tab-close-icon {
        margin-left: 4px;
        cursor: pointer;

        &:hover {
          opacity: 0.8;
        }
      }

      .screen-wrapper {
        position: relative;
        display: flex;
        align-items: center;
        justify-content: center;
        width: 100%;
        height: 100%;

        // padding-left: 8px;
        color: #979ba5;

        &::before {
          position: absolute;
          top: 14px;
          left: -8px;
          display: block;
          width: 1px;
          height: 12px;
          content: '';
          background: #eaebf0;
        }

        .screen-btn {
          font-size: var(--ai-font-size, 12px);
        }

        .ai-common-icon {
          /* stylelint-disable-next-line no-descending-specificity */
          &:hover {
            color: #3a84ff;
            cursor: pointer;
          }
        }
      }
    }

    &-resize-layout {
      width: 100%;
      height: 100%;
      border: none !important;

      > main,
      > aside {
        display: flex !important;
        flex-direction: column !important;
        height: 100%;
      }

      > aside {
        // min-width: auto 会以内容最小宽度兜底，收起动画期间内容尚未卸载，需显式放开才能收到 0
        min-width: 0;
        transition: width 0.3s cubic-bezier(0.4, 0, 0.2, 1);
      }

      // 拖拽调宽时关闭过渡，保证跟手
      &.is-resizing > aside {
        transition: none;
      }

      > aside > div:first-child {
        display: flex !important;
        flex-direction: column !important;
        height: 100% !important;
      }

      > main {
        position: relative;
        box-sizing: border-box;
        width: var(--resize-main-width);

        // overflow: visible;

        // 空态下快捷指令保持在输入框位置（贴底），内容过高时向上生长并遮挡欢迎内容，而非被压缩
        .ai-shortcut-render.is-welcome-overlay {
          position: absolute;
          right: 8px;
          bottom: 8px;
          left: 8px;
          z-index: 1;

          // 覆盖自身的 width: 100%，由 left/right 决定宽度，避免超出
          width: auto;
          max-height: calc(100% - 16px);

          // 高度随内容自然撑开，超过可视高度时由外层 max-height 兜底滚动
          .ai-shortcut-render-content {
            max-height: none;
          }
        }
      }

      // 欢迎态顶距只加在主栏，避免整层 chatbot padding 把侧栏一起顶下去导致错位
      &.ai-is-welcome > main {
        padding-top: 15vh;
      }

      &.ai-is-collapse {
        > aside {
          // bkui 把侧栏宽度写在行内，需 !important 覆盖，宽度才能从实际值过渡到 0
          width: 0 !important;
          padding: 0;
          border: none;

          &::after {
            display: none;
          }

          > i {
            display: none;
          }
        }
      }

      .ai-full-screen-wrapper {
        width: 100%;
        height: 100%;
        background-color: white;
      }

      // 展开时不淡入：内容一开始就可见，由 aside width + overflow 裁切显现，
      // 避免浮窗先加宽、内容再弹出两段动画。收起仍淡出。
      .ai-aside-content-enter-active,
      .ai-aside-content-leave-active {
        width: var(--resize-aside-width);
      }

      .ai-aside-content-leave-active {
        transition: opacity 0.3s cubic-bezier(0.4, 0, 0.2, 1);
      }

      .ai-aside-content-leave-to {
        opacity: 0;
      }
    }

    &-message-slot {
      width: 100%;
      height: calc(100% - 40px);

      .ai-locate-button {
        margin-left: auto;
        font-size: var(--ai-font-size, 12px);
        font-weight: normal;
      }
    }

    .ai-welcome-content {
      display: flex;
      flex-direction: column;
      align-items: center;
      width: 100%;
      max-width: 1000px;
      min-height: 0;
      padding: 16px;
      margin: 0 auto;
      text-align: center;

      .ai-blueking-banner-icon {
        flex-shrink: 0;
        width: 309px;
        height: auto;
      }

      .ai-welcome-title {
        flex-shrink: 0;
        margin: 0 0 16px;
        font-size: 20px;
        font-weight: 600;
        line-height: 28px;
        color: #313238;
      }

      .ai-welcome-remark {
        flex: 0 1 auto;
        width: 100%;
        min-height: 0;
        margin-bottom: 24px;
        overflow-y: auto;
        scrollbar-color: #dcdee5 transparent;
        scrollbar-width: thin;

        &::-webkit-scrollbar {
          width: 4px;
        }

        &::-webkit-scrollbar-track {
          background: transparent;
        }

        &::-webkit-scrollbar-thumb {
          background: #dcdee5;
          border-radius: 2px;
        }

        &::-webkit-scrollbar-thumb:hover {
          background: #c4c6cc;
        }

        .ai-markdown-content {
          height: auto;
        }
      }
    }
  }
</style>
