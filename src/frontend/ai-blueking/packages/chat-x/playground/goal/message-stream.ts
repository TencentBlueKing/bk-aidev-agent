import { computed, onScopeDispose, reactive, ref } from 'vue';

import {
  type AssistantMessage,
  type GoalActivityMessage,
  type GoalContent,
  type GoalTask,
  type InterruptMessage,
  type Message,
  type OnArtifactClick,
  type OnGoalAction,
  type OnInterruptResume,
  InterruptReason,
  isGoalActivity,
  MessageContentType,
  MessageRole,
  MessageStatus,
} from '../../src';
import { weekly, weeklyReport } from './weekly-report';

import type { ChatInputProps } from '../../src/components/chat-input/chat-input.vue';

/** 一个本地对话。只向 ChatContainer 传递 chat-x 消息，不需要协议转换器或接口。 */
export function useGoalMessageStream() {
  const messages = ref<Message[]>([]);
  const goal = computed(() => messages.value.findLast(isGoalActivity));
  const question = computed(() => messages.value.findLast(
    (m): m is InterruptMessage => m.role === MessageRole.Interrupt && m.content.outcome?.type === 'interrupt',
  ));
  const running = computed(() => goal.value?.content.goal_status === 'running');
  const messageStatus = computed(() => running.value ? MessageStatus.Streaming : MessageStatus.Complete);
  const canContinue = computed(() => goal.value?.content.goal_status === 'paused' && !question.value);
  // 只有这个剧本的第一次规划会发空步骤，其他接入方由自己的消息流决定何时展示提示。
  const planning = computed(() => running.value && !goal.value?.content.tasks.length);

  let sequence = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let playback: Generator<number> | undefined;
  let output: AssistantMessage | undefined;
  function base() {
    const id = `weekly-${++sequence}`;
    return { id, messageId: id, createdAt: Date.now(), status: MessageStatus.Complete };
  }

  function start(content: string, previous?: GoalContent) {
    const user = { ...base(), role: MessageRole.User, content, property: { goal_mode: true } } as const;
    const activity: GoalActivityMessage = {
      ...base(),
      role: MessageRole.Activity,
      activityType: MessageContentType.Goal,
      content: {
        goal_id: previous?.goal_id ?? `goal-${user.id}`,
        goal_version: (previous?.goal_version ?? 0) + 1,
        revision: 1,
        source_message_id: user.messageId,
        goal_content: content,
        goal_status: 'running',
        tasks: [],
      },
    };
    messages.value.push(user, activity);
    playback = conversation();
    advance();
  }

  // 同一版本只替换这条活动的完整 content。修改正文才会产生下一条活动消息。
  function update(changes: Partial<GoalContent>) {
    const activity = goal.value!;
    activity.content = { ...activity.content, ...changes, revision: activity.content.revision + 1 };
  }

  function step(index: number) {
    const tasks = weekly.steps.map(([subject, description], i): GoalTask => ({
      task_id: `step-${i + 1}`, subject, description,
      status: i < index ? 'completed' : i === index ? 'running' : 'pending',
    }));
    update({ tasks });
  }

  function beginReply() {
    output = reactive<AssistantMessage>({
      ...base(), role: MessageRole.Assistant, content: '', status: MessageStatus.Streaming,
    });
    messages.value.push(output);
    return output;
  }

  function* query(tool: typeof weekly.releases | typeof weekly.metrics) {
    const call = beginReply();
    const toolCallId = `call-${call.id}`;
    call.toolCalls = [{
      id: toolCallId, type: MessageContentType.Function,
      function: { name: tool.name, description: tool.description, arguments: JSON.stringify(tool.args) },
    }];
    yield 1800;
    call.status = MessageStatus.Complete;
    messages.value.push({
      ...base(), role: MessageRole.Tool, toolCallId,
      content: JSON.stringify(tool.result, null, 2), duration: 1800,
    });
  }

  function* write(text: string) {
    const reply = beginReply();
    for (let i = 0; i < text.length; i += 4) {
      reply.content += text.slice(i, i + 4);
      yield 75;
    }
    reply.status = MessageStatus.Complete;
    return reply;
  }

  /** yield 表示下一段消息的间隔。问询处停住，答案回填后才进入最后一步。 */
  function* conversation(): Generator<number> {
    yield 1500;
    step(0);
    yield* query(weekly.releases);
    yield* write(weekly.summary);
    yield 850;
    step(1);
    yield* query(weekly.metrics);
    yield* write(weekly.risk + '我会把放量条件列进下周安排。');
    yield 850;
    step(2);
    yield 650;
    const request = base();
    const interrupt = reactive<InterruptMessage>({
      ...request, role: MessageRole.Interrupt,
      content: {
        outcome: {
          type: 'interrupt',
          interrupts: [{
            id: request.id, toolCallId: `ask-${request.id}`, reason: InterruptReason.UserQuestion,
            metadata: { questions: [weekly.question] },
          }],
        },
      },
    });
    messages.value.push(interrupt);
    pause();
    yield 0;

    const result = interrupt.content.result;
    const choice = result?.reason === InterruptReason.UserQuestion ? result.payload.answers[0]?.answer[0] : undefined;
    const audience = choice?.label === 'others' ? choice.description : choice?.label;
    step(3);
    yield 750;
    const report = yield* write(weeklyReport(!audience?.includes('负责人')));
    const file = { name: '发布周报-12月14日至18日.md', type: 'md', outputId: String(report.messageId), size: new Blob([report.content]).size };
    report.property = { artifacts: [file] };
    update({ goal_status: 'completed', tasks: goal.value!.content.tasks.map(t => ({ ...t, status: 'completed' })) });
  }

  function advance() {
    if (!running.value) return;
    const next = playback?.next();
    if (next && !next.done && running.value) timer = setTimeout(advance, next.value);
  }

  function stopOutput() {
    clearTimeout(timer);
    // 目标状态负责输入区，正在输出的助手消息单独控制工具和文字的动效。
    if (output?.status === MessageStatus.Streaming) output.status = MessageStatus.Stop;
  }

  function pause() {
    if (!running.value) return;
    stopOutput();
    update({
      goal_status: 'paused',
      tasks: goal.value!.content.tasks.map(t => t.status === 'running' ? { ...t, status: 'paused' } : t),
    });
  }

  function resume() {
    if (!canContinue.value) return;
    if (output?.status === MessageStatus.Stop) output.status = MessageStatus.Streaming;
    update({
      goal_status: 'running',
      tasks: goal.value!.content.tasks.map(t => t.status === 'paused' ? { ...t, status: 'running' } : t),
    });
    advance();
  }

  const onInterruptResume: OnInterruptResume = payload => {
    const current = question.value;
    if (!current || !('interruptId' in payload) || payload.interruptId !== current.messageId) return;
    current.content = { outcome: { type: 'success' }, result: payload };
    resume();
  };

  function cancel(reason: GoalContent['reason']) {
    dispose();
    if (question.value) question.value.content = { outcome: { type: 'success' } };
    update({
      goal_status: 'cancelled', reason,
      tasks: goal.value!.content.tasks.map(t => t.status === 'completed' ? t : { ...t, status: 'cancelled' }),
    });
  }

  const onGoalAction: OnGoalAction = action => {
    if (action.kind !== 'create' && action.message.messageId !== goal.value?.messageId) return false;
    if (action.kind === 'pause') return pause();
    if (action.kind === 'delete') return cancel('removed');
    if (action.kind === 'edit') {
      const previous = action.message.content;
      cancel('revised');
      return start(action.content, previous);
    }
    const draft = action.draft;
    if (draft.entry !== 'input' || typeof draft.content !== 'string') return false;
    if (action.kind === 'exit') {
      cancel('mode_cancelled');
      messages.value.push({ ...base(), role: MessageRole.User, content: draft.content });
      messages.value.push({ ...base(), role: MessageRole.Assistant, content: '已退出目标模式。周报和发布记录会保留在这段对话里。' });
      return;
    }
    if (action.kind === 'switch') cancel('switched');
    start(draft.content);
  };

  const onSendMessage: NonNullable<ChatInputProps['onSendMessage']> = async (content, docSchema, options) => {
    // 直接在输入框作答时，容器提供中断标识和空答案。与问询中的自填选项共用回显。
    const payload = options?.payload;
    if (payload && 'interruptId' in payload && typeof content === 'string') {
      return onInterruptResume({
        ...payload,
        status: 'resolved',
        payload: { answers: [{ question: weekly.question.question, answer: [{ label: 'others', description: content }] }] },
      });
    }
    messages.value.push({ ...base(), role: MessageRole.User, content, property: { docSchema } });
    if (canContinue.value) return resume();
    if (!running.value) messages.value.push({ ...base(), role: MessageRole.Assistant, content: weekly.summary + weekly.risk });
  };

  // 示例文件只有一页。直接复用已交付的文本，不依赖外部文件服务或额外的文件缓存。
  const onArtifactClick: OnArtifactClick = async file => {
    const report = messages.value.find(m => m.messageId === file.outputId);
    if (report?.role !== MessageRole.Assistant || !report.property?.artifacts?.length) return {};
    return { download_url: `data:text/markdown;charset=utf-8,${encodeURIComponent(report.content)}` };
  };

  function dispose() {
    stopOutput();
    output = undefined;
    playback = undefined;
  }

  function restart() {
    dispose();
    messages.value = [];
    start(weekly.goal);
  }

  onScopeDispose(dispose);
  restart();
  return { messages, messageStatus, planning, canContinue, onGoalAction, onInterruptResume, onSendMessage, onArtifactClick, resume, restart };
}
