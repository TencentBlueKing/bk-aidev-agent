<template>
  <iframe
    v-if="previewUrl"
    class="ai-artifact-url-iframe-preview"
    referrerpolicy="no-referrer"
    sandbox="allow-scripts"
    :src="previewUrl"
  />
</template>
<script setup lang="ts">
  import { computed } from 'vue';

  import { resolvePreviewUrl } from '../preview-security';

  const props = defineProps<{ url: string }>();
  const previewUrl = computed(() => resolvePreviewUrl(props.url));
</script>
<style lang="scss">
  .ai-artifact-url-iframe-preview {
    width: 100%;
    height: 100%;
    border: none;
  }
</style>
