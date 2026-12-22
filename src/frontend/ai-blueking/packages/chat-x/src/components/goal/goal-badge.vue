<template>
  <span class="ai-goal-badge"><GoalIcon />{{ t('目标') }}</span>
</template>
<script setup lang="ts">
  import { GoalIcon } from '../../icons/menu-item';
  import { t } from '../../lang/lang';
</script>
<style lang="scss">
  .ai-goal-badge {
    display: inline-flex;
    gap: 4px;
    align-items: center;
    font-size: var(--ai-font-size, 12px);
    line-height: var(--ai-line-height, 20px);
    color: #979ba5;

    .ai-goal-icon {
      font-size: 16px;
    }
  }
</style>
