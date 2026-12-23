import { shallowRef } from 'vue';

import { describe, expect, it, vi } from 'vitest';

import {
  createErrorReporterParams,
  createMockChatHelper,
  createMockEmit,
  createMockSessionBusinessManager,
} from '../../../__tests__/helpers';
import { useForkSession } from '../use-fork-session';

import type { UseForkSessionParams } from '../use-fork-session';
import type { Message, MessageForkInfo } from '@blueking/chat-x';

function createParams(overrides: Partial<UseForkSessionParams> = {}): UseForkSessionParams {
  const emit = overrides.emit ?? createMockEmit();
  const manager = createMockSessionBusinessManager();
  manager.currentSession.value = { sessionCode: 'original', sessionName: '原会话' };
  return {
    emit,
    reportError: createErrorReporterParams(emit).reportError,
    chatHelper: shallowRef(createMockChatHelper()),
    sessionBusinessManager: shallowRef(manager),
    exitShareMode: vi.fn(),
    clearCite: vi.fn(),
    ...overrides,
  };
}

describe('useForkSession', () => {
  it('forks from the persisted content id and emits session-switched', async () => {
    const params = createParams();
    const forked = { sessionCode: 'e5f6a7b8', sessionName: '排查发布失败(1)' };
    const manager = params.sessionBusinessManager.value!;
    vi.mocked(manager.forkSession).mockImplementation(async () => {
      manager.currentSession.value = forked;
      return forked;
    });
    vi.mocked(manager.getForkContentId).mockResolvedValue(1052);
    const { forkFromMessages } = useForkSession(params);
    const messages = [{ messageId: 'stream-1', role: 'assistant' }] as unknown as Message[];

    await forkFromMessages(messages);

    expect(params.sessionBusinessManager.value!.getForkContentId).toHaveBeenCalledWith(messages);
    expect(params.exitShareMode).toHaveBeenCalled();
    expect(params.clearCite).toHaveBeenCalled();
    expect(params.sessionBusinessManager.value!.forkSession).toHaveBeenCalledWith(1052);
    expect(params.emit).toHaveBeenCalledWith('session-switched', forked);
  });

  it('不允许分叉时不查询消息 ID', async () => {
    const params = createParams();
    params.chatHelper.value!.agent.info.value = { capabilities: { sessionFork: false } };
    await useForkSession(params).forkFromMessages([]);
    expect(params.sessionBusinessManager.value!.getForkContentId).not.toHaveBeenCalled();
  });

  it.each(['关闭能力', '切换会话', '替换 helper', '替换 manager'])(
    '等待消息 ID 期间%s，不能创建分支或改动当前界面',
    async change => {
      const params = createParams();
      const manager = params.sessionBusinessManager.value!;
      vi.mocked(manager.getForkContentId).mockResolvedValue(1052);
      const pending = useForkSession(params).forkFromMessages([{ role: 'assistant' }] as Message[]);
      expect(manager.getForkContentId).toHaveBeenCalledTimes(1);

      if (change === '关闭能力') {
        params.chatHelper.value!.agent.info.value = { capabilities: { sessionFork: false } };
      } else if (change === '切换会话') {
        manager.currentSession.value = { sessionCode: 'other', sessionName: '其他会话' };
      } else if (change === '替换 helper') {
        params.chatHelper.value = createMockChatHelper();
      } else {
        const replacement = createMockSessionBusinessManager();
        replacement.currentSession.value = manager.currentSession.value;
        params.sessionBusinessManager.value = replacement;
      }
      await pending;

      expect(manager.forkSession).not.toHaveBeenCalled();
      expect(params.sessionBusinessManager.value!.forkSession).not.toHaveBeenCalled();
      expect(params.exitShareMode).not.toHaveBeenCalled();
      expect(params.clearCite).not.toHaveBeenCalled();
      expect(params.emit).not.toHaveBeenCalled();
    },
  );

  it('does not fork when no persisted content id can be resolved', async () => {
    const params = createParams();
    const { forkFromMessages } = useForkSession(params);

    await forkFromMessages([{ id: 'assistant-tmp', role: 'assistant' }] as Message[]);

    expect(params.sessionBusinessManager.value!.forkSession).not.toHaveBeenCalled();
    expect(params.exitShareMode).not.toHaveBeenCalled();
    expect(params.emit).not.toHaveBeenCalled();
  });

  it('reports an error when resolving the content id fails', async () => {
    const params = createParams();
    (params.sessionBusinessManager.value!.getForkContentId as ReturnType<typeof vi.fn>).mockRejectedValue(
      new Error('network'),
    );
    const { forkFromMessages } = useForkSession(params);

    await forkFromMessages([{ role: 'assistant' }] as Message[]);

    expect(params.sessionBusinessManager.value!.forkSession).not.toHaveBeenCalled();
    expect(params.emit).toHaveBeenCalledWith('error', expect.any(Error));
  });

  it('opens the source session even when fork creation is disabled', async () => {
    const params = createParams();
    params.chatHelper.value!.agent.info.value = { capabilities: { sessionFork: false } };
    const source = { sessionCode: 'a1b2c3d4', sessionName: '排查发布失败' };
    params.sessionBusinessManager.value!.currentSession.value = source;
    const { handleForkSourceClick } = useForkSession(params);
    const forkInfo: MessageForkInfo = {
      source_session_code: 'a1b2c3d4',
      source_content_id: 1052,
    };

    await handleForkSourceClick(forkInfo);

    expect(params.sessionBusinessManager.value!.openForkSource).toHaveBeenCalledWith('a1b2c3d4');
    expect(params.emit).toHaveBeenCalledWith('session-switched', source);
  });
});
