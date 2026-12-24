<template>
  <div
    ref="messageContainerRef"
    class="ai-message-container"
  >
    <!-- 按问答轮次包一层：用户提问吸附置顶以所在轮次为边界，滚到下一轮时随内容离开 -->
    <div
      v-for="(turn, turnIndex) in messageTurns"
      :key="turnIndex"
      class="ai-message-turn"
    >
      <div
        v-for="{ group, groupIndex } in turn"
        :id="group.uid"
        :key="groupIndex"
        class="message-group"
        :class="{ 'is-sticky': isStickyGroup(group), 'is-stuck': stuckGroupUids.has(group.uid) }"
        :data-message-group-id="group.uid"
        :style="{
          backgroundColor: group.checked ? '#f5f7fa' : undefined,
        }"
        @mouseenter="handleMouseEnter(group)"
        @mouseleave="e => handleMouseLeave(group, e)"
      >
        <slot
          name="group"
          v-bind="{ group }"
        >
          <Checkbox
            v-if="hasSelectionCheckbox(group)"
            class="message-group-checkbox"
            :class="{ 'is-user-group': group.type === MessageRole.User }"
            :model-value="group.checked"
            @update:model-value="(checked: boolean) => handleCheckboxChange(group, checked)"
          />
          <div
            class="message-group-messages"
            :class="{
              'message-group-enabled-selection':
                renderMode === RenderMode.Share || (enableSelection && group.type !== MessageRole.Loading),
            }"
            :style="{
              width: hasSelectionCheckbox(group) ? 'calc(100% - 16px)' : '100%',
            }"
          >
            <GoalPendingMessages
              v-if="showSteers && group.type === MessageRole.Loading && groupIndex === visibleMessageGroups.length - 1"
              :disabled="steerRetryDisabled"
              :items="pendingSteers"
            />
            <MessageProcessList
              :enabled="shouldShowMessageProcess(group)"
              :features="resolvedFeatures"
              :generating="isGenerating && groupIndex === visibleMessageGroups.length - 1"
              :messages="group.messages"
              :request-created-at="resolveRequestCreatedAt(groupIndex)"
            >
              <template #message="{ message }">
                <div
                  class="ai-message-item"
                  :data-message-id="resolveMessageDomId(message)"
                >
                  <slot
                    name="default"
                    v-bind="resolveMessageSlotProps(message)"
                  >
                    <MessageRender v-bind="resolveMessageSlotProps(message)">
                      <template
                        v-if="$slots.answeredQuestion"
                        #answeredQuestion="slotProps"
                      >
                        <slot
                          name="answeredQuestion"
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
                    </MessageRender>
                  </slot>
                </div>
              </template>
            </MessageProcessList>
            <MessageTools
              v-if="
                renderMode !== RenderMode.Share &&
                !(enableSelection && group.type !== MessageRole.Loading) &&
                !group.pause &&
                !onlyGoalCards(group.messages) &&
                group.type === MessageRole.Assistant &&
                messageToolsStatus !== MessageToolsStatus.Hidden
              "
              :message-tools="messageTools"
              :message-tools-status="messageToolsStatus"
              :on-action="(tool: IToolBtn) => handleAgentAction(tool, group.messages)"
              :style="{ visibility: group.isHover || loadingGroupUids.has(group.uid) ? 'visible' : 'hidden' }"
              :tippy-options="props.messageToolsTippyOptions"
              :update-tools="resolveUpdateTools(group.messages)"
              @feedback="
                (tool: IToolBtn, reasonList: string[], otherReason: string) =>
                  messageActions.onAgentFeedback(tool, group.messages, reasonList, otherReason)
              "
              @loading-change="(loading: boolean) => handleToolsLoadingChange(group.uid, loading)"
            >
              <!-- 设计稿：AI 消息的时间在工具图标右侧 -->
              <template #append>
                <MessageTime :created-at="resolveGroupCreatedAt(group.messages)" />
              </template>
            </MessageTools>
          </div>
        </slot>
      </div>
    </div>
    <GoalPendingMessages
      v-if="showSteers && visibleMessageGroups.at(-1)?.type !== MessageRole.Loading"
      :disabled="steerRetryDisabled"
      :items="pendingSteers"
    />
    <div
      ref="messageContainerBottomRef"
      class="message-container-bottom"
      tabindex="0"
    />
    <div class="ai-message-fixed-bottom">
      <ScrollBtn
        v-if="resolvedFeatures.stopGeneration"
        v-show="isGenerating"
        :loading="messageStatus === MessageStatus.StopLoading"
        :title="messageStatus === MessageStatus.StopLoading ? t('正在停止') : t('停止生成')"
        @click="$emit('stopStreaming')"
      >
        <template #icon>
          <CloseCircleIcon />
        </template>
      </ScrollBtn>
      <ScrollBtn
        v-show="debouncedShowScrollBottomBtn"
        :title="t('返回底部')"
        @click="() => toScrollBottom('smooth')"
      >
        <template #icon>
          <ArrowDownIcon />
        </template>
      </ScrollBtn>
    </div>
  </div>
</template>
<script setup lang="ts">
  import { type VNode, computed, nextTick, onMounted, onScopeDispose, shallowRef, useTemplateRef, watch } from 'vue';

  import { Checkbox } from 'bkui-vue';

  import {
    type Message,
    type MessageForkInfo,
    type UserMessage,
    MessageRole,
    MessageStatus,
  } from '../../../ag-ui/types';
  import { CONST_MESSAGE_TOOLS, CONST_UPDATE_TOOLS, RenderMode } from '../../../common';
  import { type MessageGroup, useClipboard, useContainerScrollProvider } from '../../../composables';
  import { isGoalActivity, isMessageListItem } from '../../../composables/goal/goal-message';
  import { findMessageGroupElement } from '../../../composables/use-message-minimap';
  import { ArrowDownIcon, CloseCircleIcon } from '../../../icons';
  import { t } from '../../../lang/lang';
  import { type Token } from '../../../markdown-it';
  import { type MessageToolsConfig, type MessageToolsResolver, MessageToolsStatus } from '../../../types/tool';
  import { mergeToolsById } from '../../../utils';
  import { isMessageToolEnabled, resolveChatFeatures } from '../../../utils/chat-features';
  import ScrollBtn from '../../ai-buttons/scroll-btn/scroll-btn.vue';
  import { goalSummary } from '../../goal/goal-display';
  import GoalPendingMessages from '../../goal/goal-pending-messages.vue';
  import MessageTime from '../../message-tools/message-time/message-time.vue';
  import MessageTools, { type MessageToolsProps } from '../../message-tools/message-tools.vue';
  import MessageProcessList from '../message-process/message-process-list.vue';
  import {
    isMessageGenerating,
    onlyGoalCards,
    shouldShowMessageProcess,
  } from '../message-process/message-process-status';
  import MessageRender from '../message-render/message-render.vue';
  import { getVisibleMessageGroups } from './get-visible-message-groups';
  import { guardMessageActions } from './message-actions';

  import type { OnInterruptResume } from '../../../ag-ui/types/interrupt';
  import type { IToolBtn, MessageContainerFeatures, MessageSlotProps, TagSchema } from '../../../types';
  import type { SteerPendingItem } from '../../chat-input/steer-pending-list';
  import type { UserQuestionAnsweredCardSlots } from '../interrupt-message/user-question/user-question-answered-card.vue';

  export type MessageContainerEmits = {
    (e: 'stopStreaming'): void;
  };

  export type MessageContainerProps = {
    enableSelection?: boolean; // 是否启用多选模式
    /** 消息工具、过程折叠及消息区停止入口。 */
    features?: MessageContainerFeatures;
    messageGroups: MessageGroup[]; // 消息分组列表
    messages: Message[];
    messageStatus?: MessageStatus;
    // 自定义 AI 消息主工具组（copy/cite/rebuild/share 一排）；以内置列表为基底，按 id 覆盖同名项、追加新项
    messageTools?: IToolBtn[];
    messageToolsStatus?: MessageToolsStatus; // 工具按钮状态  disabled 禁用 hidden 隐藏
    messageToolsTippyOptions?: MessageToolsProps['tippyOptions'];
    onAgentAction?: AgentActionCallback;
    onAgentFeedback?: AgentFeedbackCallback;
    // 点击分支会话的「从其他会话中继续」分隔线，业务方据 forkInfo 切回来源会话
    onForkSourceClick?: (forkInfo: MessageForkInfo, message: Message) => Promise<void> | void;
    onInterruptResume?: OnInterruptResume; // ag-ui human-in-the-loop 中断响应回调
    onUserAction?: UserActionCallback;
    /** 尚未采纳的输入单独显示，避免打断当前助手回复的分组、耗时和吸顶。 */
    pendingSteers?: SteerPendingItem[];
    renderMode?: RenderMode;
    steerRetryDisabled?: boolean;
    /** 反馈工具组：可传静态数组或按助手消息组解析，均按 id 合并内置工具。 */
    updateTools?: MessageToolsConfig;
    // 自定义用户消息工具组（copy/cite/edit/delete）；以内置列表为基底，按 id 覆盖同名项、追加新项
    userMessageTools?: IToolBtn[];
  } & {
    onUserInputConfirm?: (message: Message, content: UserMessage['content'], docSchema: TagSchema) => Promise<void>;
    onUserShortcutConfirm?: (message: Message, formModel: Record<string, unknown>) => Promise<void>;
  };

  /**
   * Agent 工具操作回调类型
   * @param tool - 工具按钮信息
   * @param messages - 当前消息组的消息列表（用于 cite 等需要消息内容的操作）
   */
  type AgentActionCallback = (tool: IToolBtn, messages: Message[]) => Promise<string[] | void> | string[] | void;

  /**
   * Agent 反馈回调类型
   * @param tool - 工具按钮信息（like/unlike）
   * @param messages - 当前消息组的消息列表
   * @param reasonList - 选择的反馈原因列表
   * @param otherReason - 其他原因（自定义输入）
   */
  type AgentFeedbackCallback = (tool: IToolBtn, messages: Message[], reasonList: string[], otherReason: string) => void;

  /**
   * User 工具操作回调类型
   * @param tool - 工具按钮信息
   * @param message - 当前用户消息（用于 delete 等需要消息信息的操作）
   */
  type UserActionCallback = (tool: IToolBtn, message: Message) => Promise<string[] | void> | string[] | void;

  const props = withDefaults(defineProps<MessageContainerProps>(), {
    enableSelection: false,
  });
  const resolvedFeatures = computed(() => resolveChatFeatures(props.features, props.renderMode));
  const messageActions = guardMessageActions(props, resolvedFeatures);
  // 选中的消息
  const selectedUserMessages = defineModel<Message[]>('selectedUserMessages', {
    required: false,
  });

  defineEmits<MessageContainerEmits>();

  defineSlots<{
    // 中断消息「已回答内容」回显的自定义 slot，透传给内部 MessageRender
    answeredQuestion: UserQuestionAnsweredCardSlots['answer'];
    // 代码块头部，透传给默认 MessageRender
    codeHeader: (props: { language: string; token: Token[] }) => null | undefined | VNode;
    // 自定义单条消息渲染（默认回退到内部 MessageRender）
    default: (props: MessageSlotProps) => unknown;
    group: (props: { group: MessageGroup }) => unknown;
  }>();

  /**
   * 单条消息的 DOM 标识：优先服务端消息 ID，流式渲染中尚未拿到 ID 时回退到前端 uid
   * @returns 两者都缺失时返回 undefined，此时不输出 data-message-id 属性
   */
  const resolveMessageDomId = (message: Message): string | undefined => {
    const domId = message.id || message.uid;
    return domId === undefined ? undefined : String(domId);
  };

  /**
   * AI 回答组的时间取组内最后一条带时间的消息，对应本轮回答完成时间
   * 组内 reasoning / activity 等子消息不单独展示时间，只在组级工具栏显示一次
   */
  const resolveGroupCreatedAt = (messages: Message[]): number | string | undefined => {
    for (let index = messages.length - 1; index >= 0; index--) {
      const createdAt = messages[index]?.createdAt;
      if (createdAt) {
        return createdAt;
      }
    }
    return undefined;
  };

  /** 助手组紧跟在对应的用户提问组之后，取前一组用户消息的 createdAt */
  const resolveRequestCreatedAt = (groupIndex: number): number | string | undefined => {
    const previousGroup = visibleMessageGroups.value[groupIndex - 1];
    return previousGroup?.type === MessageRole.User ? previousGroup.messages[0]?.createdAt : undefined;
  };

  const messageContainerRef = useTemplateRef<HTMLElement>('messageContainerRef');
  const messageContainerBottomRef = useTemplateRef<HTMLElement>('messageContainerBottomRef');

  const { autoScrollEnabled, jumpToBottom, toScrollBottom, debouncedShowScrollBottomBtn } = useContainerScrollProvider(
    messageContainerRef,
    messageContainerBottomRef,
  );

  /**
   * 定位器点击：只滚消息容器（不用 scrollIntoView，避免带动 window），
   * 并暂停自动贴底，生成中也不会被流式跟随拉回底部；回到底部后由滚动 provider 恢复
   */
  const handleMinimapLocate = (uid: string) => {
    const container = messageContainerRef.value;
    const target = findMessageGroupElement(container, uid);
    if (!container || !target) return;
    autoScrollEnabled.value = false;
    // 吸附中的提问组 offsetTop 会随吸附位置变化，改用所在轮次 wrapper（提问组总在轮次首位）
    const anchor = target.classList.contains('is-sticky') ? (target.parentElement ?? target) : target;
    container.scrollTo({ top: anchor.offsetTop, behavior: 'smooth' });
  };

  const visibleMessageGroups = computed(() => getVisibleMessageGroups(props.messageGroups, props.renderMode, props.messageStatus));
  const showSteers = computed(() => props.pendingSteers?.length && !props.enableSelection && props.renderMode !== RenderMode.Share);

  /** 按问答轮次切分：每个用户消息组开启新一轮，保留全局下标供生成态 / 请求时间等按序号判断 */
  const messageTurns = computed(() =>
    visibleMessageGroups.value.reduce<{ group: MessageGroup; groupIndex: number }[][]>((turns, group, groupIndex) => {
      if (group.type === MessageRole.User || turns.length === 0) {
        turns.push([]);
      }
      turns[turns.length - 1].push({ group, groupIndex });
      return turns;
    }, []),
  );

  /** 分享态与多选态需要完整浏览和勾选，不吸附 */
  const isStickyGroup = (group: MessageGroup) =>
    group.type === MessageRole.User && props.renderMode !== RenderMode.Share && !props.enableSelection;

  /** 分叉点分隔线只是提示，不参与勾选 */
  const hasSelectionCheckbox = (group: MessageGroup) =>
    props.enableSelection && group.type !== MessageRole.Loading && group.type !== MessageRole.Info;

  /** 正在贴顶吸附的提问组 uid；仅此时给气泡加阴影，正常流式位置不加 */
  const stuckGroupUids = shallowRef(new Set<string>());
  let stickyStuckRaf = 0;

  const isSameUidSet = (current: Set<string>, next: Set<string>) =>
    current.size === next.size && [...next].every(uid => current.has(uid));

  const updateStickyStuck = () => {
    const container = messageContainerRef.value;
    if (!container) {
      if (stuckGroupUids.value.size) stuckGroupUids.value = new Set();
      return;
    }
    const containerTop = container.getBoundingClientRect().top;
    const next = new Set<string>();
    for (const element of container.querySelectorAll<HTMLElement>('.message-group.is-sticky')) {
      const uid = element.dataset.messageGroupId;
      const turn = element.closest('.ai-message-turn');
      if (!uid || !(turn instanceof HTMLElement)) continue;
      const turnTop = turn.getBoundingClientRect().top;
      const rect = element.getBoundingClientRect();
      // 轮次顶已滚过容器顶（相对自然位置发生了上移），且提问组仍贴在顶上 → 正在吸附
      // 避免 scrollTop=0 时首条提问刚好贴顶却被误判为吸附
      if (turnTop < containerTop - 0.5 && rect.top <= containerTop + 1 && rect.bottom > containerTop + 1) {
        next.add(uid);
      }
    }
    if (!isSameUidSet(stuckGroupUids.value, next)) {
      stuckGroupUids.value = next;
    }
  };

  const scheduleStickyStuckUpdate = () => {
    cancelAnimationFrame(stickyStuckRaf);
    stickyStuckRaf = requestAnimationFrame(updateStickyStuck);
  };

  defineExpose({
    getScrollElement: () => messageContainerRef.value,
    locate: handleMinimapLocate,
    visibleMessageGroups,
  });

  // 首屏与切换会话时容器都是全新挂载（scrollTop 为 0），先瞬时定位到底部，
  // 再在首帧布局后补一次，避免历史消息渲染过程中出现从顶部滚到底部的动画
  onMounted(() => {
    const container = messageContainerRef.value;
    container?.addEventListener('scroll', scheduleStickyStuckUpdate, { passive: true });
    if (!props.messageGroups?.length) return;
    jumpToBottom();
    requestAnimationFrame(() => {
      jumpToBottom();
      updateStickyStuck();
    });
  });

  watch(
    [messageTurns, () => props.renderMode, () => props.enableSelection],
    async () => {
      await nextTick();
      updateStickyStuck();
    },
    { flush: 'post' },
  );

  onScopeDispose(() => {
    cancelAnimationFrame(stickyStuckRaf);
    messageContainerRef.value?.removeEventListener('scroll', scheduleStickyStuckUpdate);
  });

  const { copy } = useClipboard();
  const allowAgentTool = (tool: IToolBtn) => isMessageToolEnabled(resolvedFeatures.value, 'assistant', tool);
  const messageTools = computed(() => mergeToolsById(CONST_MESSAGE_TOOLS, props.messageTools).filter(allowAgentTool));
  const resolveUpdateTools = computed<MessageToolsResolver>(() => {
    const config = props.updateTools;
    const merge = (tools?: IToolBtn[]): IToolBtn[] => mergeToolsById(CONST_UPDATE_TOOLS, tools).filter(allowAgentTool);
    if (typeof config === 'function') return messages => merge(config(messages));
    // 静态配置只需合并一次，所有消息组复用。
    const tools = merge(config);
    return () => tools;
  });
  // 「停止生成」按钮的显示条件；生成中时最后一组的过程状态栏显示「处理中」，其余各组都已结束
  const isGenerating = computed(
    () => props.renderMode !== RenderMode.Share && isMessageGenerating(props.messageStatus),
  );
  const handleMouseEnter = (group: MessageGroup) => {
    const lastMessage = group.messages?.at(-1);
    if (lastMessage?.role === MessageRole.Interrupt) {
      return;
    }
    group.isHover = true;
  };
  const handleMouseLeave = (group: MessageGroup, e: MouseEvent) => {
    const related = (e as MouseEvent & { toElement?: Element }).toElement ?? e.relatedTarget;
    if (related instanceof Element && related.classList.contains('ai-user-feedback')) {
      return;
    }
    group.isHover = false;
  };
  const handleCheckboxChange = (
    selectedGroup: { checked: boolean; messages: Message[]; type: MessageRole },
    checked: boolean,
  ) => {
    const isUserGroup = selectedGroup.type === MessageRole.User;
    props.messageGroups?.forEach((group, index) => {
      if (group === selectedGroup) {
        group.checked = checked;
        const relatedGroup = isUserGroup ? props.messageGroups.at(index + 1) : props.messageGroups.at(index - 1);
        if (relatedGroup) {
          relatedGroup.checked = checked;
        }
      }
    });
    selectedUserMessages.value = props.messageGroups
      ?.filter(group => group.checked)
      .map(group => group.messages)
      .flat();
  };

  /** 组内存在异步工具按钮 loading 时保持工具栏可见，避免鼠标移出后 loading 消失 */
  const loadingGroupUids = shallowRef(new Set<string>());

  const handleToolsLoadingChange = (uid: string, loading: boolean) => {
    const hasUid = loadingGroupUids.value.has(uid);
    if (loading === hasUid) return;
    const next = new Set(loadingGroupUids.value);
    if (loading) {
      next.add(uid);
    } else {
      next.delete(uid);
    }
    loadingGroupUids.value = next;
  };

  const handleAgentAction = (tool: IToolBtn, messages: Message[]) => {
    if (!allowAgentTool(tool)) return;
    if (tool.id === 'copy') {
      const markdownContent = messages
        .filter(message => message.role !== MessageRole.Reasoning && isMessageListItem(message))
        .map(message =>
          isGoalActivity(message)
            ? goalSummary(message.content)
            : typeof message.content === 'string'
              ? message.content
              : JSON.stringify(message.content || ''),
        )
        .join('\n');
      copy(markdownContent);
    }
    // 传递 messages 给外部回调，支持 cite 等需要消息内容的操作
    // 需要 return 以便 like/unlike 等操作能获取返回的原因列表，以及让 MessageTools 追踪异步 loading
    return props.onAgentAction?.(tool, messages);
  };
  /** 默认插槽与内部 MessageRender 共用同一份作用域，回调已绑定当前 message */
  const resolveMessageSlotProps = (message: Message): MessageSlotProps => ({
    message,
    features: resolvedFeatures.value,
    messageTools: props.userMessageTools,
    messageToolsStatus: props.messageToolsStatus,
    onAction: (tool: IToolBtn) => messageActions.onUserAction(tool, message),
    // 分享态是只读浏览；未接入回调时分隔线也不应呈现为可点击
    onForkSourceClick:
      props.renderMode === RenderMode.Share || !props.onForkSourceClick
        ? undefined
        : (forkInfo: MessageForkInfo) => props.onForkSourceClick?.(forkInfo, message),
    onInputConfirm: (content: UserMessage['content'], docSchema: TagSchema) =>
      messageActions.onUserInputConfirm(message, content, docSchema),
    onInterruptResume: props.onInterruptResume,
    onShortcutConfirm: (formModel: Record<string, unknown>) => messageActions.onUserShortcutConfirm(message, formModel),
    tippyOptions: props.messageToolsTippyOptions,
  });
</script>
<style lang="scss">
  .ai-message-container {
    position: relative;
    display: flex;
    flex: 1;
    flex-direction: column;
    width: 100%;
    max-width: 1000px;
    height: 100%;
    max-height: 100%;
    padding: 0 16px;
    margin: 0 auto;

    // 使用 CSS contain 限制重排范围
    // strict 包含 size, layout, paint（但不包括 size 因为我们需要自适应高度）
    contain: layout paint;
    overflow-y: auto;

    .ai-message-turn {
      width: 100%;
    }

    .message-group {
      display: flex;
      gap: 8px;
      width: 100%;
      padding: 8px 0;

      // 设计稿标注「对应消息之内吸附置顶」：回复超屏时提问停在可视区顶部，边界为所在轮次 wrapper；
      // 底色遮住滚过的回复内容，层级低于底部的停止生成 / 返回底部按钮
      &.is-sticky {
        position: sticky;
        top: 0;
        z-index: 1;
        background-color: var(--ai-message-sticky-bg, #fff);
      }

      // 仅真正贴顶吸附时给提问气泡投影（正常流式位置不加）
      // Drop shadow：X 0 / Y 2 / Blur 6 / Spread 0 / #C6D0E0
      &.is-sticky.is-stuck .ai-user-message-content {
        box-shadow: 0 2px 6px 0 #c6d0e0;
      }

      &-enabled-selection {
        .ai-user-message-tools {
          display: none !important;
        }
      }

      &-checkbox {
        flex: 0 0 16px;

        // 兄弟节点 .message-group-messages 未参与基线对齐组，baseline 会退化为贴组顶部，
        // 错位程度随首个内容结构变化。改为顶部对齐 + 定量补偿，使勾选框在首行行高内垂直居中
        align-self: flex-start;
        height: 16px;
        margin-top: calc((var(--ai-line-height, 20px) - 16px) / 2);
        margin-right: auto;

        // 用户消息是带 8px 纵向内边距的气泡，需再下移一个内边距才能对齐气泡内首行文字
        &.is-user-group {
          margin-top: calc((var(--ai-line-height, 20px) - 16px) / 2 + 8px);
        }
      }

      &-messages {
        display: flex;
        flex-direction: column;
        gap: 12px;
        width: 100%;
        margin-left: auto;

        // contain: content;
      }
    }

    // 仅作为单条消息的 DOM 定位锚点，沿用父级的列向弹性布局，不改变原有排版
    .ai-message-item {
      display: flex;
      flex-direction: column;
      min-width: 0;
    }

    .message-container-bottom {
      display: flex;
      flex: 0 0 2px;
      width: 100%;
      height: 2px;
      min-height: 2%;
      max-height: 2px;
      background-color: transparent;
    }

    .ai-message-fixed-bottom {
      position: sticky;
      right: 0;
      bottom: 12px;
      left: 0;
      z-index: 10;
      display: flex;
      gap: 8px;
      align-items: center;
      justify-content: center;
      width: 100%;
      margin-top: auto;

      .ai-close-circle-icon {
        color: #ea3636;
      }

      .ai-arrow-down-icon {
        color: #979ba5;
      }
    }
  }
</style>
