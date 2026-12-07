<template>
  <div class="nimbus-size-position-view">
    <div class="view-header">
      <h2>悬浮球大小与位置</h2>
      <p class="view-desc">
        演示 <code>nimbusSize</code> / <code>nimbusPosition</code> 的响应式更新：预设档位或像素直径、视口边缘定位（px /
        %），以及非法值回退、竖向拖拽与贴边最小化。悬浮球挂在 <code>body</code> 上，相对整个视口，不随 playground
        内容区滚动。
      </p>
    </div>

    <div class="control-bar">
      <div class="control-row">
        <span class="control-label">nimbusSize</span>
        <div class="chip-group">
          <button
            v-for="option in sizeOptions"
            :key="option.id"
            class="chip"
            :class="{ active: currentSizeId === option.id }"
            type="button"
            @click="currentSizeId = option.id"
          >
            {{ option.label }}
            <span class="chip-desc">{{ option.desc }}</span>
          </button>
        </div>
      </div>

      <div class="control-row">
        <span class="control-label">nimbusPosition</span>
        <div class="chip-group">
          <button
            v-for="option in positionOptions"
            :key="option.id"
            class="chip"
            :class="{ active: currentPositionId === option.id }"
            type="button"
            @click="selectPosition(option.id)"
          >
            {{ option.label }}
            <span class="chip-desc">{{ option.desc }}</span>
          </button>
        </div>
      </div>

      <div class="control-meta">
        <div class="meta-item">
          <span class="meta-label">当前 props</span>
          <code class="meta-code">{{ currentPropsText }}</code>
        </div>
        <p class="meta-hint">
          只支持竖向拖拽；最小化按展开态水平中心自动贴左或右。改 <code>nimbusPosition</code> 会重置竖向拖拽偏移。
        </p>
      </div>
    </div>

    <section class="code-section">
      <h3 class="section-title">参考代码</h3>
      <pre class="code-sample">{{ sampleCode }}</pre>
    </section>

    <AIBlueking
      :enable-popup="false"
      :nimbus-size="nimbusSize"
      :nimbus-position="nimbusPosition"
      :url="apiUrl"
      @close="handleClose"
      @show="handleShow"
    />
  </div>
</template>

<script setup lang="ts">
  import { computed, ref } from 'vue';

  import AIBlueking from '@blueking/ai-blueking';
  import type { NimbusPosition, NimbusSize } from '@blueking/ai-blueking';

  const apiUrl = import.meta.env.VITE_API_URL || '';

  interface SizeOption {
    desc: string;
    id: string;
    label: string;
    value: NimbusSize;
  }

  interface PositionOption {
    desc: string;
    id: string;
    label: string;
    value: NimbusPosition | undefined;
  }

  const sizeOptions: SizeOption[] = [
    { id: 'small', label: 'small', desc: '40px', value: 'small' },
    { id: 'normal', label: 'normal', desc: '48px', value: 'normal' },
    { id: 'large', label: 'large', desc: '56px', value: 'large' },
    { id: '36', label: '36px', desc: '自定义直径', value: 36 },
    { id: '80', label: '80px', desc: '自定义直径', value: 80 },
    { id: '120', label: '120px', desc: '上限', value: 120 },
    { id: '200', label: '200px', desc: '钳制到 120', value: 200 },
    { id: 'invalid', label: '0', desc: '回退 normal', value: 0 },
  ];

  const positionOptions: PositionOption[] = [
    { id: 'default', label: '默认右下', desc: 'right: 16 · bottom: 40', value: undefined },
    { id: 'left-top', label: '左上', desc: 'left: 16 · top: 80', value: { left: 16, top: 80 } },
    { id: 'left-bottom-percent', label: '左下 10%', desc: "left: 24 · bottom: '10%'", value: { left: 24, bottom: '10%' } },
    {
      id: 'right-top-percent',
      label: '右上 12%',
      desc: "right: '24px' · top: '12%'",
      value: { right: '24px', top: '12%' },
    },
    {
      id: 'left-wins',
      label: 'left 优先',
      desc: '同时传 left / right',
      value: { left: 32, right: 200, top: 120 },
    },
    {
      id: 'top-wins',
      label: 'top 优先',
      desc: '同时传 top / bottom',
      value: { right: 16, top: 40, bottom: 200 },
    },
  ];

  const currentSizeId = ref('normal');
  const currentPositionId = ref('default');
  const nimbusPosition = ref<NimbusPosition | undefined>(undefined);

  const nimbusSize = computed<NimbusSize>(() => {
    return sizeOptions.find(option => option.id === currentSizeId.value)?.value ?? 'normal';
  });

  const currentPropsText = computed(() => {
    return JSON.stringify(
      {
        nimbusSize: nimbusSize.value,
        nimbusPosition: nimbusPosition.value ?? null,
      },
      null,
      0,
    );
  });

  const sampleCode = computed(() => {
    const sizeLiteral =
      typeof nimbusSize.value === 'number' ? String(nimbusSize.value) : `'${nimbusSize.value}'`;
    const positionLiteral = nimbusPosition.value
      ? JSON.stringify(nimbusPosition.value).replace(/"([^"]+)":/g, '$1:')
      : undefined;
    const positionAttr = positionLiteral ? `\n  :nimbus-position="${positionLiteral}"` : '';
    return `<AIBlueking
  :url="apiUrl"
  :nimbus-size="${sizeLiteral}"${positionAttr}
/>`;
  });

  const selectPosition = (id: string): void => {
    const option = positionOptions.find(item => item.id === id);
    currentPositionId.value = id;
    nimbusPosition.value = option?.value ? { ...option.value } : undefined;
  };

  const handleShow = () => {
    console.log('[NimbusSizePosition] AIBlueking shown');
  };

  const handleClose = () => {
    console.log('[NimbusSizePosition] AIBlueking closed');
  };
</script>

<style scoped>
  .view-header {
    margin-bottom: 24px;
  }

  .view-header h2 {
    margin: 0 0 8px;
    font-size: 20px;
    font-weight: 600;
    color: #313238;
  }

  .view-desc {
    margin: 0;
    font-size: 13px;
    line-height: 1.6;
    color: #979ba5;
  }

  .view-desc code {
    padding: 0 4px;
    font-family: Menlo, Monaco, Consolas, monospace;
    color: #63656e;
    background: #f0f1f5;
    border-radius: 2px;
  }

  .control-bar {
    display: flex;
    flex-direction: column;
    gap: 16px;
    padding: 16px 20px;
    margin-bottom: 20px;
    background: #fff;
    border: 1px solid #dcdee5;
    border-radius: 6px;
  }

  .control-row {
    display: flex;
    gap: 12px;
    align-items: flex-start;
  }

  .control-label {
    flex-shrink: 0;
    width: 120px;
    padding-top: 6px;
    font-size: 13px;
    font-weight: 600;
    color: #313238;
  }

  .chip-group {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }

  .chip {
    display: inline-flex;
    flex-direction: column;
    gap: 2px;
    align-items: flex-start;
    padding: 6px 12px;
    font-size: 13px;
    color: #313238;
    cursor: pointer;
    background: #f5f7fa;
    border: 1px solid transparent;
    border-radius: 4px;
    transition: all 0.15s;
  }

  .chip:hover {
    background: #f0f5ff;
  }

  .chip.active {
    color: #3a84ff;
    background: #e1ecff;
    border-color: #a3c5fd;
  }

  .chip-desc {
    font-size: 11px;
    color: #979ba5;
  }

  .chip.active .chip-desc {
    color: #699df4;
  }

  .control-meta {
    padding-top: 4px;
    border-top: 1px dashed #dcdee5;
  }

  .meta-item {
    display: flex;
    gap: 8px;
    align-items: flex-start;
  }

  .meta-label {
    flex-shrink: 0;
    padding-top: 2px;
    font-size: 12px;
    font-weight: 600;
    color: #63656e;
  }

  .meta-code {
    padding: 2px 6px;
    font-family: Menlo, Monaco, Consolas, monospace;
    font-size: 12px;
    line-height: 1.6;
    color: #313238;
    word-break: break-all;
    background: #f5f7fa;
    border-radius: 4px;
  }

  .meta-hint {
    margin: 8px 0 0;
    font-size: 12px;
    line-height: 1.6;
    color: #979ba5;
  }

  .meta-hint code {
    padding: 0 4px;
    font-family: Menlo, Monaco, Consolas, monospace;
    background: #f0f1f5;
    border-radius: 2px;
  }

  .code-section {
    margin-bottom: 20px;
  }

  .section-title {
    margin: 0 0 8px;
    font-size: 14px;
    font-weight: 600;
    color: #313238;
  }

  .code-sample {
    padding: 12px 16px;
    overflow-x: auto;
    font-family: Menlo, Monaco, Consolas, monospace;
    font-size: 12px;
    line-height: 1.6;
    color: #313238;
    background: #fff;
    border: 1px solid #dcdee5;
    border-radius: 6px;
  }
</style>
