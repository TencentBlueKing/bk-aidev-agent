<template>
  <main class="init-demo">
    <header>
      <h1>沙箱冷启动</h1>
      <button
        class="play"
        @click="playing ? pause() : replay()"
      >
        {{ playing ? '暂停回放' : '回放全过程' }}
      </button>
    </header>
    <div class="demo-body">
      <section
        aria-label="对话预览"
        class="preview"
        data-ai-size="normal"
      >
        <MessageContainer
          :message-groups="messageGroups"
          :message-status="messageStatus"
          :message-tools-status="MessageToolsStatus.Hidden"
          :messages="messages"
          @stop-streaming="stop"
        />
        <div
          aria-live="polite"
          class="statuses"
        >
          <span
            >末条消息 <code>{{ messages.at(-1)?.status }}</code></span
          >
          <span
            >本轮会话 <code>{{ messageStatus }}</code></span
          >
        </div>
      </section>
      <section
        aria-label="模拟 SSE 事件"
        class="controls"
      >
        <h2>模拟 SSE 事件</h2>
        <button
          v-for="step in steps"
          :key="step"
          :aria-pressed="phase === step"
          @click="select(step)"
        >
          {{ scenes[step].label }}
          <code>{{ scenes[step].event }}</code>
        </button>
        <div class="alternatives">
          <button
            :aria-pressed="phase === 'empty'"
            @click="select('empty')"
          >
            无正文结束
          </button>
          <button
            :aria-pressed="phase === 'failed'"
            @click="select('failed')"
          >
            初始化失败
          </button>
        </div>
      </section>
    </div>
    <p aria-live="polite">{{ phase === 'stopped' ? '已停止生成，可选择任一事件重新开始。' : scenes[phase].hint }}</p>
    <details>
      <summary>查看本轮事件</summary>
      <pre>{{ JSON.stringify(delivered, null, 2) }}</pre>
    </details>
  </main>
</template>

<script setup lang="ts">
  import { computed, onUnmounted, ref, shallowRef } from 'vue';

  import {
    AGUIProtocol,
    MessageStatus as HelperStatus,
    MessageRole,
    useMediator,
    useMessage,
  } from '@blueking/chat-helper';

  import { type Message, MessageContainer, MessageStatus, MessageToolsStatus, useMessageGroup } from '../src';

  const run = { threadId: 'new_session_demo', runId: 'run-demo' };
  const initialization = (status: string, message: string) => ({
    type: 'CUSTOM',
    name: 'run.initialization',
    value: { ...run, operation: 'cold_start', status, message },
  });
  const started = [{ type: 'RUN_STARTED', ...run }, initialization('started', '正在启动沙箱…')];
  const ready = [...started, initialization('succeeded', '沙箱已就绪')];
  const messageId = 'answer';
  const content = [
    ...ready,
    { type: 'TEXT_MESSAGE_START', messageId, role: 'assistant' },
    { type: 'TEXT_MESSAGE_CONTENT', messageId, delta: '一共需要 128 × 36' },
  ];
  const finished = { type: 'RUN_FINISHED', ...run, outcome: { type: 'success' } };
  const steps = ['start', 'ready', 'content', 'finish'] as const;
  const scenes = {
    start: { label: '启动沙箱', event: 'started', events: started, hint: '初始化进度会在同一行更新。' },
    ready: {
      label: '沙箱就绪',
      event: 'succeeded',
      events: ready,
      hint: '沙箱已就绪，首条回复还没到。此时加载图标应持续旋转。',
    },
    content: {
      label: '正文到达',
      event: 'TEXT_MESSAGE_CONTENT',
      events: content,
      hint: '正文开始输出，初始化提示随即消失。',
    },
    finish: {
      label: '响应结束',
      event: 'RUN_FINISHED',
      events: [
        ...content,
        { type: 'TEXT_MESSAGE_CONTENT', messageId, delta: ' = **4608** 个零件。' },
        { type: 'TEXT_MESSAGE_END', messageId },
        finished,
      ],
      hint: '正文输出完毕，本轮会话结束。',
    },
    empty: { events: [...ready, finished], hint: '没有返回正文，会话结束后保留就绪文案并停止动画。' },
    failed: {
      events: [...started, initialization('failed', '沙箱启动失败')],
      hint: '初始化失败，停止动画并展示失败原因。',
    },
  };
  type Scene = keyof typeof scenes;
  const phase = ref<'stopped' | Scene>('ready');
  const delivered = shallowRef<(typeof scenes)[Scene]['events']>([]);
  const messageStatus = ref(MessageStatus.Complete);
  const messageModule = useMessage(useMediator());
  const protocol = new AGUIProtocol({
    onStart: () => {
      messageStatus.value = MessageStatus.Streaming;
    },
    onDone: () => {
      messageStatus.value = MessageStatus.Complete;
    },
  });
  protocol.injectMessageModule(messageModule);
  const messages = computed(() => messageModule.list.value as Message[]);
  const { messageGroups } = useMessageGroup({ messages, selectedUserMessages: ref([]) });

  // 只派发新增事件，保留 helper 对同一条初始化消息的原地更新。回退或切换分支时从头回放。
  function show(scene: Scene) {
    const events = scenes[scene].events;
    const previous = delivered.value;
    const reset = !previous.length || phase.value === 'stopped' || previous.some((event, i) => event !== events[i]);
    if (reset) {
      messageModule.reset();
      messageModule.plusMessage({
        role: MessageRole.User,
        content: '每箱 128 个零件，36 箱一共有多少个？',
        status: HelperStatus.Complete,
      });
      protocol.onStart();
    }
    events.slice(reset ? 0 : previous.length).forEach(event => protocol.onMessage(event));
    if (scene === 'finish' || scene === 'empty' || scene === 'failed') protocol.onDone();
    delivered.value = events;
    phase.value = scene;
  }

  const playing = ref(false);
  let timer: ReturnType<typeof setTimeout>;
  function pause() {
    clearTimeout(timer);
    playing.value = false;
  }
  function replay() {
    playing.value = true;
    function play(index: number) {
      const step = steps[index];
      show(step);
      if (step === 'finish') return pause();
      timer = setTimeout(() => play(index + 1), step === 'ready' ? 3500 : 1600);
    }
    play(0);
  }
  function select(scene: Scene) {
    pause();
    show(scene);
  }
  function stop() {
    pause();
    messageModule.settleStoppedTurn();
    protocol.onDone();
    phase.value = 'stopped';
  }
  show('ready');
  onUnmounted(pause);
</script>

<style scoped>
  .init-demo {
    box-sizing: border-box;
    width: min(920px, 100%);
    max-height: 100%;
    padding: 64px 20px 32px;
    font:
      14px/1.6 system-ui,
      'PingFang SC',
      sans-serif;
    color: #283650;
  }

  header,
  .statuses,
  .controls > button,
  .alternatives {
    display: flex;
    gap: 12px;
    align-items: center;
    justify-content: space-between;
  }

  header {
    margin-bottom: 20px;
  }

  h1,
  h2 {
    margin: 0;
    font-size: 24px;
  }

  h2 {
    margin: 0 10px 12px;
    font-size: 14px;
  }

  .demo-body {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 320px;
    overflow: hidden;
    border: 1px solid #dce3ee;
    border-radius: 8px;
  }

  .preview {
    display: flex;
    flex-direction: column;
    min-width: 0;
    padding-top: 24px;
  }

  .preview :deep(.ai-message-container) {
    box-sizing: border-box;
    min-height: 210px;
  }

  .statuses {
    flex-wrap: wrap;
    justify-content: flex-start;
    padding: 14px 18px;
    border-top: 1px solid #e5eaf1;
  }

  code {
    font:
      12px/1.5 ui-monospace,
      monospace;
  }

  .statuses code {
    color: #1959bb;
  }

  .controls {
    padding: 20px 14px;
    background: #f5f7fb;
  }

  button {
    padding: 9px 12px;
    font: inherit;
    color: inherit;
    cursor: pointer;
    background: transparent;
    border: 0;
    border-radius: 5px;
  }

  .controls > button {
    width: 100%;
  }

  .alternatives {
    padding-top: 14px;
    margin-top: 12px;
    border-top: 1px solid #dce3ee;
  }

  .alternatives button {
    flex: 1;
    padding-inline: 4px;
    border: 1px solid #d1dbea;
  }

  button:hover {
    background: #e9eff9;
  }

  button[aria-pressed='true'] {
    color: #124da9;
    background: #deebff;
  }

  .play {
    padding: 7px 16px;
    color: white;
    background: #2466d3;
  }

  .play:hover {
    background: #1959bb;
  }

  summary {
    width: fit-content;
    color: #1959bb;
    cursor: pointer;
  }

  pre {
    padding: 16px;
    overflow: auto;
    font-size: 13px;
    background: #f5f7fb;
  }

  @media (width <= 740px) {
    .demo-body {
      grid-template-columns: minmax(0, 1fr);
    }

    .init-demo {
      padding-inline: 12px;
    }
  }
</style>
