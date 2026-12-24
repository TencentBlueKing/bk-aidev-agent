<template>
  <span class="ai-goal-tag">
    <GoalIcon />{{ t('目标') }}
    <button
      :aria-label="t('关闭目标模式')"
      :disabled="disabled"
      :title="t('关闭目标模式')"
      type="button"
      @click.stop="$emit('close')"
    >
      <CloseIcon />
    </button>
  </span>
</template>
<script setup lang="ts">
  import { GoalIcon } from '../../icons/menu-item';
  import { CloseIcon } from '../../icons/shortcuts';
  import { t } from '../../lang/lang';

  defineProps<{ disabled?: boolean }>();
  defineEmits<{ close: [] }>();
</script>
<style lang="scss">
  .ai-goal-tag {
    display: inline-flex;
    flex: none;
    gap: 6px;
    align-items: center;
    height: 32px;
    padding: 0 8px;
    font-size: var(--ai-font-size, 12px);
    color: #3a84ff;
    white-space: nowrap;
    background: #e1ecff;
    border-radius: 8px;

    .ai-goal-icon {
      font-size: 16px;
    }

    button {
      display: inline-flex;
      padding: 4px;
      margin: -4px;
      font-size: 12px;
      color: inherit;
      cursor: pointer;
      background: transparent;
      border: 0;

      &:hover {
        color: #1768ef;
      }

      &:disabled {
        cursor: not-allowed;
        opacity: 0.55;
      }
    }
  }
</style>
