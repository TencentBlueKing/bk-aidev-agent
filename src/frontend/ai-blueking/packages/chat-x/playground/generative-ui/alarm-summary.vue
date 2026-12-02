<template>
  <dl class="alarm-summary">
    <dt>服务</dt>
    <dd>{{ service }}</dd>
    <dt>{{ metric }}</dt>
    <dd>{{ observed }}</dd>
    <dt>告警阈值</dt>
    <dd>{{ threshold }}</dd>
  </dl>
</template>
<script setup lang="ts">
  defineProps<{ metric: string; observed: string; service: string; threshold: string }>();
</script>
<style scoped>
  .alarm-summary {
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: 6px 18px;
  }

  dt {
    color: #63656e;
  }

  dd {
    margin: 0;
  }
</style>
