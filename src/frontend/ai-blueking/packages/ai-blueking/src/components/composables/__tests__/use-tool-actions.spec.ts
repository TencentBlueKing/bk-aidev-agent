import { ref, shallowRef } from 'vue';

/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  createErrorReporterParams,
  createMockAIMessage,
  createMockChatBusinessManager,
  createMockChatHelper,
  createMockEmit,
  createMockShortcut,
  createMockUserMessage,
  createTraceMessage,
} from '../../../__tests__/helpers';

const copyMock = vi.hoisted(() => vi.fn().mockResolvedValue(undefined));

vi.mock('@blueking/chat-x', async importOriginal => ({
  ...(await importOriginal<typeof import('@blueking/chat-x')>()),
  useToast: () => vi.fn(),
  useClipboard: () => ({ copy: copyMock }),
}));

vi.mock('../../../utils', async importOriginal => {
  const actual = await importOriginal<typeof import('../../../utils')>();
  return {
    ...actual,
    findLastUserMessageIdBefore: vi.fn((messages: any[], aiMessage: any) => {
      let lastUserMessage = null;
      for (const message of messages) {
        if (message.role === 'user' && message.id !== undefined) {
          lastUserMessage = message;
        }
        if (message === aiMessage) {
          break;
        }
      }
      return lastUserMessage?.id;
    }),
    applyRequestOptionsContext: vi.fn((property: any, getRequestOptions?: () => any) => {
      if (!getRequestOptions) return property;
      const opts = getRequestOptions();
      if (!opts?.context) return property;
      return { ...(property ?? {}), extra: { ...((property ?? {}).extra ?? {}), context: opts.context } };
    }),
    resolveContextEntries: vi.fn(() => []),
  };
});

import { useToolActions } from '../use-tool-actions';

import type { UseToolActionsParams } from '../use-tool-actions';

function createParams(overrides: Partial<UseToolActionsParams> = {}): UseToolActionsParams {
  const emit = overrides.emit ?? createMockEmit();
  return {
    emit,
    reportError: createErrorReporterParams(emit).reportError,
    chatHelper: shallowRef(createMockChatHelper()),
    chatBusinessManager: shallowRef(createMockChatBusinessManager()),
    cite: ref(''),
    focusInput: vi.fn(),
    getShortcutFromMessage: vi.fn().mockReturnValue(null),
    buildShortcutProperty: vi.fn().mockReturnValue({ extra: {} }),
    stopGeneration: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  };
}

describe('useToolActions', () => {
  describe('handleAgentAction', () => {
    it('should set cite and call focusInput for cite action', async () => {
      const params = createParams();
      const { handleAgentAction } = useToolActions(params);

      const messages = [createMockAIMessage({ content: 'Hello', role: 'assistant' })] as any;

      await handleAgentAction({ id: 'cite' } as any, messages);

      expect(params.cite.value).toBe('Hello');
      expect(params.focusInput).toHaveBeenCalled();
    });

    it('引用保留生成式 UI 围栏外的说明', async () => {
      const params = createParams();
      const { handleAgentAction } = useToolActions(params);
      const spec = { root: 'tag', elements: { tag: { type: 'bk.Tag', props: { theme: 'info' }, children: [] } } };
      const content = ['查询结果', '```generative_ui', JSON.stringify(spec), '```', '详情见上方'].join('\n');
      await handleAgentAction({ id: 'cite' } as any, [createMockAIMessage({ content, role: 'assistant' })] as any);
      expect(params.cite.value).toBe('查询结果\n详情见上方');
    });

    it('should filter out reasoning messages for cite', async () => {
      const params = createParams();
      const { handleAgentAction } = useToolActions(params);

      const messages = [
        { id: 1, role: 'reasoning', content: 'thinking...' },
        { id: 2, role: 'assistant', content: 'Answer' },
      ] as any;

      await handleAgentAction({ id: 'cite' } as any, messages);

      expect(params.cite.value).toBe('Answer');
    });

    it('should call regenerateFromAIMessages for rebuild action', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { handleAgentAction } = useToolActions(params);

      const messages = [createMockAIMessage()] as any;
      await handleAgentAction({ id: 'rebuild' } as any, messages);

      expect(params.chatBusinessManager.value!.regenerateFromAIMessages).toHaveBeenCalledWith(messages, 'session-1');
    });

    it('should call deleteMessages for delete action', async () => {
      const params = createParams();
      const userMsg = createMockUserMessage();
      const aiMsg = createMockAIMessage();
      (params.chatBusinessManager.value!.messages as any).value = [userMsg, aiMsg];

      const { handleAgentAction } = useToolActions(params);
      await handleAgentAction({ id: 'delete' } as any, [aiMsg] as any);

      expect(params.chatHelper.value!.message.deleteMessages).toHaveBeenCalledWith(
        expect.arrayContaining([userMsg, aiMsg]),
      );
    });

    it('should delete the whole turn including tool messages absent from the callback', async () => {
      const params = createParams();
      const user1 = createMockUserMessage({ id: 'u1' });
      const assistant = createMockAIMessage({ id: 'a1' });
      const tool = { id: 't1', role: 'tool', content: 'tool result' };
      const assistant2 = createMockAIMessage({ id: 'a2' });
      const user2 = createMockUserMessage({ id: 'u2' });
      const laterAssistant = createMockAIMessage({ id: 'a3' });
      (params.chatBusinessManager.value!.messages as any).value = [
        user1,
        assistant,
        tool,
        assistant2,
        user2,
        laterAssistant,
      ];

      const { handleAgentAction } = useToolActions(params);
      await handleAgentAction({ id: 'delete' } as any, [assistant, assistant2] as any);

      expect(params.chatHelper.value!.message.deleteMessages).toHaveBeenCalledWith([
        user1,
        assistant,
        tool,
        assistant2,
      ]);
    });

    it('should include a tool message that sits before the assistant anchor', async () => {
      const params = createParams();
      const user1 = createMockUserMessage({ id: 'u1' });
      const tool = { id: 't1', role: 'tool', content: 'tool result' };
      const assistant = createMockAIMessage({ id: 'a1' });
      const user2 = createMockUserMessage({ id: 'u2' });
      (params.chatBusinessManager.value!.messages as any).value = [user1, tool, assistant, user2];

      const { handleAgentAction } = useToolActions(params);
      await handleAgentAction({ id: 'delete' } as any, [assistant] as any);

      expect(params.chatHelper.value!.message.deleteMessages).toHaveBeenCalledWith([user1, tool, assistant]);
    });

    it('should not delete when the anchor is a copy that is not in the list', async () => {
      const params = createParams();
      const user1 = createMockUserMessage({ id: 'u1' });
      const assistant = createMockAIMessage({ id: 'a1' });
      const user2 = createMockUserMessage({ id: 'u2' });
      (params.chatBusinessManager.value!.messages as any).value = [user1, assistant, user2];

      const { handleAgentAction } = useToolActions(params);
      await handleAgentAction({ id: 'delete' } as any, [{ ...assistant }] as any);

      expect(params.chatHelper.value!.message.deleteMessages).not.toHaveBeenCalled();
    });

    it('should not delete when AI messages are empty', async () => {
      const params = createParams();
      const user1 = createMockUserMessage({ id: 'u1' });
      (params.chatBusinessManager.value!.messages as any).value = [user1, createMockAIMessage()];

      const { handleAgentAction } = useToolActions(params);
      await handleAgentAction({ id: 'delete' } as any, [] as any);

      expect(params.chatHelper.value!.message.deleteMessages).not.toHaveBeenCalled();
    });

    it('should not delete when the nearest user message has no id', async () => {
      const params = createParams();
      const earlierUser = createMockUserMessage({ id: 'u0' });
      const earlierAssistant = createMockAIMessage({ id: 'a0' });
      const idLessUser = createMockUserMessage({ id: undefined });
      const assistant = createMockAIMessage({ id: 'a1' });
      const tool = { id: 't1', role: 'tool', content: 'tool result' };
      (params.chatBusinessManager.value!.messages as any).value = [
        earlierUser,
        earlierAssistant,
        idLessUser,
        assistant,
        tool,
      ];

      const { handleAgentAction } = useToolActions(params);
      await handleAgentAction({ id: 'delete' } as any, [assistant] as any);

      expect(params.chatHelper.value!.message.deleteMessages).not.toHaveBeenCalled();
    });

    it('should call getSessionFeedbackReasons for like action', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.getSessionFeedbackReasons as any).mockResolvedValue(['reason1']);
      const { handleAgentAction } = useToolActions(params);

      const result = await handleAgentAction({ id: 'like' } as any, [] as any);

      expect(params.chatHelper.value!.session.getSessionFeedbackReasons).toHaveBeenCalledWith(5);
      expect(result).toEqual(['reason1']);
    });

    it('should call getSessionFeedbackReasons for unlike action with rate 0', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.getSessionFeedbackReasons as any).mockResolvedValue(['bad']);
      const { handleAgentAction } = useToolActions(params);

      const result = await handleAgentAction({ id: 'unlike' } as any, [] as any);

      expect(params.chatHelper.value!.session.getSessionFeedbackReasons).toHaveBeenCalledWith(0);
      expect(result).toEqual(['bad']);
    });

    it('should emit agent-action for custom tool ids', async () => {
      const params = createParams();
      const { handleAgentAction } = useToolActions(params);

      const messages = [createMockAIMessage()] as any;
      const tool = { id: 'collect', name: '收藏' };
      await handleAgentAction(tool as any, messages);

      expect(params.emit).toHaveBeenCalledWith('agent-action', tool, messages);
    });

    it('should call onFork for fork action and not emit agent-action', async () => {
      const onFork = vi.fn().mockResolvedValue(undefined);
      const params = createParams({ onFork });
      const { handleAgentAction } = useToolActions(params);

      const messages = [createMockAIMessage()] as any;
      await handleAgentAction({ id: 'fork' } as any, messages);

      expect(onFork).toHaveBeenCalledWith(messages);
      expect(params.emit).not.toHaveBeenCalledWith('agent-action', expect.anything(), expect.anything());
    });
  });

  describe('handleAgentFeedback', () => {
    it('should call postSessionFeedback and emit feedback', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const userMsg = createMockUserMessage({ id: 'u1' });
      const aiMsg = createMockAIMessage({ id: 'a1' });
      (params.chatBusinessManager.value!.messages as any).value = [userMsg, aiMsg];

      const { handleAgentFeedback } = useToolActions(params);

      await handleAgentFeedback({ id: 'like' } as any, [aiMsg] as any, ['helpful'], 'great answer');

      expect(params.chatHelper.value!.session.postSessionFeedback).toHaveBeenCalledWith({
        sessionCode: 'session-1',
        sessionContentIds: ['u1'],
        rate: 5,
        labels: ['helpful'],
        comment: 'great answer',
      });
      expect(params.emit).toHaveBeenCalledWith('feedback', { id: 'like' }, aiMsg, ['helpful'], 'great answer');
    });

    it('should not call postSessionFeedback when chatHelper is null', async () => {
      const params = createParams({ chatHelper: shallowRef(null) });
      const { handleAgentFeedback } = useToolActions(params);

      await handleAgentFeedback({ id: 'like' } as any, [] as any, [], '');
      // Should just log error and return
    });

    it('should not call postSessionFeedback when no session', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = null;
      const { handleAgentFeedback } = useToolActions(params);

      await handleAgentFeedback({ id: 'like' } as any, [] as any, [], '');
      expect(params.chatHelper.value!.session.postSessionFeedback).not.toHaveBeenCalled();
    });
  });

  describe('handleUserAction', () => {
    it('should delete user message and following AI messages', async () => {
      const params = createParams();
      const userMsg = createMockUserMessage({ id: 'u1' });
      const aiMsg1 = createMockAIMessage({ id: 'a1' });
      const aiMsg2 = createMockAIMessage({ id: 'a2' });
      (params.chatBusinessManager.value!.messages as any).value = [userMsg, aiMsg1, aiMsg2];

      const { handleUserAction } = useToolActions(params);
      await handleUserAction({ id: 'delete' } as any, userMsg as any);

      expect(params.chatHelper.value!.message.deleteMessages).toHaveBeenCalledWith([userMsg, aiMsg1, aiMsg2]);
    });

    it('should not delete when the user message is not in the list', async () => {
      const params = createParams();
      const listedUser = createMockUserMessage({ id: 'u1' });
      const missingUser = createMockUserMessage({ id: 'u-missing' });
      (params.chatBusinessManager.value!.messages as any).value = [listedUser, createMockAIMessage()];

      const { handleUserAction } = useToolActions(params);
      await handleUserAction({ id: 'delete' } as any, missingUser as any);

      expect(params.chatHelper.value!.message.deleteMessages).not.toHaveBeenCalled();
    });

    it('should set cite and focusInput for cite action', async () => {
      const params = createParams();
      const { handleUserAction } = useToolActions(params);

      const message = createMockUserMessage({ content: 'my question' });
      await handleUserAction({ id: 'cite' } as any, message as any);

      expect(params.cite.value).toBe('my question');
      expect(params.focusInput).toHaveBeenCalled();
    });
  });

  describe('handleUserInputConfirm', () => {
    it('should call resendMessageWithProperty with correct params', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };

      const { handleUserInputConfirm } = useToolActions(params);

      const message = createMockUserMessage({ id: 'msg-1' });
      await handleUserInputConfirm(message as any, 'new content', [] as any);

      expect(params.chatBusinessManager.value!.resendMessageWithProperty).toHaveBeenCalledWith(
        'msg-1',
        'session-1',
        'new content',
        undefined,
      );
    });

    it('should pass binary content array through to resendMessageWithProperty', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };

      const { handleUserInputConfirm } = useToolActions(params);

      const message = createMockUserMessage({ id: 'msg-1' });
      const content = [
        { type: 'binary', id: 'files/a.pdf', filename: 'a.pdf' },
        { type: 'text', text: '分析这个文件' },
      ];
      await handleUserInputConfirm(message as any, content as any, [] as any);

      expect(params.chatBusinessManager.value!.resendMessageWithProperty).toHaveBeenCalledWith(
        'msg-1',
        'session-1',
        content,
        undefined,
      );
    });

    it('should write new docSchema at property top-level and keep extra.cite/command', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { handleUserInputConfirm } = useToolActions(params);

      const docSchema = [
        [
          {
            type: 'tag',
            data: { type: 'tool', label: '搜索工具', value: 'search_tool', icon: '', description: '' },
          },
        ],
      ];
      const message = createMockUserMessage({
        id: 'msg-1',
        property: { extra: { cite: 'old cite', command: 'summary' }, docSchema: [[{ type: 'text', text: '旧' }]] },
      } as any);

      await handleUserInputConfirm(message as any, 'new content', docSchema as any);

      expect(params.chatBusinessManager.value!.resendMessageWithProperty).toHaveBeenCalledWith(
        'msg-1',
        'session-1',
        'new content',
        {
          extra: { cite: 'old cite', command: 'summary' },
          docSchema,
        },
      );
    });

    it('should drop docSchema when the edited document no longer has tags', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { handleUserInputConfirm } = useToolActions(params);

      const imageDoc = [
        [{ type: 'text', text: '看这张图' }],
        [
          {
            type: 'tag',
            data: { type: 'artifact', label: 'shot.png', value: 'files/shot.png', icon: '', description: '' },
          },
        ],
      ];
      const message = createMockUserMessage({
        id: 'msg-1',
        property: { extra: { command: 'summary' }, docSchema: imageDoc },
      } as any);

      await handleUserInputConfirm(message as any, '看这张图', [[{ type: 'text', text: '看这张图' }]] as any);

      expect(params.chatBusinessManager.value!.resendMessageWithProperty).toHaveBeenCalledWith(
        'msg-1',
        'session-1',
        '看这张图',
        {
          extra: { command: 'summary' },
        },
      );
    });

    it('should resend with no property when docSchema was the only key and the image is removed', async () => {
      const params = createParams();
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { handleUserInputConfirm } = useToolActions(params);

      const imageDoc = [
        [
          {
            type: 'tag',
            data: { type: 'artifact', label: 'shot.png', value: 'files/shot.png', icon: '', description: '' },
          },
        ],
      ];
      const message = createMockUserMessage({
        id: 'msg-1',
        property: { docSchema: imageDoc },
      } as any);

      await handleUserInputConfirm(message as any, '只剩文字', [[{ type: 'text', text: '只剩文字' }]] as any);

      expect(params.chatBusinessManager.value!.resendMessageWithProperty).toHaveBeenCalledWith(
        'msg-1',
        'session-1',
        '只剩文字',
        undefined,
      );
    });

    it('should merge request context without restoring docSchema after the image is removed', async () => {
      const params = createParams({
        getRequestOptions: () => ({ context: { env: 'prod' } }),
      });
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };
      const { handleUserInputConfirm } = useToolActions(params);

      const imageDoc = [
        [
          {
            type: 'tag',
            data: { type: 'artifact', label: 'shot.png', value: 'files/shot.png', icon: '', description: '' },
          },
        ],
      ];
      const message = createMockUserMessage({
        id: 'msg-1',
        property: { docSchema: imageDoc },
      } as any);

      await handleUserInputConfirm(message as any, '只剩文字', [[{ type: 'text', text: '只剩文字' }]] as any);

      expect(params.chatBusinessManager.value!.resendMessageWithProperty).toHaveBeenCalledWith(
        'msg-1',
        'session-1',
        '只剩文字',
        {
          extra: { context: { env: 'prod' } },
        },
      );
    });

    it('should not call resendMessage when no chatHelper', async () => {
      const params = createParams({ chatHelper: shallowRef(null) });
      const { handleUserInputConfirm } = useToolActions(params);

      const message = createMockUserMessage({ id: 'msg-1' });
      await handleUserInputConfirm(message as any, 'content', [] as any);
      // Should just log error and return
    });
  });

  describe('handleUserShortcutConfirm', () => {
    it('should get shortcut and call resendMessageWithProperty', async () => {
      const shortcut = createMockShortcut();
      const property = { extra: { command: 'cmd-1' } };
      const params = createParams({
        getShortcutFromMessage: vi.fn().mockReturnValue(shortcut),
        buildShortcutProperty: vi.fn().mockReturnValue(property),
      });
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };

      const { handleUserShortcutConfirm } = useToolActions(params);

      const message = createMockUserMessage({ id: 'msg-1' });
      const formModel = { input: 'new value' };
      await handleUserShortcutConfirm(message as any, formModel);

      expect(params.getShortcutFromMessage).toHaveBeenCalledWith(message);
      expect(params.buildShortcutProperty).toHaveBeenCalledWith(shortcut, formModel);
      expect(params.chatBusinessManager.value!.resendMessageWithProperty).toHaveBeenCalledWith(
        'msg-1',
        'session-1',
        'new value',
        property,
      );
    });

    it('should not proceed when shortcut is not found', async () => {
      const params = createParams({
        getShortcutFromMessage: vi.fn().mockReturnValue(null),
      });
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };

      const { handleUserShortcutConfirm } = useToolActions(params);

      const message = createMockUserMessage({ id: 'msg-1' });
      await handleUserShortcutConfirm(message as any, {});

      expect(params.chatBusinessManager.value!.resendMessageWithProperty).not.toHaveBeenCalled();
    });

    it('should merge requestOptions.context into shortcut property', async () => {
      const { applyRequestOptionsContext } = await import('../../../utils');
      const shortcut = createMockShortcut();
      const property = { extra: { command: 'cmd-1', context: [{ input: 'hello', __key: 'input' }] } };

      (applyRequestOptionsContext as any).mockReturnValue({
        extra: {
          command: 'cmd-1',
          context: [
            { input: 'hello', __key: 'input' },
            { env: 'prod', __key: 'env' },
          ],
        },
      });

      const params = createParams({
        getShortcutFromMessage: vi.fn().mockReturnValue(shortcut),
        buildShortcutProperty: vi.fn().mockReturnValue(property),
        getRequestOptions: () => ({ context: { env: 'prod' } }),
      });
      (params.chatHelper.value!.session.current as any).value = { sessionCode: 'session-1' };

      const { handleUserShortcutConfirm } = useToolActions(params);

      const message = createMockUserMessage({ id: 'msg-1' });
      await handleUserShortcutConfirm(message as any, { input: 'new value' });

      expect(applyRequestOptionsContext).toHaveBeenCalledWith(property, expect.any(Function));
      expect(params.chatBusinessManager.value!.resendMessageWithProperty).toHaveBeenCalledWith(
        'msg-1',
        'session-1',
        'new value',
        expect.objectContaining({
          extra: expect.objectContaining({
            command: 'cmd-1',
            context: expect.arrayContaining([
              expect.objectContaining({ __key: 'input' }),
              expect.objectContaining({ __key: 'env' }),
            ]),
          }),
        }),
      );
    });
  });

  describe('copyRequestId / agentObservation', () => {
    beforeEach(() => {
      copyMock.mockClear();
    });
    afterEach(() => {
      vi.unstubAllGlobals();
    });

    const template =
      'https://bkmonitor.example.com/?space_uid=bksaas__demo#/trace/home?app_name=bkapp_demo_prod&trace_id={trace_id}';

    it('copies the last non-empty assistant trace_id without looking at observability.enabled', async () => {
      const params = createParams();
      const { handleAgentAction } = useToolActions(params);
      const messages = [createTraceMessage('T1'), createTraceMessage(), createTraceMessage('T2')];

      await handleAgentAction({ id: 'copyRequestId' }, messages);

      expect(copyMock).toHaveBeenCalledWith('T2');
    });

    it('does not copy when no assistant carries a non-empty trace_id', async () => {
      const params = createParams();
      const { handleAgentAction } = useToolActions(params);

      await handleAgentAction({ id: 'copyRequestId' }, [createTraceMessage()]);

      expect(copyMock).not.toHaveBeenCalled();
    });

    it('opens a new tab with only {trace_id} replaced', async () => {
      const open = vi.fn();
      vi.stubGlobal('open', open);
      const params = createParams();
      params.chatHelper.value!.agent.observability.value = {
        enabled: true,
        bkmonitorUrl: 'https://bkmonitor.example.com',
        spaceUid: 'bksaas__demo',
        appName: 'bkapp_demo_prod',
        traceUrlTemplate: template,
      };
      const { handleAgentAction } = useToolActions(params);

      await handleAgentAction({ id: 'agentObservation' }, [createTraceMessage('T1'), createTraceMessage('abc-123')]);

      expect(open).toHaveBeenCalledWith(
        'https://bkmonitor.example.com/?space_uid=bksaas__demo#/trace/home?app_name=bkapp_demo_prod&trace_id=abc-123',
        '_blank',
        'noopener,noreferrer',
      );
    });

    it.each([
      { enabled: false, traceUrlTemplate: template },
      { enabled: true, traceUrlTemplate: 'javascript:alert(1)' },
      { enabled: true, traceUrlTemplate: 'https://bkmonitor.example.com/' },
    ])('rechecks observation eligibility on click: %o', async config => {
      const open = vi.fn();
      vi.stubGlobal('open', open);
      const params = createParams();
      const { observability } = params.chatHelper.value!.agent;
      observability.value = { ...observability.value, ...config };
      const { handleAgentAction } = useToolActions(params);

      await handleAgentAction({ id: 'agentObservation' }, [createTraceMessage('abc')]);

      expect(open).not.toHaveBeenCalled();
    });
  });

  describe('handleStopStreaming', () => {
    it('should delegate to the shared stopGeneration entry', async () => {
      const params = createParams();
      const { handleStopStreaming } = useToolActions(params);

      await handleStopStreaming();

      expect(params.stopGeneration).toHaveBeenCalled();
    });
  });
});
