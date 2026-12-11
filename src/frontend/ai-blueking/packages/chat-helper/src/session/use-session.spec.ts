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

import { useSession as useSessionHttp } from '../http/module/session';
import {
  transferSession2SessionApi,
  transferSessionApi2Session,
  transferSessionListItemApi2Session,
} from '../http/transform/session';
import { useMessage } from '../message';
import { lookupTranscriptController } from '../message/transcript-internal';
import { MessageRole, MessageStatus } from '../message/type';
import { useSession } from './use-session';

import type { FetchClient } from '../http/fetch';
import type { IMediatorModule } from '../mediator';
import type { IMessage } from '../message/type';
import type { ISession } from './type';

const createMediator = (sdkVersion?: string): IMediatorModule => {
  const uploadFile = vi.fn().mockResolvedValue({ download_url: 'https://legacy.example/file.png' });
  const deletePvFile = vi.fn().mockResolvedValue(undefined);
  const uploadPvFiles = vi.fn().mockResolvedValue({
    count: 1,
    succeeded: 1,
    failed: 0,
    results: [
      {
        type: 'file',
        id: 'files/photo.png',
        path: 'files/photo.png',
        name: 'photo.png',
        mime_type: 'image/png',
        size: 12,
        status: 'success',
        download_url: 'https://pv.example/photo.png',
      },
    ],
  });

  return {
    agent: {
      info: ref(sdkVersion === undefined ? {} : { agentSdkVersion: sdkVersion }),
    },
    http: {
      session: {
        uploadFile,
        uploadPvFiles,
        deletePvFile,
      },
    },
  } as unknown as IMediatorModule;
};

describe('useSession.uploadFile', () => {
  const file = new File(['img'], 'photo.png', { type: 'image/png' });

  it('uses legacy upload when agent_sdk_version is before 2.2.2rc25', async () => {
    const mediator = createMediator('2.2.2rc17');
    const session = useSession(mediator);

    const result = await session.uploadFile('s1', file);

    expect(mediator.http?.session.uploadFile).toHaveBeenCalledWith('s1', file);
    expect(mediator.http?.session.uploadPvFiles).not.toHaveBeenCalled();
    expect(result).toEqual({ download_url: 'https://legacy.example/file.png' });
  });

  it('uses pv_files upload when agent_sdk_version is missing', async () => {
    const mediator = createMediator();
    const session = useSession(mediator);

    await session.uploadFile('s1', file);

    expect(mediator.http?.session.uploadPvFiles).toHaveBeenCalledWith('s1', [file]);
    expect(mediator.http?.session.uploadFile).not.toHaveBeenCalled();
  });

  it('uses pv_files upload when agent_sdk_version is empty', async () => {
    const mediator = createMediator('');
    const session = useSession(mediator);

    await session.uploadFile('s1', file);

    expect(mediator.http?.session.uploadPvFiles).toHaveBeenCalledWith('s1', [file]);
    expect(mediator.http?.session.uploadFile).not.toHaveBeenCalled();
  });

  it('uses pv_files upload when agent_sdk_version is 2.2.2rc25 or later', async () => {
    const mediator = createMediator('2.2.2rc25');
    const session = useSession(mediator);

    const result = await session.uploadFile('s1', file);

    expect(mediator.http?.session.uploadPvFiles).toHaveBeenCalledWith('s1', [file]);
    expect(mediator.http?.session.uploadFile).not.toHaveBeenCalled();
    expect(result).toMatchObject({ id: 'files/photo.png', status: 'success' });
  });
});

describe('useSession.uploadFiles', () => {
  it('sends all files in one pv_files request', async () => {
    const mediator = createMediator('2.2.2rc25');
    const session = useSession(mediator);
    const fileA = new File(['a'], 'a.png', { type: 'image/png' });
    const fileB = new File(['b'], 'b.png', { type: 'image/png' });
    (mediator.http?.session.uploadPvFiles as ReturnType<typeof vi.fn>).mockResolvedValue({
      count: 2,
      succeeded: 2,
      failed: 0,
      results: [
        {
          type: 'file',
          id: 'files/a.png',
          path: 'files/a.png',
          name: 'a.png',
          mime_type: 'image/png',
          size: 1,
          status: 'success',
        },
        {
          type: 'file',
          id: 'files/b.png',
          path: 'files/b.png',
          name: 'b.png',
          mime_type: 'image/png',
          size: 1,
          status: 'success',
        },
      ],
    });

    const results = await session.uploadFiles('s1', [fileA, fileB]);

    expect(mediator.http?.session.uploadPvFiles).toHaveBeenCalledTimes(1);
    expect(mediator.http?.session.uploadPvFiles).toHaveBeenCalledWith('s1', [fileA, fileB]);
    expect(mediator.http?.session.uploadFile).not.toHaveBeenCalled();
    expect(results).toHaveLength(2);
  });
});

describe('useSession.deletePvFile', () => {
  it('forwards sessionCode and raw path to HTTP without encoding', async () => {
    const mediator = createMediator();
    const session = useSession(mediator);
    const path = 'files/report.pdf';

    await session.deletePvFile('s-abc', path);

    expect(mediator.http?.session.deletePvFile).toHaveBeenCalledTimes(1);
    expect(mediator.http?.session.deletePvFile).toHaveBeenCalledWith('s-abc', path);
    expect(mediator.http?.session.deletePvFile).not.toHaveBeenCalledWith(
      's-abc',
      encodeURIComponent(path),
    );
  });
});

describe('session reasoning effort transform', () => {
  it('list items leave omitted fields absent instead of null', () => {
    const item = transferSessionListItemApi2Session({ session_code: 's1', session_name: 'chat' });
    expect(item).not.toHaveProperty('effectiveReasoningEffort');
    expect(item).not.toHaveProperty('reasoningEffort');

    expect(
      transferSessionListItemApi2Session({ reasoning_effort: 'low', session_code: 's1', session_name: 'chat' }),
    ).toEqual(expect.objectContaining({ reasoningEffort: 'low' }));
  });

  it('detail maps fields and treats omitted values as null', () => {
    expect(
      transferSessionApi2Session({
        effective_reasoning_effort: 'medium',
        reasoning_effort: 'medium',
        session_code: 's1',
        session_name: 'chat',
      }),
    ).toEqual(
      expect.objectContaining({
        effectiveReasoningEffort: 'medium',
        reasoningEffort: 'medium',
      }),
    );

    expect(
      transferSessionApi2Session({
        session_code: 's1',
        session_name: 'chat',
      }),
    ).toEqual(
      expect.objectContaining({
        effectiveReasoningEffort: null,
        reasoningEffort: null,
      }),
    );
  });

  it('does not send reasoning effort on a generic session update', () => {
    const api = transferSession2SessionApi({
      effectiveReasoningEffort: 'high',
      model: 'hy3',
      reasoningEffort: 'high',
      sessionCode: 's1',
      sessionName: 'chat',
    });

    expect(api).not.toHaveProperty('reasoning_effort');
    expect(api).not.toHaveProperty('effective_reasoning_effort');
    expect(api.model).toBe('hy3');
  });
});

describe('useSession keeps detail-only reasoning fields on current', () => {
  it('renaming a listed session does not wipe current.effectiveReasoningEffort', async () => {
    const listItem = transferSessionListItemApi2Session({ session_code: 's1', session_name: '新会话' });
    const detail = transferSessionApi2Session({
      effective_reasoning_effort: 'high',
      session_code: 's1',
      session_name: '新会话',
    });
    const mediator = {
      agent: { abortChat: vi.fn(), info: ref({}) },
      http: {
        session: {
          getSessions: vi.fn().mockResolvedValue({ count: 1, numPages: 1, page: 1, results: [listItem] }),
          getSession: vi.fn().mockResolvedValue(detail),
          renameSession: vi.fn().mockResolvedValue({ ...listItem, sessionName: 'AI 名称' }),
        },
      },
    } as unknown as IMediatorModule;
    const session = useSession(mediator);

    await session.getSessions();
    await session.getSession('s1');
    await session.renameSession('s1');

    expect(session.current.value?.sessionName).toBe('AI 名称');
    expect(session.current.value?.effectiveReasoningEffort).toBe('high');
  });
});

describe('http.session.forkSession', () => {
  it('POSTs session/{code}/fork/ with content_id and maps the session payload', async () => {
    const post = vi.fn().mockResolvedValue({
      session_code: 'e5f6a7b8',
      session_name: '排查发布失败(1)',
    });
    const http = useSessionHttp({ post } as unknown as FetchClient);

    const result = await http.forkSession('a1b2c3d4', 1052);

    expect(post).toHaveBeenCalledWith('session/a1b2c3d4/fork/', { content_id: 1052 }, undefined);
    expect(result).toMatchObject({
      sessionCode: 'e5f6a7b8',
      sessionName: '排查发布失败(1)',
    });
  });
});

describe('useSession.forkSession', () => {
  const forkedSession: ISession = {
    sessionCode: 'e5f6a7b8',
    sessionName: '排查发布失败(1)',
    sessionContentCount: 4,
  };

  const createForkMediator = () => {
    return {
      agent: {
        abortChat: vi.fn(),
        resumeStreamingChat: vi.fn(),
        pollResumeSession: vi.fn(),
        info: ref({}),
      },
      http: {
        session: {
          forkSession: vi.fn().mockResolvedValue(forkedSession),
          getSession: vi.fn().mockResolvedValue(forkedSession),
        },
      },
      message: {
        list: ref([]),
        getMessages: vi.fn().mockResolvedValue(undefined),
      },
    } as unknown as IMediatorModule;
  };

  it('inserts the new session at the head of the list and switches to it', async () => {
    const mediator = createForkMediator();
    const session = useSession(mediator);
    session.list.value = [{ sessionCode: 'a1b2c3d4', sessionName: '排查发布失败' }];
    session.current.value = session.list.value[0];
    session.count.value = 1;

    const result = await session.forkSession('a1b2c3d4', 1052);

    expect(mediator.http?.session.forkSession).toHaveBeenCalledWith('a1b2c3d4', 1052);
    expect(session.list.value.map(item => item.sessionCode)).toEqual(['e5f6a7b8', 'a1b2c3d4']);
    expect(session.count.value).toBe(2);
    expect(session.current.value?.sessionCode).toBe('e5f6a7b8');
    expect(mediator.agent?.abortChat).toHaveBeenCalled();
    expect(mediator.message?.getMessages).toHaveBeenCalledWith('e5f6a7b8');
    expect(result).toMatchObject(forkedSession);
  });

  it('ignores a second call while forking and resets loading afterwards', async () => {
    const mediator = createForkMediator();
    let resolveFork!: (value: ISession) => void;
    const pending = new Promise<ISession>(resolve => {
      resolveFork = resolve;
    });
    (mediator.http?.session.forkSession as ReturnType<typeof vi.fn>).mockReturnValue(pending);
    const session = useSession(mediator);

    const first = session.forkSession('a1b2c3d4', 1052);
    expect(session.isForkLoading.value).toBe(true);

    const second = await session.forkSession('a1b2c3d4', 1052);
    expect(second).toBeUndefined();
    expect(mediator.http?.session.forkSession).toHaveBeenCalledTimes(1);

    resolveFork(forkedSession);
    await first;
    expect(session.isForkLoading.value).toBe(false);
  });

  it('does not insert a session when the request fails', async () => {
    const mediator = createForkMediator();
    (mediator.http?.session.forkSession as ReturnType<typeof vi.fn>).mockRejectedValue(new Error('fork failed'));
    const session = useSession(mediator);

    await expect(session.forkSession('a1b2c3d4', 1052)).rejects.toThrow('fork failed');
    expect(session.list.value).toHaveLength(0);
    expect(session.isForkLoading.value).toBe(false);
  });
});

describe('useSession transcript install and concurrent choose', () => {
  it('loadMessages:false installs a known empty owner that can accept an untagged snapshot', async () => {
    const mediator = {
      agent: { abortChat: vi.fn(), resumeStreamingChat: vi.fn(), pollResumeSession: vi.fn(), info: ref({}) },
      http: { session: { getSession: vi.fn() } },
      message: null,
    } as unknown as IMediatorModule;
    const message = useMessage(mediator);
    (mediator as { message: unknown }).message = message;
    const session = useSession(mediator);
    (mediator as { session: unknown }).session = session;
    lookupTranscriptController(message.list)?.bindSelection();
    session.list.value = [{ sessionCode: 'new-session', sessionName: 'new' }];
    await session.chooseSession('new-session', { loadMessages: false });
    expect(message.list.value).toEqual([]);
    message.plusMessage({
      role: MessageRole.User,
      content: 'hi',
      status: MessageStatus.Complete,
      sessionCode: 'new-session',
    } as IMessage);
    expect(message.list.value).toHaveLength(1);
  });

  it('deleting the last session installs an unbound empty transcript and emits deletedSessionsEvent once', async () => {
    const mediator = {
      agent: { abortChat: vi.fn(), resumeStreamingChat: vi.fn(), pollResumeSession: vi.fn(), info: ref({}) },
      http: {
        session: { deleteSession: vi.fn().mockResolvedValue(undefined) },
        message: { batchDeleteMessages: vi.fn() },
      },
      message: null,
    } as unknown as IMediatorModule;
    const message = useMessage(mediator);
    (mediator as { message: unknown }).message = message;
    const session = useSession(mediator);
    (mediator as { session: unknown }).session = session;
    lookupTranscriptController(message.list)?.bindSelection();
    session.list.value = [{ sessionCode: 'only', sessionName: 'only' }];
    session.current.value = session.list.value[0];
    session.count.value = 1;
    message.list.value = [
      { id: 'a-1', role: MessageRole.User, status: MessageStatus.Complete, content: 'A', sessionCode: 'only' } as IMessage,
    ];
    await session.deleteSession('only');
    expect(session.current.value).toBeNull();
    expect(message.list.value).toEqual([]);
    expect(session.deletedSessionsEvent.value).toEqual({ seq: 1, sessionCodes: ['only'] });
  });

  it('resolves choose A then B details in reverse order so only B can resume/poll', async () => {
    const detailA = deferred<ISession>();
    const detailB = deferred<ISession>();
    const getSession = vi.fn((code: string) => (code === 'session-A' ? detailA.promise : detailB.promise));
    const resumeStreamingChat = vi.fn();
    const pollResumeSession = vi.fn();
    const getMessages = vi.fn().mockResolvedValue([]);
    const mediator = {
      agent: { abortChat: vi.fn(), resumeStreamingChat, pollResumeSession, info: ref({}) },
      http: { session: { getSession } },
      message: { list: ref([]), getMessages },
    } as unknown as IMediatorModule;
    const session = useSession(mediator);
    (mediator as { session: unknown }).session = session;
    const choosingA = session.chooseSession('session-A');
    const choosingB = session.chooseSession('session-B');
    detailB.resolve({ sessionCode: 'session-B', sessionName: 'B' });
    detailA.resolve({ sessionCode: 'session-A', sessionName: 'A' });
    await Promise.all([choosingA, choosingB]);
    expect(session.current.value?.sessionCode).toBe('session-B');
    expect(getMessages).toHaveBeenCalledWith('session-B');
    expect(getMessages).not.toHaveBeenCalledWith('session-A');
    expect(resumeStreamingChat).toHaveBeenCalledWith('session-B');
    expect(pollResumeSession).toHaveBeenCalledWith('session-B');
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
