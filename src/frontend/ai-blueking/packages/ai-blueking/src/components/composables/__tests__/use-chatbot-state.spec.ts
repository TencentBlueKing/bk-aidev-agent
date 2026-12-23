import { describe, it, expect, vi } from 'vitest';
import { ref, shallowRef, computed } from 'vue';

import {
  createMockChatHelper,
  createMockChatBusinessManager,
  createMockSessionBusinessManager,
  createTraceMessage,
} from '../../../__tests__/helpers';

vi.mock('@blueking/chat-x', () => ({
  MessageRole: { Assistant: 'assistant' },
  MessageStatus: { Streaming: 'streaming', Complete: 'complete' },
  MessageToolsStatus: { Disabled: 'disabled' },
}));

import { useChatbotState } from '../use-chatbot-state';
import type { UseChatbotStateParams } from '../use-chatbot-state';
import type { ChatBotProps } from '../../types';
import type { IAgentInfo } from '@blueking/chat-helper';
import type { IToolBtn, MessageToolsConfig, MessageToolsResolver } from '@blueking/chat-x';

function getGroupResolver(config: MessageToolsConfig | undefined): MessageToolsResolver {
  if (typeof config !== 'function') throw new Error('应提供按组解析的 updateTools');
  return config;
}

function createParams(overrides: Partial<UseChatbotStateParams> = {}): UseChatbotStateParams {
  return {
    props: {} as ChatBotProps,
    chatHelper: shallowRef(createMockChatHelper()),
    chatBusinessManager: shallowRef(createMockChatBusinessManager()),
    sessionBusinessManager: shallowRef(createMockSessionBusinessManager()),
    shortcutManager: shallowRef({
      effectiveShortcuts: computed(() => []),
      shortcuts: computed(() => []),
      setShortcuts: vi.fn(),
      setAgentShortcuts: vi.fn(),
    } as any),
    isStandaloneMode: ref(true),
    isInitialized: ref(false),
    ...overrides,
  };
}

describe('useChatbotState', () => {
  describe('messageStatus', () => {
    it('should return Streaming when agent.isChatting is true', () => {
      const chatHelper = shallowRef(createMockChatHelper());
      (chatHelper.value.agent.isChatting as any).value = true;
      const params = createParams({ chatHelper });
      const { messageStatus } = useChatbotState(params);
      expect(messageStatus.value).toBe('streaming');
    });

    it('should return Complete when agent.isChatting is false', () => {
      const params = createParams();
      const { messageStatus } = useChatbotState(params);
      expect(messageStatus.value).toBe('complete');
    });

    it('should use props.chatHelper over internal chatHelper', () => {
      const propsChatHelper = createMockChatHelper();
      (propsChatHelper.agent.isChatting as any).value = true;
      const params = createParams({
        props: { chatHelper: propsChatHelper } as ChatBotProps,
        chatHelper: shallowRef(createMockChatHelper()),
      });
      const { messageStatus } = useChatbotState(params);
      expect(messageStatus.value).toBe('streaming');
    });
  });

  describe('messageToolsStatus', () => {
    it('should return Disabled when streaming', () => {
      const chatHelper = shallowRef(createMockChatHelper());
      (chatHelper.value.agent.isChatting as any).value = true;
      const params = createParams({ chatHelper });
      const { messageToolsStatus } = useChatbotState(params);
      expect(messageToolsStatus.value).toBe('disabled');
    });

    it('should return undefined when complete', () => {
      const params = createParams();
      const { messageToolsStatus } = useChatbotState(params);
      expect(messageToolsStatus.value).toBeUndefined();
    });
  });

  describe('isWelcomeState', () => {
    it('should return false when standalone and not initialized', () => {
      const params = createParams({ isStandaloneMode: ref(true), isInitialized: ref(false) });
      const { isWelcomeState } = useChatbotState(params);
      expect(isWelcomeState.value).toBe(false);
    });

    it('should return true when initialized and no messages', () => {
      const params = createParams({ isStandaloneMode: ref(true), isInitialized: ref(true) });
      const { isWelcomeState } = useChatbotState(params);
      expect(isWelcomeState.value).toBe(true);
    });

    it('should return false when there are messages', () => {
      const cbm = shallowRef(createMockChatBusinessManager());
      (cbm.value.messages as any).value = [{ id: 1, role: 'user', content: 'hi' }];
      const params = createParams({
        isInitialized: ref(true),
        chatBusinessManager: cbm,
      });
      const { isWelcomeState } = useChatbotState(params);
      expect(isWelcomeState.value).toBe(false);
    });

    it('should return true in integration mode even when not initialized', () => {
      const params = createParams({ isStandaloneMode: ref(false), isInitialized: ref(false) });
      const { isWelcomeState } = useChatbotState(params);
      expect(isWelcomeState.value).toBe(true);
    });
  });

  describe('effectiveMenuSources', () => {
    it('should prefer props over agent.info and merge three channels', () => {
      const params = createParams({
        props: {
          skills: [{ skill_code: 's1', skill_name: 'Skill 1', description: '', icon: '' }],
          resources: [{ type: 'tool', name: '搜索工具', code: 'search_tool', id: 1, icon: '' }],
          prompts: ['完整提示词'],
        } as ChatBotProps,
      });
      const { effectiveMenuSources } = useChatbotState(params);
      expect(effectiveMenuSources.value).toEqual([
        { type: 'skill', id: 's1', name: 'Skill 1', description: '', icon: '' },
        { type: 'tool', id: 'search_tool', name: '搜索工具', icon: '' },
        { type: 'prompt', id: 'prompt-0', name: '完整提示词', content: '完整提示词' },
      ]);
    });

    it('should fall back to agent.info with real API shape', () => {
      const chatHelper = shallowRef(createMockChatHelper());
      (chatHelper.value.agent.info as any).value = {
        relatedSkills: [{ skill_code: 'code_review', skill_name: '代码审查', description: 'desc', icon: 'i' }],
        resources: [
          { type: 'mcp', name: '监控', code: 'monitor_mcp', id: 2, icon: '' },
          { type: 'knowledgebase', name: '运维知识库', code: 'ops_kb', id: 58, icon: '' },
        ],
        conversationSettings: { predefinedQuestions: ['q1'] },
      };
      const params = createParams({ chatHelper, props: {} as ChatBotProps });
      const { effectiveMenuSources } = useChatbotState(params);
      expect(effectiveMenuSources.value.map(item => `${item.type}:${item.id}`)).toEqual([
        'skill:code_review',
        'mcp:monitor_mcp',
        'knowledgebase:58',
        'prompt:prompt-0',
      ]);
    });

    it('should return empty array when no menu sources available', () => {
      const params = createParams({ props: {} as ChatBotProps });
      const { effectiveMenuSources } = useChatbotState(params);
      expect(effectiveMenuSources.value).toEqual([]);
    });
  });

  describe('effectiveSupportUpload', () => {
    it('should always enable upload regardless of model vision', () => {
      const chatBusinessManager = shallowRef(createMockChatBusinessManager());
      (chatBusinessManager.value.selectedModelSupportsVision as any).value = false;
      const params = createParams({ chatBusinessManager });
      const { effectiveSupportUpload } = useChatbotState(params);
      expect(effectiveSupportUpload.value).toBe(true);
    });
  });

  describe('chatbotStyle', () => {
    it('should convert number height to px', () => {
      const params = createParams({ props: { height: 500 } as ChatBotProps });
      const { chatbotStyle } = useChatbotState(params);
      expect(chatbotStyle.value.height).toBe('500px');
    });

    it('should pass through string height', () => {
      const params = createParams({ props: { height: '100vh' } as ChatBotProps });
      const { chatbotStyle } = useChatbotState(params);
      expect(chatbotStyle.value.height).toBe('100vh');
    });

    it('should convert number maxWidth to px', () => {
      const params = createParams({ props: { maxWidth: 800 } as ChatBotProps });
      const { chatbotStyle } = useChatbotState(params);
      expect(chatbotStyle.value.maxWidth).toBe('800px');
    });
  });

  describe('chat features', () => {
    const setInfo = (info: IAgentInfo) => {
      const chatHelper = shallowRef(createMockChatHelper());
      chatHelper.value.agent.info.value = info;
      return chatHelper;
    };

    it('maps capabilities onto ChatContainer features', () => {
      const params = createParams({
        chatHelper: setInfo({
          agentType: 'single',
          capabilities: {
            sessionSteer: false,
            messageEdit: true,
            messageDelete: true,
            messageRebuild: false,
            sessionFork: false,
          },
        }),
        props: { enableSteer: true, enableMessageCollapse: false } as ChatBotProps,
      });
      const { chatFeatures } = useChatbotState(params);
      expect(chatFeatures.value).toMatchObject({
        sessionSteer: false,
        messageEdit: true,
        messageDelete: true,
        messageRebuild: false,
        sessionFork: false,
        fileUpload: true,
        messageCollapse: false,
      });
    });

    it('defaults missing message capabilities to on and closes steer for flow', () => {
      const params = createParams({
        chatHelper: setInfo({ agentType: 'flow' }),
        props: { enableSteer: true } as ChatBotProps,
      });
      const { chatFeatures } = useChatbotState(params);
      expect(chatFeatures.value).toMatchObject({
        sessionSteer: false,
        messageEdit: true,
        messageDelete: true,
        messageRebuild: true,
        sessionFork: true,
      });
    });

    it('keeps claw from enabling edit, delete and rebuild', () => {
      const params = createParams({
        chatHelper: setInfo({
          agentType: 'claw',
          capabilities: {
            sessionSteer: true,
            messageEdit: true,
            messageDelete: true,
            messageRebuild: true,
            sessionFork: true,
          },
        }),
        props: { enableSteer: true } as ChatBotProps,
      });
      const { chatFeatures, effectiveMessageTools } = useChatbotState(params);
      expect(chatFeatures.value).toMatchObject({
        sessionSteer: true,
        messageEdit: false,
        messageDelete: false,
        messageRebuild: false,
        sessionFork: true,
      });
      expect(effectiveMessageTools.value).toBeUndefined();
    });

    it('AND enableSteer with sessionSteer', () => {
      const params = createParams({
        chatHelper: setInfo({ capabilities: { sessionSteer: true } }),
        props: { enableSteer: false } as ChatBotProps,
      });
      const { chatFeatures } = useChatbotState(params);
      expect(chatFeatures.value.sessionSteer).toBe(false);
    });

    it('maps msgObservability onto messageObservability and defaults it off', () => {
      const closed = useChatbotState(createParams({ chatHelper: setInfo({ agentType: 'single' }) }));
      expect(closed.chatFeatures.value.messageObservability).toBe(false);
      expect(closed.effectiveUpdateTools.value).toBeUndefined();

      const opened = useChatbotState(
        createParams({
          chatHelper: setInfo({ capabilities: { msgObservability: true } }),
        }),
      );
      expect(opened.chatFeatures.value.messageObservability).toBe(true);
    });

    it('按组追加更多，旧消息无 ID 时保留原工具，不从其他组补位', () => {
      const chatHelper = setInfo({ capabilities: { msgObservability: true } });
      const tools = [{ id: 'collect' }];
      const { effectiveUpdateTools } = useChatbotState(createParams({ chatHelper, props: { updateTools: tools } }));
      const resolve = getGroupResolver(effectiveUpdateTools.value);

      const withId = resolve([createTraceMessage('T1'), createTraceMessage()]);
      expect(withId.map(tool => tool.id)).toEqual(['collect', 'more']);
      expect(withId[1].menuItems?.map(item => item.id)).toEqual(['copyRequestId']);
      expect(resolve([createTraceMessage('  ')])).toEqual([{ id: 'collect' }]);
      expect(tools).toEqual([{ id: 'collect' }]);
    });

    it('L2 异步更新或失效只改变 Agent 观测，L1 关闭恢复业务原配置', () => {
      const chatHelper = setInfo({ capabilities: { msgObservability: true } });
      const { agent } = chatHelper.value;
      const { effectiveUpdateTools } = useChatbotState(createParams({ chatHelper }));
      const menuIds = (): Array<IToolBtn['id']> => {
        const resolve = getGroupResolver(effectiveUpdateTools.value);
        return resolve([createTraceMessage('T1'), createTraceMessage('T2')])[0].menuItems?.map(item => item.id) ?? [];
      };

      expect(menuIds()).toEqual(['copyRequestId']);
      agent.observability.value.traceUrlTemplate = 'https://bkmonitor.example.com/?trace_id={trace_id}';
      expect(menuIds()).toEqual(['copyRequestId']);
      agent.observability.value.enabled = true;
      expect(menuIds()).toEqual(['copyRequestId', 'agentObservation']);
      agent.observability.value.traceUrlTemplate = 'https://bkmonitor.example.com/';
      expect(menuIds()).toEqual(['copyRequestId']);
      agent.info.value = { capabilities: { msgObservability: false } };
      expect(effectiveUpdateTools.value).toBeUndefined();
    });

    it('保留宿主的按组工具，观测保留 ID 不重复或绕过显隐条件', () => {
      const chatHelper = setInfo({ capabilities: { msgObservability: true } });
      const updateTools: MessageToolsResolver = messages => [
        { id: 'more' },
        { id: 'agentObservation' },
        { id: 'collect', name: String(messages[0].id) },
      ];
      const { effectiveUpdateTools, effectiveMessageTools } = useChatbotState(
        createParams({ chatHelper, props: { updateTools, messageTools: [{ id: 'copyRequestId' }, { id: 'save' }] } }),
      );
      const resolve = getGroupResolver(effectiveUpdateTools.value);
      expect(effectiveMessageTools.value).toEqual([{ id: 'save' }]);
      expect(resolve([createTraceMessage()])).toEqual([{ id: 'collect', name: 'assistant' }]);
      const tools = resolve([createTraceMessage('T2')]);
      expect(tools.map(tool => tool.id)).toEqual(['collect', 'more']);
      expect(tools[0].name).toBe('T2');
      expect(tools[1].menuItems?.map(item => item.id)).toEqual(['copyRequestId']);
    });

    it('兼容没有 observability 的外部 helper，保留复制请求 ID', () => {
      const chatHelper = setInfo({ capabilities: { msgObservability: true } });
      Reflect.deleteProperty(chatHelper.value.agent, 'observability');
      const { effectiveUpdateTools } = useChatbotState(createParams({ props: { chatHelper: chatHelper.value } }));
      const resolve = getGroupResolver(effectiveUpdateTools.value);
      expect(resolve([createTraceMessage('T1')])[0].menuItems?.map(item => item.id)).toEqual(['copyRequestId']);
    });

    it('passes through consumer tools without hidden flags', () => {
      const messageTools = [{ id: 'save', name: '保存' }];
      const params = createParams({
        chatHelper: setInfo({ agentType: 'single' }),
        props: { messageTools } as ChatBotProps,
      });
      const { effectiveMessageTools, effectiveUpdateTools, effectiveUserMessageTools } = useChatbotState(params);
      expect(effectiveMessageTools.value).toEqual(messageTools);
      expect(effectiveUpdateTools.value).toBeUndefined();
      expect(effectiveUserMessageTools.value).toBeUndefined();
    });
  });
});
