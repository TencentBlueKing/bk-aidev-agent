<template>
  <div
    class="ai-message-process"
    :class="{ 'is-enabled': enabled }"
  >
    <MessageProcessHeader
      v-if="enabled && enableMessageCollapse"
      :collapsible="collapsible"
      :end-at="bounds.endAt"
      :expanded="collapsible && expanded"
      :label="label"
      :loading="generating"
      :start-at="bounds.startAt"
      @toggle="handleToggle"
    />
    <template
      v-for="message in visibleMessages"
      :key="message.uid || message.id"
    >
      <slot
        :message="message"
        name="message"
      />
    </template>
  </div>
</template>
<script setup lang="ts">
  import { computed, shallowRef, watch } from 'vue';

  import { isGoalActivity, isGoalMessage, isMessageListItem } from '../../../composables/goal/goal-message';
  import { hasPendingMessageInterrupt } from '../../../composables/use-message-group';
  import { t } from '../../../lang/lang';
  import { goalStatusLabel } from '../../goal/goal-display';
  import MessageProcessHeader from './message-process-header.vue';
  import { resolveProcessCollapseIndex, resolveProcessLabelKey } from './message-process-status';
  import { resolveLatestCreatedAt, toTimestamp } from './resolve-process-elapsed';

  import type { GoalMessage, Message } from '../../../ag-ui/types';

  const props = withDefaults(
    defineProps<{
      enabled?: boolean;
      enableMessageCollapse?: boolean;
      /** 本轮是否仍在生成，由容器按「停止生成」按钮的同一判断传入 */
      generating?: boolean;
      messages: Message[];
      /** 本轮对应用户提问的 createdAt，作为耗时起点 */
      requestCreatedAt?: number | string;
    }>(),
    {
      enableMessageCollapse: true,
      enabled: false,
      generating: false,
    },
  );

  defineSlots<{
    message: (props: { message: Message }) => unknown;
  }>();

  const expanded = shallowRef(false);
  // 目标快照可和助手回复交错到达。只过滤渲染列表，保留原始消息供输入区读取。
  const listMessages = computed(() => props.messages.filter(isMessageListItem));
  const collapseIndex = computed(() => resolveProcessCollapseIndex(listMessages.value, props.generating));
  const collapsible = computed(() => props.enableMessageCollapse && collapseIndex.value > 0);
  const label = computed(() => {
    const replies = listMessages.value.filter(m => !isGoalActivity(m));
    const key = resolveProcessLabelKey(replies, props.generating);
    // 仅补充本轮显式目标的状态。问询消息已完整送达、助手停止输出都不代表目标已结束。
    if (key === '已完成' || key === '已停止') {
      const goal = props.messages.findLast((m): m is GoalMessage => isGoalMessage(m) && !!m.content.goal_content);
      if (goal?.content.goal_status === 'paused') {
        return goalStatusLabel(hasPendingMessageInterrupt(replies) ? 'waiting' : 'paused');
      }
      if (goal?.content.goal_status === 'failed') return goalStatusLabel('failed');
    }
    return t(key);
  });
  // 生成中不算耗时；终态从用户提问算到组内最晚的 createdAt，缺任一端则不显示
  const bounds = computed(() => {
    if (props.generating) {
      return { startAt: undefined, endAt: undefined };
    }
    return {
      startAt: toTimestamp(props.requestCreatedAt),
      endAt: resolveLatestCreatedAt(listMessages.value),
    };
  });

  // 从最后一条 assistant 或更早的流程 / 第三方审批开始保留，只折叠此前的过程
  const visibleMessages = computed(() => {
    if (!props.enabled || !collapsible.value || expanded.value) {
      return listMessages.value;
    }
    return listMessages.value.slice(collapseIndex.value);
  });

  // 再次进入可折叠状态时收回过程，例如本轮中途展开后又继续生成
  watch(collapsible, value => {
    if (value) {
      expanded.value = false;
    }
  });

  const handleToggle = () => {
    if (!collapsible.value) {
      return;
    }
    expanded.value = !expanded.value;
  };
</script>
<style lang="scss">
  .ai-message-process {
    display: contents;

    &.is-enabled {
      display: flex;
      flex-direction: column;
      gap: 8px;
      width: 100%;
      min-width: 0;
    }
  }
</style>
