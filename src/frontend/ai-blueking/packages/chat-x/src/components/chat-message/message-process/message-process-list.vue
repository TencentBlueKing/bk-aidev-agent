<template>
  <div
    class="ai-message-process"
    :class="{ 'is-enabled': enabled }"
  >
    <MessageProcessHeader
      v-if="enabled && features?.messageCollapse !== false"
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
  import { computed, provide, shallowRef, toRef, watch } from 'vue';

  import { t } from '../../../lang/lang';
  import MessageProcessHeader from './message-process-header.vue';
  import {
    MESSAGE_GROUP_GENERATING_TOKEN,
    resolveProcessCollapseIndex,
    resolveProcessLabelKey,
  } from './message-process-status';
  import { resolveLatestCreatedAt, toTimestamp } from './resolve-process-elapsed';

  import type { Message } from '../../../ag-ui/types';

  const props = withDefaults(
    defineProps<{
      enabled?: boolean;
      features?: { messageCollapse?: boolean };
      /** 本轮是否仍在生成，由容器按「停止生成」按钮的同一判断传入 */
      generating?: boolean;
      messages: Message[];
      /** 本轮对应用户提问的 createdAt，作为耗时起点 */
      requestCreatedAt?: number | string;
    }>(),
    {
      enabled: false,
      generating: false,
    },
  );

  defineSlots<{
    message: (props: { message: Message }) => unknown;
  }>();

  // 默认渲染和自定义消息插槽共享本组生成状态，无需改写单条消息的协议状态。
  provide(MESSAGE_GROUP_GENERATING_TOKEN, toRef(props, 'generating'));

  const expanded = shallowRef(false);
  const collapseIndex = computed(() => resolveProcessCollapseIndex(props.messages, props.generating));
  const collapsible = computed(() => props.features?.messageCollapse !== false && collapseIndex.value > 0);
  const label = computed(() => t(resolveProcessLabelKey(props.messages, props.generating)));
  // 生成中不算耗时；终态从用户提问算到组内最晚的 createdAt，缺任一端则不显示
  const bounds = computed(() => {
    if (props.generating) {
      return { startAt: undefined, endAt: undefined };
    }
    return {
      startAt: toTimestamp(props.requestCreatedAt),
      endAt: resolveLatestCreatedAt(props.messages),
    };
  });

  // 从最后一条 assistant 或更早的流程 / 第三方审批开始保留，只折叠此前的过程
  const visibleMessages = computed(() => {
    if (!props.enabled || !collapsible.value || expanded.value) {
      return props.messages;
    }
    return props.messages.slice(collapseIndex.value);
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
