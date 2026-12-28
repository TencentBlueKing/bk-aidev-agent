<template>
  <iframe
    class="ai-artifact-html-preview"
    referrerpolicy="no-referrer"
    sandbox="allow-scripts"
    :srcdoc="buildHtmlPreviewDocument(content)"
  />
</template>
<script setup lang="ts">
  import { buildHtmlPreviewDocument } from '../preview-security';

  defineProps<{ content: string }>();
</script>
<style lang="scss">
  .ai-artifact-html-preview {
    width: 100%;
    height: 100%;
    border: none;
  }
</style>
