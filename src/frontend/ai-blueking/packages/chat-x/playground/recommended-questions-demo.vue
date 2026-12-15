<template>
  <section class="questions-demo">
    <div class="scenario">
      <select
        v-model="scenario"
        aria-label="模拟场景"
        :disabled="streaming"
      >
        <option value="normal">正常回答</option>
        <option value="error">回答失败</option>
        <option value="empty">推荐为空</option>
        <option value="reject">推荐请求失败</option>
        <option value="slow">推荐延迟 5 秒</option>
      </select>
      <button :disabled="streaming" @click="send(samples[0].question)">发送示例</button>
      <button @click="reset">新会话</button>
    </div>
    <ChatContainer
      v-model="draft"
      :messages="messages"
      :message-status="status"
      :get-recommended-questions="getRecommendedQuestions"
      :on-send-message="send"
      :on-stop-sending="stop"
      opening-remark="点击「发送示例」查看模拟告警，或输入问题开始对话。"
      @stop-streaming="stop"
    />
  </section>
</template>

<script setup lang="ts">
  import { computed, onScopeDispose, reactive, shallowRef } from 'vue';

  import {
    type AssistantMessage,
    type GetRecommendedQuestions,
    type Message,
    type TagSchema,
    type UserMessage,
    ChatContainer,
    MessageRole,
    MessageStatus,
  } from '../src';

  const samples = [
    { question: '最近有哪些告警？', answer: '最近 1 小时有 3 条告警，其中 2 条已恢复，订单查询接口仍在告警。' },
    { question: '哪个接口受到了影响？', answer: '订单查询接口的 P95 响应时间从 120 毫秒升到了 850 毫秒。' },
    { question: '告警持续了多久？', answer: '告警从 10:15 开始，已持续 18 分钟。' },
    { question: '对比告警前后的请求量和错误率，帮我判断是否需要扩容？', answer: '请求量基本持平，错误率升至 3%。建议先排查下游超时。' },
    { question: '如何排查下游超时？', answer: '筛选耗时超过 800 毫秒的调用链，查看最慢的下游服务。' },
  ];
  const scenario = shallowRef('normal');
  const draft = shallowRef<string | TagSchema>('');
  const messages = shallowRef<Message[]>([]);
  const status = computed(() => messages.value.at(-1)?.status ?? MessageStatus.Complete);
  const streaming = computed(() => status.value === MessageStatus.Streaming);
  const delay = (ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms));
  let nextId = 0;

  const send = async (content: UserMessage['content']) => {
    if (streaming.value) return;
    draft.value = '';
    const user: UserMessage = {
      id: ++nextId, messageId: nextId, role: MessageRole.User, content, status: MessageStatus.Complete,
    };
    const answer = reactive<AssistantMessage>({
      id: ++nextId, messageId: nextId, role: MessageRole.Assistant, content: '', status: MessageStatus.Streaming,
    });
    messages.value = [...messages.value, user, answer];
    const failed = scenario.value === 'error';
    const text = failed
      ? '查询告警时请求超时，请稍后重试。'
      : (samples.find(item => item.question === content) ?? samples[0]).answer;
    // 模拟逐段到达的 SSE，停止或切换会话后不再写入旧回答。
    for (let i = 0; i < text.length; i += 4) {
      if (messages.value.at(-1) !== answer || !streaming.value) return;
      answer.content += text.slice(i, i + 4);
      await delay(250);
    }
    if (answer.status === MessageStatus.Streaming) {
      answer.status = failed ? MessageStatus.Error : MessageStatus.Complete;
    }
  };

  const stop = async () => {
    const answer = messages.value.at(-1);
    if (answer && streaming.value) answer.status = MessageStatus.Stop;
  };

  const reset = () => {
    messages.value = [];
    draft.value = '';
  };
  onScopeDispose(reset);

  const getRecommendedQuestions: GetRecommendedQuestions = async ({ userMessage, assistantMessage }) => {
    // 让慢请求在下一轮提问后仍能返回，验证容器会丢弃过期结果。
    const mode = scenario.value;
    await delay(mode === 'slow' ? 5000 : 800);
    if (mode === 'reject') throw new Error('模拟推荐请求失败');
    if (mode === 'empty') return [];
    if (assistantMessage.status === MessageStatus.Error) return [samples[0].question];
    return samples.map(item => item.question).filter(question => question !== userMessage.content);
  };
</script>

<style scoped>
  .questions-demo {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto minmax(0, 1fr);
    width: min(420px, 100vw);
    height: min(880px, calc(100dvh - 96px));
    background: #fff;
    border-radius: 12px;
    box-shadow: 0 2px 12px #0002;
  }

  .scenario {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    padding: 12px 16px;
    border-bottom: 1px solid #eaebf0;
  }

  .scenario :is(select, button) {
    padding: 4px 8px;
    font-size: 12px;
    background: #f5f7fa;
    border: 1px solid #dcdee5;
    border-radius: 4px;
  }
</style>
