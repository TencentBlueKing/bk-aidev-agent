import { describe, it, expect, vi, beforeEach } from 'vitest';
import { ref } from 'vue';

import { SessionBusinessManager } from '../session-business-manager';

import type { ISession } from '@blueking/chat-helper';

function createSessionModule(overrides: Record<string, unknown> = {}) {
  const current = ref<ISession | null>(null);
  const list = ref<ISession[]>([]);

  const sessionModule = {
    current,
    list,
    page: ref(0),
    numPages: ref(0),
    count: ref(0),
    hasMore: ref(false),
    getSessions: vi.fn().mockImplementation(async () => {
      // default: no-op, list controlled by tests
    }),
    loadMoreSessions: vi.fn().mockResolvedValue(undefined),
    chooseSession: vi.fn().mockImplementation(async (sessionCode: string) => {
      const target = list.value.find(item => item.sessionCode === sessionCode) ?? null;
      current.value = target;
    }),
    createSession: vi.fn().mockImplementation(async (session: ISession) => {
      const created: ISession = {
        ...session,
        sessionContentCount: session.sessionContentCount ?? 0,
      };
      list.value.unshift(created);
      current.value = created;
    }),
    forkSession: vi.fn(),
    deleteSession: vi.fn(),
    getSession: vi.fn(),
    updateSession: vi.fn().mockImplementation(async (session: ISession) => {
      current.value = { ...(current.value ?? { sessionCode: session.sessionCode, sessionName: '' }), ...session };
      const idx = list.value.findIndex(item => item.sessionCode === session.sessionCode);
      if (idx >= 0) {
        list.value[idx] = { ...list.value[idx], ...session };
      }
    }),
    isCreateLoading: ref(false),
    isCurrentLoading: ref(false),
    isDeleteLoading: ref(false),
    isListLoading: ref(false),
    isLoadingMore: ref(false),
    isUpdateLoading: ref(false),
    ...overrides,
  };

  return sessionModule;
}

describe('SessionBusinessManager.loadRecentSession', () => {
  let sessionModule: ReturnType<typeof createSessionModule>;
  let manager: SessionBusinessManager;

  beforeEach(() => {
    vi.clearAllMocks();
    sessionModule = createSessionModule();
    manager = new SessionBusinessManager(sessionModule as never, null, null, {});
  });

  it('should skip re-initialization when current session already exists', async () => {
    const existingSession: ISession = {
      sessionCode: 'new_session_179123123123',
      sessionName: '新会话',
      sessionContentCount: 0,
    };
    sessionModule.current.value = existingSession;
    sessionModule.list.value = [existingSession];

    await manager.loadRecentSession({ skipLoadSessions: true });

    expect(sessionModule.chooseSession).not.toHaveBeenCalled();
    expect(sessionModule.createSession).not.toHaveBeenCalled();
    expect(sessionModule.getSessions).not.toHaveBeenCalled();
  });

  it('should switch empty recent session without loading messages', async () => {
    sessionModule.list.value = [
      {
        sessionCode: 'empty-session',
        sessionName: '空会话',
        sessionContentCount: 0,
      },
    ];

    await manager.loadRecentSession({ skipLoadSessions: true });

    expect(sessionModule.chooseSession).toHaveBeenCalledWith('empty-session', { loadMessages: false });
    expect(sessionModule.createSession).not.toHaveBeenCalled();
  });

  it('should switch initialSessionCode without loading messages when session is empty', async () => {
    manager = new SessionBusinessManager(sessionModule as never, null, null, {
      initialSessionCode: 'initial-empty',
    });
    sessionModule.list.value = [
      {
        sessionCode: 'initial-empty',
        sessionName: '初始空会话',
        sessionContentCount: 0,
      },
    ];

    await manager.loadRecentSession({ skipLoadSessions: true });

    expect(sessionModule.chooseSession).toHaveBeenCalledWith('initial-empty', { loadMessages: false });
  });

  it('should switch initialSessionCode with message loading when session has content', async () => {
    manager = new SessionBusinessManager(sessionModule as never, null, null, {
      initialSessionCode: 'initial-with-content',
    });
    sessionModule.list.value = [
      {
        sessionCode: 'initial-with-content',
        sessionName: '有内容会话',
        sessionContentCount: 3,
      },
    ];

    await manager.loadRecentSession({ skipLoadSessions: true });

    expect(sessionModule.chooseSession).toHaveBeenCalledWith('initial-with-content', { loadMessages: true });
  });

  it('should switch initialSessionCode with message loading when content count is missing', async () => {
    manager = new SessionBusinessManager(sessionModule as never, null, null, {
      initialSessionCode: 'initial-without-count',
    });
    sessionModule.list.value = [
      {
        sessionCode: 'initial-without-count',
        sessionName: '旧接口会话',
      },
    ];

    await manager.loadRecentSession({ skipLoadSessions: true });

    expect(sessionModule.chooseSession).toHaveBeenCalledWith('initial-without-count', { loadMessages: true });
  });

  // 回归：alwaysCreateNewSession 为 true 时即使最近会话是空会话，也必须真正新建，
  // 不能被「复用空会话」逻辑改写成切换到已有空会话。
  it('should always create a new session when alwaysCreateNewSession is true even if recent session is empty', async () => {
    sessionModule.list.value = [
      {
        sessionCode: 'recent-empty',
        sessionName: '空会话',
        sessionContentCount: 0,
      },
    ];

    await manager.loadRecentSession({ skipLoadSessions: true, alwaysCreateNewSession: true });

    expect(sessionModule.createSession).toHaveBeenCalledTimes(1);
    // 不能复用切换到已有的空会话
    expect(sessionModule.chooseSession).not.toHaveBeenCalledWith('recent-empty', { loadMessages: false });
  });

  // skipLoadSessions 时不应在新建路径里重复拉取会话列表
  it('should not reload sessions when creating during loadRecentSession with skipLoadSessions', async () => {
    sessionModule.list.value = [];

    await manager.loadRecentSession({ skipLoadSessions: true });

    expect(sessionModule.createSession).toHaveBeenCalledTimes(1);
    expect(sessionModule.getSessions).not.toHaveBeenCalled();
  });

  it('should not re-switch after createNewSession when loadRecentSession is called again', async () => {
    sessionModule.list.value = [];

    await manager.loadRecentSession({ skipLoadSessions: true });
    expect(sessionModule.createSession).toHaveBeenCalledTimes(1);
    expect(sessionModule.chooseSession).not.toHaveBeenCalled();

    vi.clearAllMocks();

    await manager.loadRecentSession({ skipLoadSessions: true });

    expect(sessionModule.chooseSession).not.toHaveBeenCalled();
    expect(sessionModule.createSession).not.toHaveBeenCalled();
  });
});

describe('SessionBusinessManager.createSession enableChatSession', () => {
  let sessionModule: ReturnType<typeof createSessionModule>;

  beforeEach(() => {
    vi.clearAllMocks();
    sessionModule = createSessionModule();
  });

  it('should still create a session when agent conversationSettings.enableChatSession is false', async () => {
    const agentModule = {
      handleRole: vi.fn(),
      info: ref({
        conversationSettings: { enableChatSession: false },
      }),
    };
    const manager = new SessionBusinessManager(sessionModule as never, agentModule as never, null, {});

    await manager.createSession({ name: '新会话', sessionCode: 'session-ui-off' });

    expect(sessionModule.createSession).toHaveBeenCalledTimes(1);
  });

  it('should still create a session when constructor config.enableChatSession is false', async () => {
    const manager = new SessionBusinessManager(sessionModule as never, null, null, {
      enableChatSession: false,
    });

    await manager.createSession({ name: '新会话', sessionCode: 'session-config-off' });

    expect(sessionModule.createSession).toHaveBeenCalledTimes(1);
  });

  it('should still create a session on init when history UI is off and alwaysCreateNewSession is true', async () => {
    const agentModule = {
      handleRole: vi.fn(),
      info: ref({
        conversationSettings: { enableChatSession: false },
      }),
    };
    const manager = new SessionBusinessManager(sessionModule as never, agentModule as never, null, {
      enableChatSession: false,
    });
    sessionModule.list.value = [
      {
        sessionCode: 'recent-with-content',
        sessionName: '已有会话',
        sessionContentCount: 2,
      },
    ];

    await manager.loadRecentSession({ skipLoadSessions: true, alwaysCreateNewSession: true });

    expect(sessionModule.createSession).toHaveBeenCalledTimes(1);
    expect(sessionModule.chooseSession).not.toHaveBeenCalled();
  });
});

describe('SessionBusinessManager.createNewSession', () => {
  let sessionModule: ReturnType<typeof createSessionModule>;
  let manager: SessionBusinessManager;

  beforeEach(() => {
    vi.clearAllMocks();
    sessionModule = createSessionModule();
    manager = new SessionBusinessManager(sessionModule as never, null, null, {});
  });

  it('should return null when current session is already empty', async () => {
    const emptySession: ISession = {
      sessionCode: 'current-empty',
      sessionName: '空会话',
      sessionContentCount: 0,
    };
    sessionModule.current.value = emptySession;
    sessionModule.list.value = [emptySession];

    const result = await manager.createNewSession();

    expect(result).toBeNull();
    expect(sessionModule.createSession).not.toHaveBeenCalled();
    expect(sessionModule.chooseSession).not.toHaveBeenCalled();
  });

  it('should switch to latest empty session instead of creating new one', async () => {
    sessionModule.current.value = null;
    sessionModule.list.value = [
      { sessionCode: 'latest-empty', sessionName: '空会话', sessionContentCount: 0 },
      { sessionCode: 'old-session', sessionName: '旧会话', sessionContentCount: 5 },
    ];

    const result = await manager.createNewSession();

    expect(result).toBeNull();
    expect(sessionModule.chooseSession).toHaveBeenCalledWith('latest-empty', { loadMessages: false });
    expect(sessionModule.createSession).not.toHaveBeenCalled();
  });

  it('should create new session when latest session has content', async () => {
    sessionModule.current.value = null;
    sessionModule.list.value = [{ sessionCode: 'has-content', sessionName: '有内容', sessionContentCount: 3 }];

    const result = await manager.createNewSession();

    expect(result).not.toBeNull();
    expect(sessionModule.createSession).toHaveBeenCalled();
    expect(sessionModule.chooseSession).not.toHaveBeenCalled();
  });

  it('should create new session when session list is empty', async () => {
    sessionModule.current.value = null;
    sessionModule.list.value = [];

    const result = await manager.createNewSession();

    expect(result).not.toBeNull();
    expect(sessionModule.createSession).toHaveBeenCalled();
  });

  // 回归：聊天后 sessionContentCount 快照仍为 0，但实时消息列表已有真实内容，
  // 此时应真正新建会话，而不是把当前会话误判为空导致点击无反应。
  it('should create new session when current session has live messages despite stale count', async () => {
    const chattedSession: ISession = {
      sessionCode: 'chatted-session',
      sessionName: '新会话',
      sessionContentCount: 0,
    };
    sessionModule.current.value = chattedSession;
    sessionModule.list.value = [chattedSession];

    const messageModule = { list: ref([{ role: 'user', content: 'hi' }]) };
    manager = new SessionBusinessManager(sessionModule as never, null, null, {}, messageModule as never);

    const result = await manager.createNewSession();

    expect(result).not.toBeNull();
    expect(sessionModule.createSession).toHaveBeenCalled();
    // 不能把刚聊过的当前会话当作空会话复用
    expect(sessionModule.chooseSession).not.toHaveBeenCalledWith('chatted-session', { loadMessages: false });
  });

  // pause 预设消息不算真实内容，仍应按空会话处理
  it('should treat session with only pause messages as empty', async () => {
    const emptySession: ISession = {
      sessionCode: 'pause-only',
      sessionName: '空会话',
      sessionContentCount: 0,
    };
    sessionModule.current.value = emptySession;
    sessionModule.list.value = [emptySession];

    const messageModule = { list: ref([{ role: 'pause', content: 'x', property: { extra: { pause: true } } }]) };
    manager = new SessionBusinessManager(sessionModule as never, null, null, {}, messageModule as never);

    const result = await manager.createNewSession();

    expect(result).toBeNull();
    expect(sessionModule.createSession).not.toHaveBeenCalled();
  });

  it('should pass model to createSession when creating with model option', async () => {
    sessionModule.current.value = null;
    sessionModule.list.value = [{ sessionCode: 'has-content', sessionName: '有内容', sessionContentCount: 3 }];

    await manager.createNewSession({ model: 'deepseek' });

    expect(sessionModule.createSession).toHaveBeenCalledWith(
      expect.objectContaining({
        model: 'deepseek',
        sessionName: '新会话',
      }),
    );
  });

  it('should updateSession before switch when reusing empty session with a different model', async () => {
    sessionModule.current.value = null;
    sessionModule.list.value = [
      { sessionCode: 'latest-empty', sessionName: '空会话', sessionContentCount: 0, model: 'hy3-preview' },
    ];

    const callOrder: string[] = [];
    sessionModule.updateSession.mockImplementation(async (session: ISession) => {
      callOrder.push('updateSession');
      const current = sessionModule.current;
      current.value = { ...(current.value ?? { sessionCode: session.sessionCode, sessionName: '' }), ...session };
      const idx = sessionModule.list.value.findIndex(item => item.sessionCode === session.sessionCode);
      if (idx >= 0) {
        sessionModule.list.value[idx] = { ...sessionModule.list.value[idx], ...session };
      }
    });
    sessionModule.chooseSession.mockImplementation(async (sessionCode: string) => {
      callOrder.push('chooseSession');
      const target = sessionModule.list.value.find(item => item.sessionCode === sessionCode) ?? null;
      sessionModule.current.value = target;
    });

    const result = await manager.createNewSession({ model: 'deepseek' });

    expect(result).toBeNull();
    expect(sessionModule.createSession).not.toHaveBeenCalled();
    expect(sessionModule.updateSession).toHaveBeenCalledWith(
      expect.objectContaining({
        sessionCode: 'latest-empty',
        model: 'deepseek',
      }),
    );
    expect(sessionModule.chooseSession).toHaveBeenCalledWith('latest-empty', { loadMessages: false });
    expect(callOrder).toEqual(['updateSession', 'chooseSession']);
  });

  it('should not updateSession when reusing empty session with same model', async () => {
    sessionModule.current.value = null;
    sessionModule.list.value = [
      { sessionCode: 'latest-empty', sessionName: '空会话', sessionContentCount: 0, model: 'deepseek' },
    ];

    await manager.createNewSession({ model: 'deepseek' });

    expect(sessionModule.updateSession).not.toHaveBeenCalled();
  });
});

describe('SessionBusinessManager model resolution', () => {
  let sessionModule: ReturnType<typeof createSessionModule>;

  beforeEach(() => {
    vi.clearAllMocks();
    sessionModule = createSessionModule();
  });

  it('should use ModelSelectionManager to resolve model into available list', async () => {
    const { ModelSelectionManager } = await import('../model-selection-manager');
    const agentModule = {
      getLlms: vi.fn(),
      models: ref([
        {
          id: 1,
          llm_code: 'hy3-preview',
          llm_name: '混元3',
          llm_type: 'chat.completion',
          max_token_size: 1,
          property: { default: true },
          space_auth_mode: '',
          user_auth_mode: '',
        },
        {
          id: 2,
          llm_code: 'deepseek',
          llm_name: 'DeepSeek',
          llm_type: 'chat.completion',
          max_token_size: 1,
          property: {},
          space_auth_mode: '',
          user_auth_mode: '',
        },
      ]),
    };
    const modelSelection = new ModelSelectionManager(agentModule as never, sessionModule as never);
    await modelSelection.ensureLoaded();

    const manager = new SessionBusinessManager(
      sessionModule as never,
      agentModule as never,
      null,
      {},
      null,
      modelSelection,
    );
    sessionModule.current.value = null;
    sessionModule.list.value = [{ sessionCode: 'has-content', sessionName: '有内容', sessionContentCount: 3 }];

    await manager.createNewSession({ model: 'not-in-list' });

    expect(sessionModule.createSession).toHaveBeenCalledWith(
      expect.objectContaining({
        model: 'hy3-preview',
      }),
    );
  });

  it('should throw ModelUnavailableError when enabled but models are empty', async () => {
    const { ModelSelectionManager, ModelUnavailableError } = await import('../model-selection-manager');
    const agentModule = {
      getLlms: vi.fn().mockResolvedValue([]),
      models: ref([]),
    };
    const modelSelection = new ModelSelectionManager(agentModule as never, sessionModule as never);
    const manager = new SessionBusinessManager(
      sessionModule as never,
      agentModule as never,
      null,
      {},
      null,
      modelSelection,
    );
    sessionModule.current.value = null;
    sessionModule.list.value = [];

    await expect(manager.createSession({ name: '新会话' })).rejects.toThrow(ModelUnavailableError);
    expect(sessionModule.createSession).not.toHaveBeenCalled();
  });
});

describe('SessionBusinessManager pagination', () => {
  let sessionModule: ReturnType<typeof createSessionModule>;
  let manager: SessionBusinessManager;

  beforeEach(() => {
    vi.clearAllMocks();
    sessionModule = createSessionModule();
    manager = new SessionBusinessManager(sessionModule as never, null, null, {});
  });

  it('should call getSessions when loadSessions', async () => {
    await manager.loadSessions();
    expect(sessionModule.getSessions).toHaveBeenCalledTimes(1);
  });

  it('should call loadMoreSessions when loadMoreSessions', async () => {
    await manager.loadMoreSessions();
    expect(sessionModule.loadMoreSessions).toHaveBeenCalledTimes(1);
  });

  it('should expose hasMoreSessions and isLoadingMore from session module', () => {
    sessionModule.hasMore.value = true;
    sessionModule.isLoadingMore.value = true;

    expect(manager.hasMoreSessions.value).toBe(true);
    expect(manager.isLoadingMore.value).toBe(true);
  });
});

describe('SessionBusinessManager.forkSession', () => {
  let sessionModule: ReturnType<typeof createSessionModule>;
  let emit: ReturnType<typeof vi.fn>;
  let manager: SessionBusinessManager;

  beforeEach(() => {
    vi.clearAllMocks();
    sessionModule = createSessionModule();
    emit = vi.fn();
    manager = new SessionBusinessManager(sessionModule as never, null, { emit }, {});
  });

  it('forks the current session and emits session-switched', async () => {
    const source: ISession = { sessionCode: 'a1b2c3d4', sessionName: '排查发布失败' };
    const forked: ISession = { sessionCode: 'e5f6a7b8', sessionName: '排查发布失败(1)' };
    sessionModule.current.value = source;
    sessionModule.forkSession.mockImplementation(async () => {
      sessionModule.list.value.unshift(forked);
      sessionModule.current.value = forked;
      return forked;
    });

    const result = await manager.forkSession(1052);

    expect(sessionModule.forkSession).toHaveBeenCalledWith('a1b2c3d4', 1052);
    expect(result).toEqual(forked);
    expect(emit).toHaveBeenCalledWith('session-switched', { session: forked });
  });

  it('emits session-error and rethrows when there is no current session', async () => {
    await expect(manager.forkSession(1052)).rejects.toThrow('No active session');
    expect(sessionModule.forkSession).not.toHaveBeenCalled();
    expect(emit).toHaveBeenCalledWith(
      'session-error',
      expect.objectContaining({ action: 'fork' }),
    );
  });
});

describe('SessionBusinessManager.getForkContentId', () => {
  const createMessageModule = (local: Array<Record<string, unknown>>, server: Array<Record<string, unknown>>) => {
    const list = ref(local);
    return {
      list,
      syncMessageIds: vi.fn().mockImplementation(async () => {
        for (const item of list.value) {
          const matched = server.find(serverItem => serverItem.messageId && serverItem.messageId === item.messageId);
          if (item.id == null && matched) item.id = matched.id;
        }
        return server;
      }),
    };
  };

  it('uses the persisted id in the group without requesting the server', async () => {
    const sessionModule = createSessionModule();
    sessionModule.current.value = { sessionCode: 's1', sessionName: '会话' };
    const messageModule = createMessageModule([], []);
    const manager = new SessionBusinessManager(sessionModule as never, null, null, {}, messageModule as never);

    await expect(manager.getForkContentId([{ id: 1052 }] as never)).resolves.toBe(1052);
    expect(messageModule.syncMessageIds).not.toHaveBeenCalled();
  });

  it('backfills ids by messageId for a freshly streamed reply', async () => {
    const sessionModule = createSessionModule();
    sessionModule.current.value = { sessionCode: 's1', sessionName: '会话' };
    const messageModule = createMessageModule(
      [{ id: 20, role: 'user' }, { messageId: 'stream-a', role: 'assistant' }],
      [{ id: 20, role: 'user' }, { id: 21, messageId: 'stream-a', role: 'assistant' }],
    );
    const manager = new SessionBusinessManager(sessionModule as never, null, null, {}, messageModule as never);
    const group = [messageModule.list.value[1]];

    await expect(manager.getForkContentId(group as never)).resolves.toBe(21);
    expect(messageModule.syncMessageIds).toHaveBeenCalledWith('s1');
  });

  it('falls back to the last persisted message of the same turn when messageId differs', async () => {
    const sessionModule = createSessionModule();
    sessionModule.current.value = { sessionCode: 's1', sessionName: '会话' };
    const messageModule = createMessageModule(
      [{ id: 20, role: 'user' }, { messageId: 'stream-a', role: 'assistant' }],
      [{ id: 20, role: 'user' }, { id: 21, messageId: 'server-a', role: 'reasoning' }, { id: 22, role: 'assistant' }],
    );
    const manager = new SessionBusinessManager(sessionModule as never, null, null, {}, messageModule as never);
    const group = [messageModule.list.value[1]];

    await expect(manager.getForkContentId(group as never)).resolves.toBe(22);
  });
});

describe('SessionBusinessManager.openForkSource', () => {
  let sessionModule: ReturnType<typeof createSessionModule>;
  let manager: SessionBusinessManager;

  beforeEach(() => {
    vi.clearAllMocks();
    sessionModule = createSessionModule();
    manager = new SessionBusinessManager(sessionModule as never, null, null, {});
  });

  it('switches to the source session when it exists', async () => {
    const source: ISession = { sessionCode: 'a1b2c3d4', sessionName: '排查发布失败', sessionContentCount: 2 };
    sessionModule.list.value = [source];
    sessionModule.current.value = { sessionCode: 'e5f6a7b8', sessionName: '排查发布失败(1)', sessionContentCount: 4 };

    await manager.openForkSource('a1b2c3d4');

    expect(sessionModule.chooseSession).toHaveBeenCalledWith('a1b2c3d4', undefined);
    expect(sessionModule.current.value?.sessionCode).toBe('a1b2c3d4');
    expect(sessionModule.createSession).not.toHaveBeenCalled();
  });

  it('creates a new session when the source session cannot be opened', async () => {
    sessionModule.current.value = { sessionCode: 'e5f6a7b8', sessionName: '排查发布失败(1)', sessionContentCount: 4 };
    sessionModule.list.value = [sessionModule.current.value];
    sessionModule.chooseSession.mockRejectedValue(new Error('会话不存在'));

    await manager.openForkSource('a1b2c3d4');

    expect(sessionModule.createSession).toHaveBeenCalled();
    expect(sessionModule.current.value?.sessionName).toBe('新会话');
  });
});

describe('SessionBusinessManager.canRenameSession', () => {
  let sessionModule: ReturnType<typeof createSessionModule>;

  beforeEach(() => {
    vi.clearAllMocks();
    sessionModule = createSessionModule();
  });

  it('returns false for empty session with sessionContentCount === 0', () => {
    const emptySession: ISession = { sessionCode: 'empty-1', sessionName: '新会话', sessionContentCount: 0 };
    sessionModule.list.value = [emptySession];
    const manager = new SessionBusinessManager(sessionModule as never, null, null, {});

    expect(manager.canRenameSession(emptySession)).toBe(false);
  });

  it('returns true for session with sessionContentCount > 0', () => {
    const session: ISession = { sessionCode: 'chat-1', sessionName: '排查问题', sessionContentCount: 2 };
    sessionModule.list.value = [session];
    const manager = new SessionBusinessManager(sessionModule as never, null, null, {});

    expect(manager.canRenameSession(session)).toBe(true);
  });

  it('returns false for newly created session even when API omits sessionContentCount and after switching away', async () => {
    sessionModule.createSession.mockImplementation(async (session: ISession) => {
      // 模拟后端 POST session/ 未返回 session_content_count
      const created: ISession = { sessionCode: session.sessionCode, sessionName: session.sessionName };
      sessionModule.list.value.unshift(created);
      sessionModule.current.value = created;
    });
    const oldSession: ISession = { sessionCode: 'old-1', sessionName: '旧会话', sessionContentCount: 3 };
    sessionModule.list.value = [oldSession];

    const messageModule = { list: ref([]) };
    const manager = new SessionBusinessManager(sessionModule as never, null, null, {}, messageModule as never);

    await manager.createSession({ sessionCode: 'new-1', name: '新会话' });
    const createdSession = sessionModule.current.value!;
    expect(manager.canRenameSession(createdSession)).toBe(false);

    // 切到旧会话后，新建但未发消息的会话依然不允许重命名
    await manager.switchSession('old-1');
    expect(manager.canRenameSession(createdSession)).toBe(false);
    expect(manager.canRenameSession(oldSession)).toBe(true);
  });

  it('returns true for current session once live messages arrive despite stale sessionContentCount: 0', () => {
    const current: ISession = { sessionCode: 's-live', sessionName: '新会话', sessionContentCount: 0 };
    sessionModule.current.value = current;
    sessionModule.list.value = [current];

    const messageModule = { list: ref<unknown[]>([]) };
    const manager = new SessionBusinessManager(sessionModule as never, null, null, {}, messageModule as never);

    expect(manager.canRenameSession(current)).toBe(false);

    // 仅有 pause 预设消息时仍为空会话
    messageModule.list.value = [{ role: 'pause', content: 'preset', property: { extra: { pause: true } } }];
    expect(manager.canRenameSession(current)).toBe(false);

    // 发出真实用户消息后立即允许重命名
    messageModule.list.value = [{ role: 'user', content: 'hello' }];
    expect(manager.canRenameSession(current)).toBe(true);
  });

  it('keeps session renameable after markSessionHasContent even when switched away before list refresh', async () => {
    const sessionA: ISession = { sessionCode: 's-a', sessionName: '新会话', sessionContentCount: 0 };
    const sessionB: ISession = { sessionCode: 's-b', sessionName: '旧会话', sessionContentCount: 2 };
    sessionModule.current.value = sessionA;
    sessionModule.list.value = [sessionA, sessionB];

    const manager = new SessionBusinessManager(sessionModule as never, null, null, {});
    expect(manager.canRenameSession(sessionA)).toBe(false);

    manager.markSessionHasContent('s-a');
    await manager.switchSession('s-b');

    expect(manager.canRenameSession(sessionA)).toBe(true);
  });

  it('returns true conservatively for historical session when backend omits sessionContentCount', () => {
    const legacySession: ISession = { sessionCode: 'legacy-1', sessionName: '历史会话' };
    sessionModule.list.value = [legacySession];
    const manager = new SessionBusinessManager(sessionModule as never, null, null, {});

    expect(manager.canRenameSession(legacySession)).toBe(true);
  });

  it('clears local tracking sets after loadSessions fetches fresh counts from backend', async () => {
    const sessionA: ISession = { sessionCode: 's-a', sessionName: '新会话', sessionContentCount: 0 };
    sessionModule.list.value = [sessionA];
    const manager = new SessionBusinessManager(sessionModule as never, null, null, {});

    manager.markSessionHasContent('s-a');
    expect(manager.canRenameSession(sessionA)).toBe(true);

    // 模拟刷新列表后服务端返回最新快照为 0（例如消息被清空）
    await manager.loadSessions();
    expect(manager.canRenameSession(sessionA)).toBe(false);
  });
});
