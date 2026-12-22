<template>
  <div
    class="ai-goal-planning"
    role="status"
  >
    <AiLoading
      aria-hidden="true"
      :size="32"
    />
    <span
      ><slot>{{ t('正在规划下一步') }}</slot></span
    >
  </div>
</template>
<script setup lang="ts">
  import { t } from '../../lang/lang';
  import AiLoading from '../ai-loading/ai-loading.vue';
</script>
<style lang="scss">
  @use '../../styles/variables.scss' as variables;

  .ai-goal-planning {
    display: flex;
    gap: 8px;
    align-items: center;
    padding: 8px 0;
    font-size: var(--ai-font-size, 12px);
    line-height: var(--ai-line-height, 20px);
    color: variables.$color-text;

    .ai-loading {
      flex-shrink: 0;
    }

    /* 32px 的图标位内，动画图形实际占 26px。 */
    .ai-loading-ring,
    .ai-loading-star {
      inset: 3px;
    }
  }
</style>
