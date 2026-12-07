<template>
  <vue-draggable-resizable
    :key="layoutRevision"
    :active="!isPanelShow"
    axis="y"
    :draggable="true"
    :h="nimbusDimensions.container"
    :parent="true"
    :prevent-deactivation="true"
    :resizable="false"
    :w="nimbusDimensions.container"
    :x="nimbusLeft"
    :y="nimbusTop"
    @drag-stop="handleDragStop"
    @dragging="handleDragging"
  >
    <div
      ref="nimbusContainerRef"
      class="nimbus-hit-area"
      :class="{
        'is-minimize': renderedMinimize,
        'dock-left': dockSide === 'left',
        'dock-right': dockSide === 'right',
      }"
      @click="handleClick"
      @mousedown="handleMouseDown"
      @mouseenter="handleMouseEnter"
      @mouseleave="handleMouseLeave"
      @mouseup="handleMouseUp"
      @touchcancel="handleDragCancel"
      @touchstart.passive="handleMouseDown"
    >
      <div
        class="nimbus-container"
        :class="{
          'is-minimize': renderedMinimize,
          'dock-left': dockSide === 'left',
          'dock-right': dockSide === 'right',
        }"
      >
        <div class="nimbus-bkai-wrapper">
          <img
            :width="nimbusDimensions.img"
            :height="nimbusDimensions.img"
            :src="avatar"
            alt="nimbus"
          />
        </div>
        <i
          ref="minimizeButtonRef"
          class="nimbus-mini bkai-icon"
          :class="renderedMinimize ? 'bkai-yinyong' : 'bkai-minus-line'"
          @click.stop="handleMinimize"
        ></i>
      </div>
    </div>
  </vue-draggable-resizable>
</template>

<script setup lang="ts">
  import { ref, onMounted, watch, computed, nextTick, onBeforeUnmount } from 'vue';
  import VueDraggableResizable from 'vue-draggable-resizable';

  import avatar from '../assets/images/avatar.png';
  import { useNimbus } from '../composables/use-nimbus';
  import { useTooltip } from '../composables/use-tippy';
  import { t } from '../lang';
  import { getTogglePanelShortcut } from '../utils';

  import type { NimbusPosition, NimbusSize } from '../types';

  defineOptions({
    name: 'NimbusButton',
  });

  const props = withDefaults(
    defineProps<{
      isPanelShow: boolean;
      isMinimize: boolean;
      position?: NimbusPosition;
      size?: NimbusSize;
    }>(),
    {
      size: 'normal',
      position: undefined,
    }
  );

  const emit = defineEmits<{
    (e: 'click'): void;
    (e: 'minimize', value: boolean): void;
    (e: 'update:isMinimize', value: boolean): void;
  }>();

  const nimbusContainerRef = ref<HTMLElement | null>(null);
  const minimizeButtonRef = ref<HTMLElement | null>(null);

  const {
    dimensions: nimbusDimensions,
    dockSide,
    layoutRevision,
    nimbusLeft,
    nimbusTop,
    isMinimize,
    renderedMinimize,
    handleClick,
    handleDragCancel,
    handleMinimize,
    handleDragging,
    handleDragStop,
    handleMouseEnter,
    handleMouseLeave,
    handleMouseDown,
    handleMouseUp,
  } = useNimbus({
    emit,
    size: () => props.size,
    position: () => props.position,
    defaultMinimize: props.isMinimize,
    isMinimize: () => props.isMinimize,
  });

  // 向父组件通知状态变化
  watch(isMinimize, newValue => {
    emit('update:isMinimize', newValue);
  });

  const minimizeTooltip = computed(() =>
    renderedMinimize.value ? t('恢复默认大小') : t('最小化，将缩成锚点')
  );

  const shortcutTooltipPlacement = computed(() => (dockSide.value === 'left' ? 'right' : 'left'));

  // 使用 tippy 工具提示
  const { createTooltip, destroyAll } = useTooltip({
    theme: 'ai-blueking',
    delay: [0, 0],
  });

  // 监听窗口大小变化
  const handleResize = () => {
    nextTick(() => {
      initTooltips();
    });
  };

  // 初始化工具提示
  const initTooltips = () => {
    destroyAll();
    if (nimbusContainerRef.value && !renderedMinimize.value) {
      createTooltip(nimbusContainerRef.value, getTogglePanelShortcut(), {
        placement: shortcutTooltipPlacement.value,
      });
    }

    if (minimizeButtonRef.value) {
      createTooltip(minimizeButtonRef.value, minimizeTooltip.value, {
        placement: 'top',
      });
    }
  };

  watch(
    [renderedMinimize, dockSide, layoutRevision],
    () => {
      nextTick(() => {
        initTooltips();
      });
    }
  );

  onMounted(() => {
    nextTick(() => {
      initTooltips();
    });
    if (typeof window !== 'undefined') {
      window.addEventListener('resize', handleResize);
    }
  });

  onBeforeUnmount(() => {
    if (typeof window !== 'undefined') {
      window.removeEventListener('resize', handleResize);
    }
  });
</script>

<style lang="scss">
  // 覆盖 vue-draggable-resizable 的默认虚线边框样式（全局样式）
  .vdr {
    border: none !important;

    &.active {
      border: none !important;
    }
  }
</style>

<style scoped lang="scss">
  .nimbus-hit-area {
    --nimbus-minimize-offset: v-bind('`${nimbusDimensions.minimizeOffset}px`');

    position: relative;
    width: v-bind('`${nimbusDimensions.container}px`');
    height: v-bind('`${nimbusDimensions.container}px`');
    pointer-events: auto;
    cursor: pointer;

    .nimbus-container {
      position: relative;
      display: flex;
      align-items: center;
      justify-content: center;
      width: 100%;
      height: 100%;
      background: #fff;
      border-radius: 50%;
      box-shadow: 0 0 4px 0 #1919291f;
      outline: none;
      transition: all 0.3s cubic-bezier(0.4, 0, 0.2, 1);
      transform: translateX(0);

      &:focus,
      &:focus-visible {
        outline: none;
      }

      .nimbus-bkai-wrapper {
        display: flex;
        align-items: center;
        justify-content: center;
        width: v-bind('`${nimbusDimensions.wrapper}px`');
        height: v-bind('`${nimbusDimensions.wrapper}px`');
        background: #f0f5ff;
        border-radius: 50%;
        transition: all 0.3s cubic-bezier(0.4, 0, 0.2, 1);
      }

      .nimbus-mini {
        position: absolute;
        top: 0;
        right: v-bind('`${nimbusDimensions.mini.offset}px`');
        display: flex;
        align-items: center;
        justify-content: center;
        width: v-bind('`${nimbusDimensions.mini.size}px`');
        height: v-bind('`${nimbusDimensions.mini.size}px`');
        font-size: v-bind('`${nimbusDimensions.mini.fontSize}px`');
        color: #979ba5;
        pointer-events: none;
        background: #fff;
        border-radius: 50%;
        box-shadow: 0 2px 6px 0 #0000001a;
        opacity: 0;
        transition: all 0.3s cubic-bezier(0.4, 0, 0.2, 1);
      }
    }

    &:hover {
      .nimbus-mini {
        pointer-events: auto;
        opacity: 1;
      }
    }

    &.is-minimize {
      pointer-events: none;

      .nimbus-container {
        pointer-events: auto;

        &::after {
          position: absolute;
          top: 0;
          width: 10px;
          height: 100%;
          content: '';
        }
      }

      &.dock-right {
        .nimbus-container {
          transform: translateX(var(--nimbus-minimize-offset));

          &::after {
            right: -8px;
          }

          &:hover {
            transform: translateX(-5px);
          }
        }

        .nimbus-mini {
          transform: rotate(180deg);
        }
      }

      &.dock-left {
        .nimbus-container {
          transform: translateX(calc(-1 * var(--nimbus-minimize-offset)));

          &::after {
            left: -8px;
          }

          &:hover {
            transform: translateX(5px);
          }
        }
      }
    }
  }
</style>
