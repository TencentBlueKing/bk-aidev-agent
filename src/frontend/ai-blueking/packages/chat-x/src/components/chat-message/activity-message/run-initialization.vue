<template>
  <LoadingMessage
    :auto-scroll="false"
    role="status"
    :stop-loading="!running"
  >
    <span
      v-if="text"
      class="ai-run-initialization-text"
      >{{ text }}</span
    >
  </LoadingMessage>
</template>
<script setup lang="ts">
  import { computed, inject } from 'vue';

  import { MessageStatus } from '../../../ag-ui/types/constants';
  import { t } from '../../../lang/lang';
  import LoadingMessage from '../loading-message/loading-message.vue';
  import { MESSAGE_GROUP_GENERATING_TOKEN } from '../message-process/message-process-status';

  import type { RunInitializationMessageContent } from '../../../ag-ui/types/contents';

  defineOptions({ inheritAttrs: false });
  const props = defineProps<{
    content?: RunInitializationMessageContent;
    status?: MessageStatus;
  }>();

  const groupGenerating = inject(MESSAGE_GROUP_GENERATING_TOKEN, undefined);
  const running = computed(() => {
    const { content, status } = props;
    // 初始化成功只结束当前操作。首条响应会替换加载组，无正文结束时由本组生成状态收尾。
    if (content?.status === 'succeeded') {
      return status === MessageStatus.Complete && groupGenerating?.value === true;
    }
    return (
      content?.status === 'started' &&
      (!status || status === MessageStatus.Streaming || status === MessageStatus.Pending)
    );
  });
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
