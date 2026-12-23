<template>
  <LoadingMessage
    :auto-scroll="false"
    :stop-loading="!running"
    role="status"
  >
    <span v-if="text" class="ai-run-initialization-text">{{ text }}</span>
  </LoadingMessage>
</template>
<script setup lang="ts">
  import { computed } from 'vue';

  import { MessageStatus } from '../../../ag-ui/types/constants';
  import { t } from '../../../lang/lang';
  import LoadingMessage from '../loading-message/loading-message.vue';

  import type { RunInitializationMessageContent } from '../../../ag-ui/types/contents';

  defineOptions({ inheritAttrs: false });
  const props = defineProps<{
    content?: RunInitializationMessageContent;
    status?: MessageStatus;
  }>();

  const running = computed(() =>
    props.content?.status === 'started' &&
    (!props.status || props.status === MessageStatus.Streaming || props.status === MessageStatus.Pending),
  );
  const text = computed(() => {
    const { content, status } = props;
    // RUN_FINISHED 和用户停止可能只更新外层状态，不能继续显示「正在启动」。
    if (status === MessageStatus.Stop) return t('已停止');
    const message = content?.message;
    if ((running.value || content?.status !== 'started') && typeof message === 'string' && message.trim()) {
      return message;
    }
    if (running.value) return '';
    return status === MessageStatus.Error || content?.status === 'failed' ? t('失败') : t('已完成');
  });
</script>
<style lang="scss">
  .ai-run-initialization-text {
    min-width: 0;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
  }
</style>
