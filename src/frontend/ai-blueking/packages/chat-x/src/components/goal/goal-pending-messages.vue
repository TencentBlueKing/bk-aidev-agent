<template>
  <div
    aria-live="polite"
    class="ai-goal-pending"
  >
    <div
      v-for="item in items"
      :key="item.messageId"
      class="ai-goal-pending-message"
    >
      <GoalBadge v-if="item.property?.goal_mode === true" />
      <div class="ai-goal-pending-bubble">
        <span
          v-if="!item.retry"
          :aria-label="t('处理中')"
          class="ai-goal-pending-spinner"
          role="status"
        />
        <span>{{ label(item) }}</span>
        <template v-if="item.retry">
          <span class="ai-goal-pending-failed">{{ t('发送失败') }}</span>
          <button
            :disabled="disabled"
            type="button"
            @click="item.retry()"
          >
            {{ t('重试') }}
          </button>
        </template>
      </div>
    </div>
  </div>
</template>
<script setup lang="ts">
  import { MessageContentType } from '../../ag-ui/types';
  import { t } from '../../lang/lang';
  import GoalBadge from './goal-badge.vue';

  import type { SteerPendingItem } from '../chat-input/steer-pending-list';

  defineProps<{ disabled?: boolean; items: SteerPendingItem[] }>();
  const label = ({ content }: SteerPendingItem) =>
    typeof content === 'string'
      ? content
      : content
          .map(part => (part.type === MessageContentType.Text ? part.text : part.filename))
          .filter(Boolean)
          .join(' ');
</script>
<style lang="scss">
  .ai-goal-pending {
    display: flex;
    flex-direction: column;
    gap: 8px;
    align-items: flex-end;
    width: 100%;
    padding: 8px 0;
    font-size: var(--ai-font-size, 12px);
    line-height: var(--ai-line-height, 20px);

    &-message {
      display: flex;
      flex-direction: column;
      gap: 6px;
      align-items: flex-end;
      max-width: 100%;
    }

    &-bubble {
      display: flex;
      gap: 6px;
      align-items: center;
      max-width: 100%;
      padding: 8px;
      color: #4d4f56;
      overflow-wrap: anywhere;
      white-space: pre-wrap;
      background: #e1ecff;
      border-radius: 4px;
    }

    &-spinner {
      flex: none;
      width: 11px;
      height: 11px;
      border: 1px solid #3a84ff;
      border-left-color: transparent;
      border-radius: 50%;
      animation: ai-goal-spin 1s linear infinite;
    }

    &-failed {
      color: #ea3636;
      white-space: nowrap;
    }

    button {
      color: #3a84ff;
      white-space: nowrap;
      cursor: pointer;
      background: none;
      border: 0;
    }
  }
</style>
