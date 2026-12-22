<template>
  <main
    class="goal-demo"
    :class="{ wide }"
  >
    <aside class="goal-controls">
      <h1>目标模式</h1>
      <p>本地模拟 v3.3 协议。刷新会话可查看目标摘要，接管当前执行后恢复步骤。</p>
      <div class="controls-row">
        <button @click="switchSession">{{ session === 's1' ? '切到会话 2' : '回到会话 1' }}</button>
        <button @click="reset(false)">空会话</button>
        <button @click="reset(true)">重置示例</button>
        <button
          :disabled="!!state.stop"
          @click="demo.refresh()"
        >
          刷新会话
        </button>
        <button
          :disabled="!state.goal.activeRunId"
          @click="demo.replay(false)"
        >
          接管当前执行
        </button>
        <button @click="demo.syncHistory()">同步消息历史</button>
      </div>
      <h2>执行进度</h2>
      <div class="controls-row">
        <button
          v-for="(label, scene) in scenes"
          :key="scene"
          :disabled="!card || !!state.stop"
          @click="demo.show(scene)"
        >
          {{ label }}
        </button>
        <button
          :disabled="!state.goal.activeRunId || !!state.stop"
          @click="demo.pause()"
        >
          手动暂停
        </button>
        <button
          :disabled="card?.content.goal_status !== 'paused' || !!demo.waiting() || !!state.stop"
          @click="demo.recover('continue')"
        >
          继续
        </button>
        <button
          :disabled="card?.content.goal_status !== 'failed' || !!state.stop"
          @click="demo.recover('retry')"
        >
          重试
        </button>
      </div>
      <h2>模拟回执</h2>
      <select
        v-model="state.response"
        aria-label="模拟回执"
      >
        <option value="normal">正常响应</option>
        <option value="accepted">202 停止已受理</option>
        <option value="conflict">409 冲突</option>
        <option value="ended">编辑时原执行刚结束</option>
        <option value="unknown">503 编辑或停止结果未知</option>
        <option value="failStart">保存成功，启动失败</option>
      </select>
      <div class="controls-row">
        <button
          :disabled="!state.pending.length"
          @click="demo.deliver()"
        >
          采纳最早一条 ({{ state.pending.length }})
        </button>
        <button
          :disabled="state.pending.length < 2"
          @click="demo.deliverAll()"
        >
          按顺序全部采纳
        </button>
        <button
          :disabled="!state.stop"
          @click="demo.settleStop()"
        >
          确认停止生效
        </button>
        <button
          :disabled="!state.goal.activeRunId"
          @click="demo.replay()"
        >
          接管并回放旧卡
        </button>
      </div>
      <p
        v-if="state.notice && !state.messages.length"
        class="goal-notice"
        role="status"
      >
        {{ state.notice }}
      </p>
      <h2>输入与布局</h2>
      <div class="controls-row">
        <button @click="selectedShortcut = shortcuts[0]">无表单指令</button>
        <button @click="selectedShortcut = shortcuts[1]">表单指令</button>
        <button @click="chat?.submitShortcut(shortcuts[0])">直接提交目标指令</button>
        <button @click="wide = !wide">{{ wide ? '480 px' : '宽屏' }}</button>
        <button @click="large = !large">{{ large ? '小字号' : '标准字号' }}</button>
        <button @click="share = !share">{{ share ? '返回聊天' : '只读分享' }}</button>
      </div>
      <details>
        <summary>最近的协议参数与会话摘要</summary>
        <pre>{{
          JSON.stringify({ request: state.lastRequest, session_property: { goal_info: state.goal.goalInfo } }, null, 2)
        }}</pre>
      </details>
    </aside>
    <section
      ref="preview"
      class="goal-preview"
    >
      <header>
        <GoalIcon /> 周报助手 <small>会话 {{ session.slice(1) }}</small>
        <button
          v-if="isSupported"
          type="button"
          @click="toggle"
        >
          {{ isFullScreen ? '退出全屏' : '全屏' }}
        </button>
      </header>
      <div class="goal-chat">
        <ChatContainer
          :key="session + generation"
          ref="chat"
          v-model="draft"
          v-model:selected-model="model"
          v-model:selected-shortcut="selectedShortcut"
          :common-tippy-options="isFullScreen && preview ? { appendTo: preview } : undefined"
          :enable-message-minimap="false"
          :message-status="
            state.stop
              ? MessageStatus.StopLoading
              : state.goal.activeRunId
                ? MessageStatus.Streaming
                : MessageStatus.Complete
          "
          :messages="state.messages"
          :models="MOCK_MODELS"
          :on-goal-action="demo.onGoalAction"
          :on-interrupt-resume="demo.resume"
          :on-send-message="demo.send"
          :on-stop-sending="demo.stop"
          :on-upload="upload"
          opening-remark="点击输入框下方的加号，选择目标，描述希望交付的结果。"
          :pending-steers="state.pending"
          :render-mode="share ? RenderMode.Share : RenderMode.Chat"
          send-while-streaming
          :shortcuts="shortcuts"
          :size="large ? 'normal' : 'small'"
          support-upload
          welcome-title="想完成什么目标？"
          @delete-shortcut="selectedShortcut = null"
          @select-shortcut="selectedShortcut = $event"
          @shortcut-submit="submitForm"
          @stop-streaming="demo.stop"
        >
          <template #pending>
            <GoalPlanning v-if="planning" />
            <p
              v-if="state.notice"
              class="goal-notice"
              role="status"
            >
              {{ state.notice }}
            </p>
          </template>
        </ChatContainer>
      </div>
    </section>
  </main>
</template>
<script setup lang="ts">
  import { computed, ref, shallowRef, useTemplateRef } from 'vue';

  import {
    type Shortcut,
    type TagSchema,
    ChatContainer,
    GoalIcon,
    GoalPlanning,
    MessageStatus,
    RenderMode,
    useFullScreen,
  } from '../src';
  import { createGoalDemo } from './goal-fixtures';
  import { MOCK_MODELS } from './mock';
  import { mockUploadFileToSession } from './upload-file';

  const preview = useTemplateRef<HTMLElement>('preview');
  const { isFullScreen, isSupported, toggle } = useFullScreen(preview);
  const chat = useTemplateRef<InstanceType<typeof ChatContainer>>('chat');
  const draft = ref<string | TagSchema>('');
  const selectedShortcut = shallowRef<null | Shortcut>(null);
  const model = ref(MOCK_MODELS[1].llm_name);
  const shortcuts: Shortcut[] = [
    { id: 'summary', name: '整理周报' },
    {
      id: 'report',
      name: '生成报告',
      components: [
        { key: 'topic', name: '报告主题', type: 'text', default: '版本发布周报', required: true },
        { key: 'audience', name: '阅读对象', type: 'text', default: '项目组' },
      ],
    },
  ];
  const scenes = {
    planning: '规划中',
    running: '第 2 / 4 步',
    question: '等待问询',
    approval: '等待审批',
    long: '长计划',
    replan: '调整为 5 步',
    failed: '执行失败',
    completed: '完成',
  };
  const session = ref<'s1' | 's2'>('s1');
  const generation = ref(0);
  const large = ref(false);
  const wide = ref(false);
  const share = ref(false);
  const sessions = { s1: createGoalDemo('s1'), s2: createGoalDemo('s2') };
  const demo = shallowRef(sessions.s1);
  const state = computed(() => demo.value.state);
  const card = computed(() => demo.value.current());
  // 仅本地规划场景显示提示。刷新后只有会话摘要，等待接管时不推断正在规划。
  const planning = computed(
    () =>
      card.value?.content.goal_status === 'running' &&
      'tasks' in card.value.content &&
      card.value.content.tasks.every(task => task.status === 'pending') &&
      state.value.messages.at(-1)?.messageId === card.value.messageId &&
      !state.value.stop,
  );
  const upload = (files: File[]) => Promise.all(files.map(mockUploadFileToSession));
  const submitForm = () => {
    if (state.value.goal.activeRunId) {
      state.value.notice = '执行中请使用文本补充';
      return;
    }
    if (selectedShortcut.value) void demo.value.send(selectedShortcut.value.name, []);
    selectedShortcut.value = null;
  };

  function display() {
    demo.value = sessions[session.value];
    generation.value++;
    draft.value = '';
    selectedShortcut.value = null;
    share.value = false;
  }
  function reset(example: boolean) {
    sessions[session.value] = createGoalDemo(session.value);
    display();
    if (example) {
      void demo.value.onGoalAction({
        kind: 'create',
        draft: { entry: 'input', content: '整理本周的发布记录，补充灰度验证数据并导出 Word 周报', docSchema: [] },
      });
      demo.value.show('running');
    }
  }
  function switchSession() {
    session.value = session.value === 's1' ? 's2' : 's1';
    display();
  }
  reset(true);
</script>
<style scoped>
  .goal-demo {
    box-sizing: border-box;
    display: grid;
    grid-template-columns: minmax(270px, 322px) minmax(0, 480px);
    gap: 32px;
    align-items: center;
    justify-content: center;
    width: 100%;
    height: 100%;
    padding: 44px 20px 20px;
    overflow: auto;
    font:
      14px/1.6 system-ui,
      sans-serif;
    color: #313238;
    background: #f5f7fa;
  }

  .goal-demo.wide {
    grid-template-columns: 300px minmax(0, 1fr);
  }

  .goal-controls,
  .goal-preview {
    max-height: min(100%, 928px);
    overflow: auto;
    background: white;
    border: 1px solid #e5e8ef;
    border-radius: 12px;
    box-shadow: 0 5px 20px #22374b0a;
  }

  .goal-controls {
    padding: 20px;
  }

  .goal-controls h1 {
    margin: 0;
    font-size: 19px;
  }

  .goal-controls p {
    margin: 6px 0 16px;
    color: #63656e;
  }

  .goal-controls h2,
  .goal-controls summary {
    margin: 18px 0 8px;
    font-size: 13px;
    font-weight: 600;
  }

  .goal-controls pre {
    max-height: 240px;
    padding: 10px;
    overflow: auto;
    font-size: 12px;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
    background: #f5f7fa;
  }

  .controls-row {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }

  .controls-row button,
  .goal-controls select {
    padding: 5px 9px;
    font-size: 12px;
    color: #4d4f56;
    cursor: pointer;
    background: #fff;
    border: 1px solid #dcdee5;
    border-radius: 5px;
  }

  .goal-controls select {
    width: 100%;
    margin-bottom: 10px;
  }

  .controls-row button:hover:enabled {
    color: #3a84ff;
    background: #f0f5ff;
    border-color: #a3c5fd;
  }

  .controls-row button:disabled {
    cursor: default;
    opacity: 0.5;
  }

  .goal-preview {
    display: flex;
    flex-direction: column;
    min-width: 0;
    height: 100%;
    border: 0;
    box-shadow: 0 2px 18px #1f314820;
  }

  .goal-preview header {
    display: flex;
    gap: 8px;
    align-items: center;
    padding: 14px 16px;
    font-weight: 600;
  }

  .goal-preview header svg {
    width: 21px;
    height: 21px;
    color: #3a84ff;
  }

  .goal-preview:fullscreen {
    max-height: none;
    border-radius: 0;
  }

  .goal-preview header button {
    font-size: 12px;
    color: #3a84ff;
    cursor: pointer;
    background: none;
    border: none;
  }

  .goal-preview small {
    margin-left: auto;
    font-weight: 400;
    color: #979ba5;
  }

  .goal-chat {
    flex: 1;
    min-height: 0;
  }

  .goal-notice {
    padding: 6px 0;
    font-size: 12px;
    color: #af6100;
  }

  @media (width <= 840px) {
    .goal-demo,
    .goal-demo.wide {
      grid-template-rows: minmax(540px, 1fr) auto;
      grid-template-columns: minmax(0, 480px);
      gap: 12px;
      align-content: start;
      padding: 42px 0 0;
    }

    .goal-preview {
      grid-row: 1;
    }

    .goal-controls {
      max-height: 24vh;
      padding: 12px;
    }
  }
</style>
