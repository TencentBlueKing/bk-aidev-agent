<template>
  <div class="ai-loading-message">
    <AiLoading :size="18" :stop-loading="stopLoading" />
    <slot>
      {{ t('请求中...') }}
    </slot>
  </div>
</template>
<script setup lang="ts">
  import { onMounted } from 'vue';

  import { useContainerScrollConsumer } from '../../../composables';
  import { t } from '../../../lang/lang';
  import AiLoading from '../../ai-loading/ai-loading.vue';

  const props = withDefaults(defineProps<{
    autoScroll?: boolean;
    stopLoading?: boolean;
  }>(), {
    autoScroll: true,
    stopLoading: false,
  });
  const containerScrollConsumer = useContainerScrollConsumer();

  // 仅新提问的占位恢复自动跟随。同一轮内切换为初始化进度时，保留用户手动上滑的位置。
  onMounted(() => {
    if (props.autoScroll) containerScrollConsumer?.value?.jumpToBottom?.();
  });
</script>
<style lang="scss">
  .ai-loading-message {
    display: flex;
    gap: 8px;
    align-items: center;
    font-size: var(--ai-font-size, 12px);
  }
</style>
