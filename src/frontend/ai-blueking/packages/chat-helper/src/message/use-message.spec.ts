/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 */
import { ref } from 'vue';
import { describe, expect, it, vi } from 'vitest';

import { MessageRole, MessageStatus } from './type';
import { useMessage } from './use-message';

import type { IMediatorModule } from '../mediator';
import type { IMessage } from './type';

describe('useMessage.syncMessageIds', () => {
  it('backfills missing ids by messageId without replacing the list', async () => {
    const server = [
      { id: '20', messageId: 'user-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'hi' },
      { id: '21', messageId: 'stream-a', role: MessageRole.Assistant, status: MessageStatus.Complete, content: 'ok' },
    ] as IMessage[];
    const mediator = {
      http: { message: { getMessages: vi.fn().mockResolvedValue(server) } },
    } as unknown as IMediatorModule;
    const message = useMessage(mediator);
    message.list.value = [
      { id: '20', messageId: 'user-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'hi' },
      { messageId: 'stream-a', role: MessageRole.Assistant, status: MessageStatus.Complete, content: 'ok' },
      { messageId: 'stream-b', role: MessageRole.Assistant, status: MessageStatus.Complete, content: 'extra' },
    ] as IMessage[];
    const listRef = message.list.value;

    const result = await message.syncMessageIds('s1');

    expect(mediator.http?.message.getMessages).toHaveBeenCalledWith('s1');
    expect(result).toBe(server);
    expect(message.list.value).toBe(listRef);
    expect(message.list.value[1].id).toBe('21');
    expect(message.list.value[2].id).toBeUndefined();
  });
});

describe('useMessage.clearMessages / deleteMessages (R2 P1)', () => {
  it('清空会话 A 在途时切到会话 B 并加载 B 消息，A 删除完成后不得清空 B 的消息且事件携带 sessionCode=A', async () => {
    let resolveDelete!: () => void;
    const batchDeleteMessages = vi.fn(
      () =>
        new Promise<void>(resolve => {
          resolveDelete = resolve;
        }),
    );
    const messagesB = [
      { id: 'b-1', messageId: 'mb-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'B问', sessionCode: 'session-B' },
      { id: 'b-2', messageId: 'mb-2', role: MessageRole.Assistant, status: MessageStatus.Complete, content: 'B答', sessionCode: 'session-B' },
    ] as IMessage[];
    const getMessages = vi.fn().mockResolvedValue(messagesB);
    const currentSession = { value: { sessionCode: 'session-A' } };
    const mediator = {
      http: { message: { batchDeleteMessages, getMessages } },
      session: { current: currentSession },
    } as unknown as IMediatorModule;

    const message = useMessage(mediator);
    message.list.value = [
      { id: 'a-1', messageId: 'ma-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'A问', sessionCode: 'session-A' },
    ] as IMessage[];

    const clearingA = message.clearMessages();
    expect(batchDeleteMessages).toHaveBeenCalledWith(['a-1']);
    expect(message.list.value).toEqual([]);

    // 切到会话 B 并拉取 B 的历史消息
    currentSession.value = { sessionCode: 'session-B' };
    await message.getMessages('session-B');
    expect(message.list.value.map(item => item.id)).toEqual(['b-1', 'b-2']);

    // A 的删除请求此时完成：不得清空 B 的列表，且 clearedMessagesEvent 仅指向 session-A
    resolveDelete();
    await clearingA;

    expect(message.list.value.map(item => item.id)).toEqual(['b-1', 'b-2']);
    expect(message.clearedMessagesEvent.value).toEqual({
      seq: 1,
      sessionCode: 'session-A',
    });
  });

  it('清空会话 A 失败回滚时若已切到会话 B，不得把 A 的旧消息写回 B', async () => {
    let rejectDelete!: (error: Error) => void;
    const batchDeleteMessages = vi.fn(
      () =>
        new Promise<void>((_, reject) => {
          rejectDelete = reject;
        }),
    );
    const messagesB = [
      { id: 'b-1', messageId: 'mb-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'B问', sessionCode: 'session-B' },
    ] as IMessage[];
    const getMessages = vi.fn().mockResolvedValue(messagesB);
    const currentSession = { value: { sessionCode: 'session-A' } };
    const mediator = {
      http: { message: { batchDeleteMessages, getMessages } },
      session: { current: currentSession },
    } as unknown as IMediatorModule;

    const message = useMessage(mediator);
    message.list.value = [
      { id: 'a-1', messageId: 'ma-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'A问', sessionCode: 'session-A' },
    ] as IMessage[];

    const clearingA = message.clearMessages();
    currentSession.value = { sessionCode: 'session-B' };
    await message.getMessages('session-B');

    rejectDelete(new Error('delete failed'));
    await expect(clearingA).rejects.toThrow('delete failed');
    expect(message.list.value.map(item => item.id)).toEqual(['b-1']);
    expect(message.clearedMessagesEvent.value.seq).toBe(0);
  });

  it('清空会话 A 期间同会话有新消息到达时，删除成功不误清该新消息；删除失败回滚时同时保留原消息与新消息', async () => {
    // 子场景 1：删除成功不误清新消息
    let resolveDelete!: () => void;
    const batchDeleteMessages = vi.fn(
      () =>
        new Promise<void>(resolve => {
          resolveDelete = resolve;
        }),
    );
    const currentSession = { value: { sessionCode: 'session-A' } };
    const mediator = {
      http: { message: { batchDeleteMessages } },
      session: { current: currentSession },
    } as unknown as IMediatorModule;

    const message = useMessage(mediator);
    message.list.value = [
      { id: 'a-1', messageId: 'ma-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'A旧', sessionCode: 'session-A' },
    ] as IMessage[];

    const clearing = message.clearMessages();
    message.plusMessage({
      id: 'a-new',
      messageId: 'ma-new',
      role: MessageRole.User,
      status: MessageStatus.Complete,
      content: 'A新',
      sessionCode: 'session-A',
    } as IMessage);

    resolveDelete();
    await clearing;
    expect(message.list.value.map(item => item.id)).toEqual(['a-new']);

    // 子场景 2：删除失败回滚时既恢复旧消息也保留期间新到达的消息
    let rejectDelete!: (error: Error) => void;
    batchDeleteMessages.mockImplementationOnce(
      () =>
        new Promise<void>((_, reject) => {
          rejectDelete = reject;
        }),
    );
    const clearingFail = message.clearMessages();
    message.plusMessage({
      id: 'a-new-2',
      messageId: 'ma-new-2',
      role: MessageRole.User,
      status: MessageStatus.Complete,
      content: 'A新2',
      sessionCode: 'session-A',
    } as IMessage);

    rejectDelete(new Error('network error'));
    await expect(clearingFail).rejects.toThrow('network error');
    expect(message.list.value.map(item => item.id)).toEqual(['a-new', 'a-new-2']);
  });

  it('R3 P1: session.current 已切到 B 但 B 消息尚未加载时，clearMessages 不得发送 A 的删除 ID 或发出错误清空事件', async () => {
    const batchDeleteMessages = vi.fn().mockResolvedValue(undefined);
    const messagesA = [
      // 故意不带 sessionCode，验证 getMessages 绑定的 listOwnerSessionCode 归属拦截
      { id: 'a-1', messageId: 'ma-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'A问' },
    ] as IMessage[];
    const getMessages = vi.fn().mockResolvedValue(messagesA);
    const currentSession = { value: { sessionCode: 'session-A' } as { sessionCode: string } | null };
    const mediator = {
      http: { message: { batchDeleteMessages, getMessages } },
      session: { current: currentSession },
    } as unknown as IMediatorModule;

    const message = useMessage(mediator);
    await message.getMessages('session-A');
    expect(message.list.value.map(item => item.id)).toEqual(['a-1']);

    // current 切换到 B，但 B 的 getMessages 尚未返回
    currentSession.value = { sessionCode: 'session-B' };
    await message.clearMessages();

    expect(batchDeleteMessages).not.toHaveBeenCalled();
    expect(message.list.value.map(item => item.id)).toEqual(['a-1']);
    expect(message.clearedMessagesEvent.value.seq).toBe(0);

    // 直接写入带 sessionCode='session-A' 的行但 current='session-B' 同样拦截
    message.list.value = [
      { id: 'a-2', messageId: 'ma-2', role: MessageRole.User, status: MessageStatus.Complete, content: 'A2', sessionCode: 'session-A' },
    ] as IMessage[];
    await message.clearMessages();
    expect(batchDeleteMessages).not.toHaveBeenCalled();
    expect(message.clearedMessagesEvent.value.seq).toBe(0);

    // 切回 A 后正常清空，事件精确归属 session-A
    currentSession.value = { sessionCode: 'session-A' };
    await message.clearMessages();
    expect(batchDeleteMessages).toHaveBeenCalledWith(['a-2']);
    expect(message.clearedMessagesEvent.value).toEqual({ seq: 1, sessionCode: 'session-A' });
  });

  it('R3 P2-1: 会话 A 删除消息在途时，A 作为最后一个会话被删除（current=null 且 list=[]），旧删除失败不得把 A 消息回滚回来', async () => {
    let rejectDelete!: (error: Error) => void;
    const batchDeleteMessages = vi.fn(
      () =>
        new Promise<void>((_, reject) => {
          rejectDelete = reject;
        }),
    );
    const currentSession = { value: { sessionCode: 'session-A' } as { sessionCode: string } | null };
    const mediator = {
      http: { message: { batchDeleteMessages } },
      session: { current: currentSession },
    } as unknown as IMediatorModule;

    const message = useMessage(mediator);
    message.list.value = [
      { id: 'a-1', messageId: 'ma-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'A问', sessionCode: 'session-A' },
    ] as IMessage[];

    const deleting = message.deleteMessages([...message.list.value]);
    expect(message.list.value).toEqual([]);

    // 模拟 batchDeleteSessions 删除最后一个会话：current 置为 null 并直接置空 list
    currentSession.value = null;
    message.list.value = [];

    rejectDelete(new Error('delete rejected'));
    await expect(deleting).rejects.toThrow('delete rejected');
    expect(message.list.value).toEqual([]);
  });

  it('R3 P2-2: 清空会话 A 在途期间同会话刷新拉回旧行与新行，删除成功后仅收敛掉已删旧行并保留新行', async () => {
    let resolveDelete!: () => void;
    const batchDeleteMessages = vi.fn(
      () =>
        new Promise<void>(resolve => {
          resolveDelete = resolve;
        }),
    );
    const initialA = [
      { id: 'a-1', messageId: 'ma-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'A旧' },
    ] as IMessage[];
    const refreshedA = [
      // 服务端尚未落盘删除，返回全新对象引用的旧行 a-1 + 新行 new-1
      { id: 'a-1', messageId: 'ma-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'A旧' },
      { id: 'new-1', messageId: 'mnew-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'A新' },
    ] as IMessage[];
    const getMessages = vi.fn().mockResolvedValueOnce(initialA).mockResolvedValueOnce(refreshedA);
    const currentSession = { value: { sessionCode: 'session-A' } };
    const mediator = {
      http: { message: { batchDeleteMessages, getMessages } },
      session: { current: currentSession },
    } as unknown as IMediatorModule;

    const message = useMessage(mediator);
    await message.getMessages('session-A');

    const clearingA = message.clearMessages();
    expect(batchDeleteMessages).toHaveBeenCalledWith(['a-1']);

    // 删除在途期间同会话刷新拉回 ['a-1', 'new-1']
    await message.getMessages('session-A');
    expect(message.list.value.map(item => item.id)).toEqual(['a-1', 'new-1']);

    // 删除成功后收敛掉已删旧行 a-1，保留新行 new-1
    resolveDelete();
    await clearingA;
    expect(message.list.value.map(item => item.id)).toEqual(['new-1']);
    expect(message.clearedMessagesEvent.value).toEqual({ seq: 1, sessionCode: 'session-A' });
  });
});

const deferred = <T = void>() => {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
};

const userRow = (id: string, extra: Partial<IMessage> = {}): IMessage =>
  ({
    id,
    messageId: `m-${id}`,
    role: MessageRole.User,
    status: MessageStatus.Complete,
    content: id,
    ...extra,
  }) as IMessage;

const assistantRow = (id: string, extra: Partial<IMessage> = {}): IMessage =>
  ({
    id,
    messageId: `m-${id}`,
    role: MessageRole.Assistant,
    status: MessageStatus.Complete,
    content: id,
    ...extra,
  }) as IMessage;

const idsOf = (messages: IMessage[]) => messages.map(item => item.id);

describe('transcript provenance and concurrent deletion', () => {
  describe('provenance', () => {
    it('GET A with untagged rows then current B before B GET: clear is a no-op and subset rejects', async () => {
      const batchDeleteMessages = vi.fn().mockResolvedValue(undefined);
      const getMessages = vi.fn().mockResolvedValue([userRow('a-1')]);
      const current = ref({ sessionCode: 'session-A' } as { sessionCode: string } | null);
      const message = useMessage({
        http: { message: { batchDeleteMessages, getMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      await message.getMessages('session-A');
      current.value = { sessionCode: 'session-B' };

      await message.clearMessages();
      expect(batchDeleteMessages).not.toHaveBeenCalled();
      expect(message.clearedMessagesEvent.value.seq).toBe(0);

      await expect(message.deleteMessages([...message.list.value])).rejects.toThrow();
      expect(batchDeleteMessages).not.toHaveBeenCalled();
      expect(idsOf(message.list.value)).toEqual(['a-1']);
    });

    it('external untagged / mixed / conflicting tags cannot authorize a wrong-session payload or event', async () => {
      const batchDeleteMessages = vi.fn().mockResolvedValue(undefined);
      const current = ref({ sessionCode: 'session-A' } as { sessionCode: string } | null);
      const message = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current },
      } as unknown as IMediatorModule);

      message.list.value = [userRow('untagged')];
      await message.clearMessages();
      expect(batchDeleteMessages).not.toHaveBeenCalled();

      message.list.value = [userRow('a', { sessionCode: 'session-A' }), userRow('plain')];
      await message.clearMessages();
      expect(batchDeleteMessages).not.toHaveBeenCalled();

      message.list.value = [
        userRow('a', { sessionCode: 'session-A' }),
        userRow('b', { sessionCode: 'session-B' }),
      ];
      await message.clearMessages();
      expect(batchDeleteMessages).not.toHaveBeenCalled();
      expect(message.clearedMessagesEvent.value.seq).toBe(0);
    });

    it('owned empty transcript emits once; unbound empty during switch does nothing', async () => {
      const batchDeleteMessages = vi.fn().mockResolvedValue(undefined);
      const getMessages = vi.fn().mockResolvedValue([]);
      const current = ref({ sessionCode: 'session-A' } as { sessionCode: string } | null);
      const message = useMessage({
        http: { message: { batchDeleteMessages, getMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      await message.getMessages('session-A');
      expect(message.list.value).toEqual([]);

      await message.clearMessages();
      expect(batchDeleteMessages).not.toHaveBeenCalled();
      expect(message.clearedMessagesEvent.value).toEqual({ seq: 1, sessionCode: 'session-A' });

      current.value = { sessionCode: 'session-B' };
      message.list.value = [];
      await message.clearMessages();
      expect(message.clearedMessagesEvent.value.seq).toBe(1);
    });

    it('external replacement then modify cannot restore old rows; replacement away/back to the same ref is ignored', async () => {
      const deleteOp = deferred();
      const batchDeleteMessages = vi.fn(() => deleteOp.promise);
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      const original = [userRow('a', { sessionCode: 'session-A' })];
      message.list.value = original;
      const clearing = message.clearMessages();
      expect(idsOf(message.list.value)).toEqual([]);

      const replacement = [userRow('new', { sessionCode: 'session-A' })];
      message.list.value = replacement;
      message.modifyMessage({ ...replacement[0], content: 'edited' });

      deleteOp.reject(new Error('delete failed'));
      await expect(clearing).rejects.toThrow('delete failed');
      expect(idsOf(message.list.value)).toEqual(['new']);

      message.list.value = original;
      expect(idsOf(message.list.value)).toEqual(['a']);
      message.list.value = replacement;
      expect(idsOf(message.list.value)).toEqual(['new']);
    });
  });

  describe('subset', () => {
    it('delete [copy(u1), a1] sends only u1 and keeps [u2, a2]', async () => {
      const batchDeleteMessages = vi.fn().mockResolvedValue(undefined);
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      const u1 = userRow('u1', { sessionCode: 'session-A' });
      const a1 = assistantRow('a1', { sessionCode: 'session-A' });
      const u2 = userRow('u2', { sessionCode: 'session-A' });
      const a2 = assistantRow('a2', { sessionCode: 'session-A' });
      message.list.value = [u1, a1, u2, a2];

      await message.deleteMessages([{ ...u1 }, a1]);
      expect(batchDeleteMessages).toHaveBeenCalledTimes(1);
      expect(batchDeleteMessages).toHaveBeenCalledWith(['u1']);
      expect(idsOf(message.list.value)).toEqual(['u2', 'a2']);
      expect(message.clearedMessagesEvent.value.seq).toBe(0);
    });

    it('failed subset restores captured rows at original positions with later edits and appends intact', async () => {
      const deleteOp = deferred();
      const batchDeleteMessages = vi.fn(() => deleteOp.promise);
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      const u1 = userRow('u1', { sessionCode: 'session-A' });
      const a1 = assistantRow('a1', { sessionCode: 'session-A' });
      const u2 = userRow('u2', { sessionCode: 'session-A' });
      const a2 = assistantRow('a2', { sessionCode: 'session-A' });
      message.list.value = [u1, a1, u2, a2];

      const deleting = message.deleteMessages([{ ...u1 }, a1]);
      message.modifyMessage({ ...u2, content: 'u2-edited' });
      message.plusMessage(userRow('u3', { sessionCode: 'session-A' }));

      deleteOp.reject(new Error('subset failed'));
      await expect(deleting).rejects.toThrow('subset failed');
      expect(idsOf(message.list.value)).toEqual(['u1', 'a1', 'u2', 'a2', 'u3']);
      expect(message.list.value[2].content).toBe('u2-edited');
    });

    it('rejects missing, temp, copied cross-owner, conflicting keys, duplicates still send once, assistant-only is a no-op', async () => {
      const batchDeleteMessages = vi.fn().mockResolvedValue(undefined);
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      const u1 = userRow('u1', { sessionCode: 'session-A' });
      const a1 = assistantRow('a1', { sessionCode: 'session-A' });
      message.list.value = [u1, a1];

      await expect(message.deleteMessages([userRow('missing', { sessionCode: 'session-A' })])).rejects.toThrow();
      await expect(
        message.deleteMessages([userRow('temp_1', { id: 'temp_abc', sessionCode: 'session-A' })]),
      ).rejects.toThrow();
      await expect(
        message.deleteMessages([{ ...u1, sessionCode: 'session-B' }]),
      ).rejects.toThrow();
      await expect(
        message.deleteMessages([{ ...u1, id: 'u1', messageId: 'm-a1' }]),
      ).rejects.toThrow();
      await message.deleteMessages([a1]);
      expect(batchDeleteMessages).not.toHaveBeenCalled();
      expect(idsOf(message.list.value)).toEqual(['u1', 'a1']);

      await message.deleteMessages([u1, { ...u1 }, u1]);
      expect(batchDeleteMessages).toHaveBeenCalledTimes(1);
      expect(batchDeleteMessages).toHaveBeenCalledWith(['u1']);
    });
  });

  describe('concurrent reads', () => {
    const runReadVsDelete = async (mode: 'clear' | 'subset', resolveDeleteFirst: boolean, startGetFirst: boolean) => {
      const deleteOp = deferred();
      const getOp = deferred<IMessage[]>();
      const batchDeleteMessages = vi.fn(() => deleteOp.promise);
      const initial = [userRow('deleted'), userRow('survivor')];
      const getMessages = vi
        .fn()
        .mockResolvedValueOnce(initial)
        .mockImplementationOnce(() => getOp.promise);
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { batchDeleteMessages, getMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      await message.getMessages('session-A');
      const stale = [userRow('deleted'), userRow('survivor'), userRow('new')];

      let mutating: Promise<void>;
      if (startGetFirst) {
        const refreshing = message.getMessages('session-A');
        mutating = mode === 'clear' ? message.clearMessages() : message.deleteMessages([message.list.value[0]]);
        if (resolveDeleteFirst) {
          deleteOp.resolve();
          await mutating;
          getOp.resolve(stale);
          await refreshing;
        } else {
          getOp.resolve(stale);
          await refreshing;
          deleteOp.resolve();
          await mutating;
        }
      } else {
        mutating = mode === 'clear' ? message.clearMessages() : message.deleteMessages([message.list.value[0]]);
        const refreshing = message.getMessages('session-A');
        if (resolveDeleteFirst) {
          deleteOp.resolve();
          await mutating;
          getOp.resolve(stale);
          await refreshing;
        } else {
          getOp.resolve(stale);
          await refreshing;
          deleteOp.resolve();
          await mutating;
        }
      }
      return { message, batchDeleteMessages };
    };

    it.each([
      [true, true],
      [true, false],
      [false, true],
      [false, false],
    ] as const)('subset four GET/DELETE orders deleteFirst=%s getFirst=%s leave [survivor, new]', async (deleteFirst, getFirst) => {
      const { message, batchDeleteMessages } = await runReadVsDelete('subset', deleteFirst, getFirst);
      expect(batchDeleteMessages).toHaveBeenCalledWith(['deleted']);
      expect(idsOf(message.list.value)).toEqual(['survivor', 'new']);
      expect(message.clearedMessagesEvent.value.seq).toBe(0);
    });

    it.each([
      [true, true],
      [true, false],
      [false, true],
      [false, false],
    ] as const)('clear four GET/DELETE orders deleteFirst=%s getFirst=%s leave [new]', async (deleteFirst, getFirst) => {
      const { message, batchDeleteMessages } = await runReadVsDelete('clear', deleteFirst, getFirst);
      expect(batchDeleteMessages.mock.calls[0][0]).toEqual(expect.arrayContaining(['deleted', 'survivor']));
      expect(idsOf(message.list.value)).toEqual(['new']);
      expect(message.clearedMessagesEvent.value).toEqual({ seq: 1, sessionCode: 'session-A' });
    });

    it('failed DELETE never masks a later GET; a GET started after success is a fresh server read', async () => {
      const deleteOp = deferred();
      const batchDeleteMessages = vi.fn(() => deleteOp.promise);
      const getMessages = vi
        .fn()
        .mockResolvedValueOnce([userRow('a-1')])
        .mockResolvedValueOnce([userRow('a-1'), userRow('new')])
        .mockResolvedValueOnce([userRow('fresh')]);
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { batchDeleteMessages, getMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      await message.getMessages('session-A');
      const clearing = message.clearMessages();
      deleteOp.reject(new Error('delete failed'));
      await expect(clearing).rejects.toThrow('delete failed');
      await message.getMessages('session-A');
      expect(idsOf(message.list.value)).toEqual(['a-1', 'new']);

      const successDelete = deferred();
      batchDeleteMessages.mockImplementationOnce(() => successDelete.promise);
      const secondClear = message.clearMessages();
      successDelete.resolve();
      await secondClear;
      await message.getMessages('session-A');
      expect(idsOf(message.list.value)).toEqual(['fresh']);
    });

    it('newer GET wins in either resolution order and preserves appends/edits made during the winning GET', async () => {
      const first = deferred<IMessage[]>();
      const second = deferred<IMessage[]>();
      const getMessages = vi
        .fn()
        .mockImplementationOnce(() => first.promise)
        .mockImplementationOnce(() => second.promise);
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { getMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      const firstGet = message.getMessages('session-A');
      expect(message.isListLoading.value).toBe(true);
      const secondGet = message.getMessages('session-A');
      message.plusMessage(userRow('local', { sessionCode: 'session-A' }));
      second.resolve([userRow('server')]);
      first.resolve([userRow('stale')]);
      await Promise.allSettled([firstGet, secondGet]);
      expect(idsOf(message.list.value)).toEqual(['server', 'local']);
      expect(message.isListLoading.value).toBe(false);
    });
  });

  describe('overlapping mutations', () => {
    it('two disjoint subset batches never resurrect each other in either completion order', async () => {
      const firstOp = deferred();
      const secondOp = deferred();
      const calls: Array<string[]> = [];
      const batchDeleteMessages = vi.fn((ids: string[]) => {
        calls.push(ids);
        return calls.length === 1 ? firstOp.promise : secondOp.promise;
      });
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      message.list.value = [
        userRow('u1', { sessionCode: 'session-A' }),
        userRow('u2', { sessionCode: 'session-A' }),
        userRow('u3', { sessionCode: 'session-A' }),
      ];
      const first = message.deleteMessages([message.list.value[0]]);
      const second = message.deleteMessages([message.list.value[0]]);
      expect(calls).toEqual([['u1'], ['u2']]);

      firstOp.resolve();
      await first;
      expect(idsOf(message.list.value)).toEqual(['u3']);
      secondOp.reject(new Error('second failed'));
      await expect(second).rejects.toThrow('second failed');
      expect(idsOf(message.list.value)).toEqual(['u2', 'u3']);
    });

    it('repeated copied subset joins one HTTP; partial overlap only sends the uncovered user id', async () => {
      const firstOp = deferred();
      const secondOp = deferred();
      const calls: Array<string[]> = [];
      const batchDeleteMessages = vi.fn((ids: string[]) => {
        calls.push([...ids]);
        return calls.length === 1 ? firstOp.promise : secondOp.promise;
      });
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      const rows = [
        userRow('u1', { sessionCode: 'session-A' }),
        userRow('u2', { sessionCode: 'session-A' }),
        userRow('u3', { sessionCode: 'session-A' }),
      ];
      message.list.value = rows;
      const first = message.deleteMessages([{ ...rows[0] }, { ...rows[1] }]);
      const repeated = message.deleteMessages([{ ...rows[0] }, { ...rows[1] }]);
      const partial = message.deleteMessages([{ ...rows[1] }, { ...rows[2] }]);
      expect(calls).toEqual([['u1', 'u2'], ['u3']]);
      firstOp.resolve();
      secondOp.resolve();
      await Promise.all([first, repeated, partial]);
      expect(idsOf(message.list.value)).toEqual([]);
    });

    it('clear following a pending subset that removed the only row emits nothing until settlement and rejects with the subset', async () => {
      const subsetOp = deferred();
      const batchDeleteMessages = vi.fn(() => subsetOp.promise);
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      message.list.value = [userRow('only', { sessionCode: 'session-A' })];
      const subset = message.deleteMessages([...message.list.value]);
      const clearing = message.clearMessages();
      expect(batchDeleteMessages).toHaveBeenCalledTimes(1);
      expect(message.clearedMessagesEvent.value.seq).toBe(0);
      subsetOp.reject(new Error('subset failed'));
      await expect(subset).rejects.toThrow('subset failed');
      await expect(clearing).rejects.toThrow('subset failed');
      expect(message.clearedMessagesEvent.value.seq).toBe(0);
      expect(message.clearRevision.value).toBe(0);
    });
  });

  describe('clears', () => {
    it('double clear under empty optimistic UI shares one DELETE and one A event', async () => {
      const deleteOp = deferred();
      const batchDeleteMessages = vi.fn(() => deleteOp.promise);
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      message.list.value = [userRow('a-1', { sessionCode: 'session-A' })];
      const first = message.clearMessages();
      const second = message.clearMessages();
      expect(batchDeleteMessages).toHaveBeenCalledTimes(1);
      expect(message.clearedMessagesEvent.value.seq).toBe(0);
      expect(message.clearRevision.value).toBe(0);
      deleteOp.resolve();
      await Promise.all([first, second]);
      expect(message.clearedMessagesEvent.value).toEqual({ seq: 1, sessionCode: 'session-A' });
      expect(message.clearRevision.value).toBe(1);
    });

    it('double clear rejection emits neither event nor revision', async () => {
      const deleteOp = deferred();
      const batchDeleteMessages = vi.fn(() => deleteOp.promise);
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      message.list.value = [userRow('a-1', { sessionCode: 'session-A' })];
      const first = message.clearMessages();
      const second = message.clearMessages();
      deleteOp.reject(new Error('clear failed'));
      await expect(first).rejects.toThrow('clear failed');
      await expect(second).rejects.toThrow('clear failed');
      expect(message.clearedMessagesEvent.value.seq).toBe(0);
      expect(message.clearRevision.value).toBe(0);
    });

    it('second clear captures u2 only; later u3 survives; group still notifies A after switching away', async () => {
      const firstOp = deferred();
      const secondOp = deferred();
      const calls: Array<string[]> = [];
      const batchDeleteMessages = vi.fn((ids: string[]) => {
        calls.push([...ids]);
        return calls.length === 1 ? firstOp.promise : secondOp.promise;
      });
      const current = ref({ sessionCode: 'session-A' } as { sessionCode: string } | null);
      const message = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      message.list.value = [userRow('u1', { sessionCode: 'session-A' })];
      const first = message.clearMessages();
      message.plusMessage(userRow('u2', { sessionCode: 'session-A' }));
      const second = message.clearMessages();
      message.plusMessage(userRow('u3', { sessionCode: 'session-A' }));
      expect(calls).toEqual([['u1'], ['u2']]);
      current.value = { sessionCode: 'session-B' };
      firstOp.resolve();
      secondOp.resolve();
      await Promise.all([first, second]);
      expect(idsOf(message.list.value)).toEqual(['u3']);
      expect(message.clearedMessagesEvent.value).toEqual({ seq: 1, sessionCode: 'session-A' });
    });

    it('reset suppresses a late clear event for the deleted owner', async () => {
      const deleteOp = deferred();
      const batchDeleteMessages = vi.fn(() => deleteOp.promise);
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      message.list.value = [userRow('a-1', { sessionCode: 'session-A' })];
      const clearing = message.clearMessages();
      message.reset();
      expect(message.clearedMessagesEvent.value).toEqual({ seq: 1, sessionCode: null });
      deleteOp.resolve();
      await clearing;
      expect(message.clearedMessagesEvent.value).toEqual({ seq: 1, sessionCode: null });
    });
  });

  describe('lifecycle', () => {
    it('A→B→A without reloading does not apply a stale rollback or global event', async () => {
      const deleteOp = deferred();
      const batchDeleteMessages = vi.fn(() => deleteOp.promise);
      const current = ref({ sessionCode: 'session-A' } as { sessionCode: string } | null);
      const message = useMessage({
        http: { message: { batchDeleteMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      message.list.value = [userRow('a-1', { sessionCode: 'session-A' })];
      const deleting = message.deleteMessages([...message.list.value]);
      current.value = { sessionCode: 'session-B' };
      current.value = { sessionCode: 'session-A' };
      deleteOp.reject(new Error('stale'));
      await expect(deleting).rejects.toThrow('stale');
      expect(idsOf(message.list.value)).toEqual([]);
      expect(message.clearedMessagesEvent.value.seq).toBe(0);
    });

    it('stale GET A after switching to B, after reset, or after external replacement cannot overwrite', async () => {
      const first = deferred<IMessage[]>();
      const getMessages = vi.fn(() => first.promise);
      const current = ref({ sessionCode: 'session-A' } as { sessionCode: string } | null);
      const message = useMessage({
        http: { message: { getMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      const pendingA = message.getMessages('session-A');
      current.value = { sessionCode: 'session-B' };
      message.list.value = [userRow('b-1', { sessionCode: 'session-B' })];
      first.resolve([userRow('a-stale')]);
      await pendingA;
      expect(idsOf(message.list.value)).toEqual(['b-1']);

      const resetGet = deferred<IMessage[]>();
      getMessages.mockImplementationOnce(() => resetGet.promise);
      current.value = { sessionCode: 'session-A' };
      const pendingReset = message.getMessages('session-A');
      message.reset();
      resetGet.resolve([userRow('after-reset')]);
      await pendingReset;
      expect(message.list.value).toEqual([]);
    });

    it('assistant-only clear masks overlapping GET identities and does not revive captured rows', async () => {
      const refresh = deferred<IMessage[]>();
      const batchDeleteMessages = vi.fn().mockResolvedValue(undefined);
      const getMessages = vi.fn().mockResolvedValueOnce([assistantRow('a1')]).mockImplementationOnce(() => refresh.promise);
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { batchDeleteMessages, getMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      await message.getMessages('session-A');
      const refreshing = message.getMessages('session-A');
      await message.clearMessages();
      expect(batchDeleteMessages).not.toHaveBeenCalled();
      refresh.resolve([assistantRow('a1')]);
      await refreshing;
      expect(message.list.value).toEqual([]);
    });

    it('GET rejects a contradictory row code without modifying the list', async () => {
      const getMessages = vi.fn().mockResolvedValue([userRow('x', { sessionCode: 'session-B' })]);
      const current = { value: { sessionCode: 'session-A' } };
      const message = useMessage({
        http: { message: { getMessages } },
        session: { current },
      } as unknown as IMediatorModule);
      message.list.value = [userRow('keep', { sessionCode: 'session-A' })];
      await expect(message.getMessages('session-A')).rejects.toThrow();
      expect(idsOf(message.list.value)).toEqual(['keep']);
    });

    it('two helpers isolate loading and events; repeated owners do not leak masks into a fresh GET', async () => {
      const batchDeleteMessagesA = vi.fn().mockResolvedValue(undefined);
      const batchDeleteMessagesB = vi.fn().mockResolvedValue(undefined);
      const getMessagesA = vi.fn().mockResolvedValue([userRow('fresh-a')]);
      const getMessagesB = vi.fn().mockResolvedValue([userRow('fresh-b')]);
      const currentA = { value: { sessionCode: 'session-A' } };
      const currentB = { value: { sessionCode: 'session-B' } };
      const helperA = useMessage({
        http: { message: { batchDeleteMessages: batchDeleteMessagesA, getMessages: getMessagesA } },
        session: { current: currentA },
      } as unknown as IMediatorModule);
      const helperB = useMessage({
        http: { message: { batchDeleteMessages: batchDeleteMessagesB, getMessages: getMessagesB } },
        session: { current: currentB },
      } as unknown as IMediatorModule);
      helperA.list.value = [userRow('a-old', { sessionCode: 'session-A' })];
      helperB.list.value = [userRow('b-old', { sessionCode: 'session-B' })];
      await helperA.clearMessages();
      expect(helperB.clearedMessagesEvent.value.seq).toBe(0);
      expect(helperB.isDeleteLoading.value).toBe(false);
      await helperA.getMessages('session-A');
      expect(idsOf(helperA.list.value)).toEqual(['fresh-a']);
      await helperB.getMessages('session-B');
      expect(idsOf(helperB.list.value)).toEqual(['fresh-b']);
    });
  });
});

describe('transcript Stage 3 settlement and ownership', () => {
  it('createAndPlusMessage for A while B is displayed does not append A or send A in B clear', async () => {
    const plusMessage = vi.fn().mockResolvedValue({ id: 'a1' });
    const batchDeleteMessages = vi.fn().mockResolvedValue(undefined);
    const current = { value: { sessionCode: 'session-B' } };
    const message = useMessage({
      http: { message: { plusMessage, batchDeleteMessages } },
      session: { current },
    } as unknown as IMediatorModule);
    message.list.value = [userRow('b1', { sessionCode: 'session-B' })];

    await message.createAndPlusMessage({
      role: MessageRole.User,
      content: 'from A',
      status: MessageStatus.Complete,
      sessionCode: 'session-A',
    });

    expect(plusMessage).toHaveBeenCalledTimes(1);
    expect(idsOf(message.list.value)).toEqual(['b1']);
    await message.clearMessages();
    expect(batchDeleteMessages).toHaveBeenCalledTimes(1);
    expect(batchDeleteMessages).toHaveBeenCalledWith(['b1']);
  });

  it('failed subset delete retry sends a second HTTP request', async () => {
    const first = deferred();
    const batchDeleteMessages = vi
      .fn()
      .mockImplementationOnce(() => first.promise)
      .mockResolvedValueOnce(undefined);
    const current = { value: { sessionCode: 'session-A' } };
    const message = useMessage({
      http: { message: { batchDeleteMessages } },
      session: { current },
    } as unknown as IMediatorModule);
    message.list.value = [userRow('u1', { sessionCode: 'session-A' })];
    const row = message.list.value[0];

    const firstDelete = message.deleteMessages([row]);
    first.reject(new Error('delete failed'));
    await expect(firstDelete).rejects.toThrow('delete failed');
    expect(idsOf(message.list.value)).toEqual(['u1']);

    await message.deleteMessages([row]);
    expect(batchDeleteMessages).toHaveBeenCalledTimes(2);
    expect(idsOf(message.list.value)).toEqual([]);
  });

  it('failed clear retry sends a second HTTP request and emits once on success', async () => {
    const first = deferred();
    const batchDeleteMessages = vi
      .fn()
      .mockImplementationOnce(() => first.promise)
      .mockResolvedValueOnce(undefined);
    const current = { value: { sessionCode: 'session-A' } };
    const message = useMessage({
      http: { message: { batchDeleteMessages } },
      session: { current },
    } as unknown as IMediatorModule);
    message.list.value = [userRow('u1', { sessionCode: 'session-A' })];

    const firstClear = message.clearMessages();
    first.reject(new Error('clear failed'));
    await expect(firstClear).rejects.toThrow('clear failed');
    expect(idsOf(message.list.value)).toEqual(['u1']);
    expect(message.clearedMessagesEvent.value.seq).toBe(0);

    await message.clearMessages();
    expect(batchDeleteMessages).toHaveBeenCalledTimes(2);
    expect(idsOf(message.list.value)).toEqual([]);
    expect(message.clearedMessagesEvent.value).toEqual({ seq: 1, sessionCode: 'session-A' });
  });

  it('createAndPlusMessage marks the surviving Vue-reactive row as Error when save rejects', async () => {
    const plusMessage = vi.fn().mockRejectedValue(new Error('save failed'));
    const current = { value: { sessionCode: 'session-A' } };
    const message = useMessage({
      http: { message: { plusMessage } },
      session: { current },
    } as unknown as IMediatorModule);

    await expect(
      message.createAndPlusMessage({
        role: MessageRole.User,
        content: 'hi',
        status: MessageStatus.Complete,
        sessionCode: 'session-A',
      }),
    ).rejects.toThrow('save failed');

    expect(message.list.value).toHaveLength(1);
    expect(message.list.value[0].status).toBe(MessageStatus.Error);
  });

  it('GET overlay carry-forward still promotes the optimistic row to the persisted id', async () => {
    const getOp = deferred<IMessage[]>();
    const plusOp = deferred<IMessage>();
    const batchDeleteMessages = vi.fn().mockResolvedValue(undefined);
    const getMessages = vi.fn(() => getOp.promise);
    const plusMessageHttp = vi.fn(() => plusOp.promise);
    const current = { value: { sessionCode: 'session-A' } };
    const message = useMessage({
      http: { message: { getMessages, plusMessage: plusMessageHttp, batchDeleteMessages } },
      session: { current },
    } as unknown as IMediatorModule);
    message.list.value = [userRow('existing', { sessionCode: 'session-A' })];

    const pendingGet = message.getMessages('session-A');
    const pendingCreate = message.createAndPlusMessage({
      role: MessageRole.User,
      content: 'new',
      status: MessageStatus.Complete,
      sessionCode: 'session-A',
    });
    expect(message.list.value.some(item => String(item.id).startsWith('temp_'))).toBe(true);

    getOp.resolve([userRow('existing', { sessionCode: 'session-A' })]);
    await pendingGet;
    expect(message.list.value.some(item => String(item.id).startsWith('temp_'))).toBe(true);

    plusOp.resolve({
      id: 'saved-123',
      content: 'new',
      role: MessageRole.User,
      status: MessageStatus.Complete,
    } as IMessage);
    await pendingCreate;
    expect(idsOf(message.list.value)).toEqual(['existing', 'saved-123']);

    await message.deleteMessages([message.list.value[1]]);
    expect(batchDeleteMessages).toHaveBeenCalledWith(['saved-123']);
  });
});
