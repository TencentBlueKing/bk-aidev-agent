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

import { computed, ref } from 'vue';

import type { ReasoningEffort } from '../agent/type';
import type { IMediatorModule } from '../mediator';
import { lookupTranscriptController } from '../message/transcript-internal';
import { isPvFileUploadSupported } from './pv-file-upload';
import type {
  GetPvFileDownloadUrlOptions,
  IPvFileUploadItem,
  ISession,
  ISessionFeedback,
  ISessionListParams,
  ISessionListResult,
  IUploadFileResult,
} from './type';

/** 会话列表默认每页条数 */
const DEFAULT_PAGE_SIZE = 20;

/**
 * 使用会话模块，主要做业务的组合
 * @param mediator - 中介者模块，用于获取其他模块的引用
 * @returns 会话模块
 */
export const useSession = (mediator: IMediatorModule) => {
  const list = ref<ISession[]>([]);
  const current = ref<ISession | null>(null);
  const page = ref(0);
  const numPages = ref(0);
  const count = ref(0);
  const isCurrentLoading = ref(false);
  const isListLoading = ref(false);
  const isLoadingMore = ref(false);
  const isCreateLoading = ref(false);
  const isUpdateLoading = ref(false);
  const isDeleteLoading = ref(false);
  const isBatchDeleteLoading = ref(false);
  const isRenameLoading = ref(false);
  const isForkLoading = ref(false);
  /** 会话模块整体重置时递增 */
  const resetRevision = ref(0);
  /** 会话被删除后推送被删 sessionCode 列表，供上层清理会话级暂存状态 */
  const deletedSessionsEvent = ref<{ seq: number; sessionCodes: string[] }>({ seq: 0, sessionCodes: [] });
  /** chooseSession 入口递增，用于丢弃过期的详情/消息加载 */
  let selectionIntent = 0;
  const pendingChoiceIntents = new Map<number, string>();
  const invalidatedChoiceIntents = new Set<number>();

  const isStaleChoice = (intent: number): boolean =>
    intent !== selectionIntent || invalidatedChoiceIntents.has(intent);

  const hasMore = computed(() => page.value > 0 && page.value < numPages.value);

  const installTranscriptEmpty = (code: string | null) => {
    const controller = lookupTranscriptController(mediator.message?.list);
    if (controller) {
      controller.installEmpty(code);
      return;
    }
    if (mediator.message) {
      mediator.message.list.value = [];
    }
  };

  const invalidateTranscriptOwner = (code: string) => {
    lookupTranscriptController(mediator.message?.list)?.invalidateSession(code);
    for (const [intent, pendingCode] of pendingChoiceIntents) {
      if (pendingCode === code) {
        invalidatedChoiceIntents.add(intent);
      }
    }
  };

  /**
   * 更新 list 中的 session，并同步更新 current
   * @param session - Partial session
   */
  const updateSessionInList = (session: Partial<ISession> & { sessionCode: string }) => {
    // 先更新 list 中对应的 session
    list.value = list.value.map(item => (item.sessionCode === session.sessionCode ? { ...item, ...session } : item));
    // 同步 current：合并 list 中更新后的对象；若不在 list（分页外 / getSession 单独写入），直接合并字段。
    // 保留 current 上只有详情接口才返回的字段（如 effectiveReasoningEffort）
    if (current.value?.sessionCode === session.sessionCode) {
      const listed = list.value.find(item => item.sessionCode === session.sessionCode);
      current.value = { ...current.value, ...(listed ?? session) } as ISession;
    }
  };

  /**
   * 拉取会话列表（默认第 1 页并替换本地 list）
   */
  const getSessions = (params?: ISessionListParams) => {
    isListLoading.value = true;
    const requestParams: ISessionListParams = {
      page: params?.page ?? 1,
      page_size: params?.page_size ?? DEFAULT_PAGE_SIZE,
    };
    return mediator.http?.session
      .getSessions(requestParams)
      .then((res: ISessionListResult) => {
        list.value = res.results;
        page.value = res.page;
        numPages.value = res.numPages;
        count.value = res.count;
      })
      .finally(() => {
        isListLoading.value = false;
      });
  };

  /**
   * 加载下一页会话并追加到 list（按 sessionCode 去重）
   */
  const loadMoreSessions = async (pageSize = DEFAULT_PAGE_SIZE) => {
    if (!hasMore.value || isListLoading.value || isLoadingMore.value) return;
    isLoadingMore.value = true;
    try {
      const res = await mediator.http?.session.getSessions({
        page: page.value + 1,
        page_size: pageSize,
      });
      if (!res) return;
      const existing = new Set(list.value.map(s => s.sessionCode));
      const appended = res.results.filter(s => !existing.has(s.sessionCode));
      list.value = [...list.value, ...appended];
      page.value = res.page;
      numPages.value = res.numPages;
      count.value = res.count;
    } finally {
      isLoadingMore.value = false;
    }
  };

  /**
   * 切换会话
   * @param sessionCode - 会话编码
   * @param options - 选项
   * @param options.loadMessages - 是否加载消息列表，默认 true。新创建的会话可设为 false 跳过加载
   */
  const loadSessionDetail = async (sessionCode: string, intent: number): Promise<ISession | undefined> => {
    isCurrentLoading.value = true;
    try {
      const res = await mediator.http?.session.getSession(sessionCode);
      if (isStaleChoice(intent)) {
        return undefined;
      }
      if (res) {
        current.value = res;
      }
      return res;
    } finally {
      if (intent === selectionIntent) {
        isCurrentLoading.value = false;
      }
    }
  };

  const chooseSession = async (sessionCode: string, options?: { loadMessages?: boolean }) => {
    const intent = ++selectionIntent;
    pendingChoiceIntents.set(intent, sessionCode);
    try {
      mediator.agent?.abortChat();
      const shouldLoadMessages = options?.loadMessages !== false;
      const localSession = list.value.find(item => item.sessionCode === sessionCode);
      if (!shouldLoadMessages && localSession) {
        current.value = localSession;
      } else {
        await loadSessionDetail(sessionCode, intent);
      }

      if (isStaleChoice(intent)) {
        return;
      }

      if (shouldLoadMessages) {
        await mediator.message?.getMessages(sessionCode);
        if (isStaleChoice(intent)) {
          return;
        }
        mediator.agent?.resumeStreamingChat(sessionCode);
        mediator.agent?.pollResumeSession(sessionCode);
      } else {
        installTranscriptEmpty(sessionCode);
      }
    } finally {
      pendingChoiceIntents.delete(intent);
      invalidatedChoiceIntents.delete(intent);
    }
  };

  const getSession = (sessionCode: string) => {
    const intentAtDispatch = selectionIntent;
    isCurrentLoading.value = true;
    return mediator.http?.session
      .getSession(sessionCode)
      .then((res: ISession) => {
        if (selectionIntent !== intentAtDispatch) {
          return;
        }
        current.value = res;
      })
      .finally(() => {
        if (selectionIntent === intentAtDispatch) {
          isCurrentLoading.value = false;
        }
      });
  };

  /**
   * 创建新会话
   * @param session - 会话数据
   * @param options - 选项
   * @param options.loadMessages - 创建后是否加载消息列表，默认 false（新会话消息必定为空）
   */
  /**
   * 从指定消息处分叉当前会话：复制该消息及之前的上下文到新会话并切换过去。
   * 进行中时忽略重复调用。
   */
  const forkSession = async (sessionCode: string, contentId: number) => {
    if (isForkLoading.value) {
      return;
    }
    isForkLoading.value = true;
    try {
      const res = await mediator.http?.session.forkSession(sessionCode, contentId);
      if (res) {
        list.value.unshift(res);
        count.value += 1;
        await chooseSession(res.sessionCode);
      }
      return res;
    } finally {
      isForkLoading.value = false;
    }
  };

  const createSession = async (session: ISession, options?: { loadMessages?: boolean }) => {
    isCreateLoading.value = true;
    try {
      const res = await mediator.http?.session.plusSession(session);
      if (res) {
        list.value.unshift(res); // 新会话插入到列表头部
        count.value += 1;
        // 新会话默认不加载消息（消息必定为空），优化 UX
        await chooseSession(res.sessionCode, { loadMessages: options?.loadMessages ?? false });
      }
    } finally {
      isCreateLoading.value = false;
    }
  };

  const updateSession = (session: ISession) => {
    isUpdateLoading.value = true;
    return mediator.http?.session
      .modifySession(session)
      .then((res: ISession) => {
        updateSessionInList(res);
      })
      .finally(() => {
        isUpdateLoading.value = false;
      });
  };

  /**
   * 单独写入思考深度。具体档位如 "medium"；"default" 恢复跟随默认。
   * 必须在模型切换请求完成之后再调用，否则新 model 会让本次档位被忽略。
   */
  // 不复用 isUpdateLoading：与模型写回并发时会提前把它置回 false
  const updateReasoningEffort = (sessionCode: string, reasoningEffort: ReasoningEffort | 'default') => {
    return mediator.http?.session.updateReasoningEffort(sessionCode, reasoningEffort).then((res: ISession) => {
      updateSessionInList(res);
      return res;
    });
  };

  const deleteSession = async (sessionCode: string) => {
    isDeleteLoading.value = true;
    try {
      await mediator.http?.session.deleteSession(sessionCode);
      list.value = list.value.filter(item => item.sessionCode !== sessionCode);
      count.value = Math.max(0, count.value - 1);
      deletedSessionsEvent.value = {
        seq: deletedSessionsEvent.value.seq + 1,
        sessionCodes: [sessionCode],
      };
      invalidateTranscriptOwner(sessionCode);
      if (current.value?.sessionCode === sessionCode) {
        mediator.agent?.abortChat();
        if (list.value[0]?.sessionCode) {
          await chooseSession(list.value[0].sessionCode);
        } else {
          current.value = null;
          installTranscriptEmpty(null);
        }
      }
    } finally {
      isDeleteLoading.value = false;
    }
  };

  /**
   * 批量删除会话
   * @param sessionCodes - 要删除的会话编码列表
   */
  const batchDeleteSessions = async (sessionCodes: string[]) => {
    if (sessionCodes.length === 0) return;

    isBatchDeleteLoading.value = true;
    try {
      await mediator.http?.session.batchDeleteSessions(sessionCodes);

      const deletedSet = new Set(sessionCodes);
      const beforeLength = list.value.length;
      list.value = list.value.filter(item => !deletedSet.has(item.sessionCode));
      const removedCount = beforeLength - list.value.length;
      count.value = Math.max(0, count.value - removedCount);
      deletedSessionsEvent.value = {
        seq: deletedSessionsEvent.value.seq + 1,
        sessionCodes: [...sessionCodes],
      };
      sessionCodes.forEach(code => invalidateTranscriptOwner(code));

      if (current.value && deletedSet.has(current.value.sessionCode)) {
        mediator.agent?.abortChat();
        if (list.value.length > 0) {
          await chooseSession(list.value[0].sessionCode);
        } else {
          current.value = null;
          installTranscriptEmpty(null);
        }
      }
    } finally {
      isBatchDeleteLoading.value = false;
    }
  };

  /**
   * 提交会话反馈，sessionContentIds 只需要传 user 对应的 sessionContentId
   * @param data - ISessionFeedback
   */
  const postSessionFeedback = (data: ISessionFeedback) => {
    return mediator.http?.session.postSessionFeedback(data);
  };

  // 获取会话反馈原因
  const getSessionFeedbackReasons = (rate: number) => {
    return mediator.http?.session.getSessionFeedbackReasons(rate);
  };

  // 会话重命名（返回接口最新 session，供上层事件直接使用新名称）
  const renameSession = (sessionCode: string) => {
    isRenameLoading.value = true;
    return mediator.http?.session
      .renameSession(sessionCode)
      .then((res: ISession) => {
        updateSessionInList({
          sessionCode: res.sessionCode,
          sessionName: res.sessionName,
        });
        return res;
      })
      .finally(() => {
        isRenameLoading.value = false;
      });
  };

  const resolvePvUploadItem = (item?: IPvFileUploadItem): IPvFileUploadItem => {
    if (!item) {
      throw new Error('Upload failed: empty results');
    }
    return item;
  };

  /**
   * 上传文件到会话。
   * 能解析且 agent_sdk_version < 2.2.2rc25 走旧 upload/{fileName}/；否则（含空字符串 / 缺省）走 pv_files/upload。
   */
  const uploadFile = (sessionCode: string, file: File): Promise<IUploadFileResult | undefined> => {
    const sdkVersion = mediator.agent?.info.value?.agentSdkVersion;
    if (isPvFileUploadSupported(sdkVersion)) {
      return Promise.resolve(mediator.http?.session.uploadPvFiles(sessionCode, [file])).then(res =>
        resolvePvUploadItem(res?.results?.[0]),
      );
    }
    return Promise.resolve(mediator.http?.session.uploadFile(sessionCode, file));
  };

  const uploadFiles = async (sessionCode: string, files: File[]): Promise<IUploadFileResult[]> => {
    const sdkVersion = mediator.agent?.info.value?.agentSdkVersion;
    if (isPvFileUploadSupported(sdkVersion)) {
      const res = await mediator.http?.session.uploadPvFiles(sessionCode, files);
      return res?.results ?? [];
    }
    const results = await Promise.all(files.map(file => mediator.http?.session.uploadFile(sessionCode, file)));
    return results.filter((item): item is IUploadFileResult => !!item);
  };

  const getPvFileDownloadUrl = (sessionCode: string, path: string, options?: GetPvFileDownloadUrlOptions) => {
    return mediator.http?.session.getPvFileDownloadUrl(sessionCode, path, options);
  };

  /** 删除会话 PV 文件。path 为上传回包 id/path，勿二次 encode。 */
  const deletePvFile = (sessionCode: string, path: string) => {
    return mediator.http?.session.deletePvFile(sessionCode, path);
  };

  /**
   * 重置 session 模块状态
   */
  const reset = () => {
    selectionIntent += 1;
    pendingChoiceIntents.clear();
    invalidatedChoiceIntents.clear();
    lookupTranscriptController(mediator.message?.list)?.unbindForSessionReset();
    list.value = [];
    current.value = null;
    page.value = 0;
    numPages.value = 0;
    count.value = 0;
    isCurrentLoading.value = false;
    isListLoading.value = false;
    isLoadingMore.value = false;
    isCreateLoading.value = false;
    isUpdateLoading.value = false;
    isDeleteLoading.value = false;
    isBatchDeleteLoading.value = false;
    isRenameLoading.value = false;
    isForkLoading.value = false;
    resetRevision.value += 1;
  };

  return {
    list,
    current,
    page,
    numPages,
    count,
    hasMore,
    resetRevision,
    deletedSessionsEvent,
    isCurrentLoading,
    isListLoading,
    isLoadingMore,
    isCreateLoading,
    isUpdateLoading,
    isDeleteLoading,
    isBatchDeleteLoading,
    isForkLoading,
    getSessions,
    loadMoreSessions,
    chooseSession,
    getSession,
    createSession,
    forkSession,
    updateSession,
    updateReasoningEffort,
    deleteSession,
    batchDeleteSessions,
    postSessionFeedback,
    getSessionFeedbackReasons,
    renameSession,
    uploadFile,
    uploadFiles,
    getPvFileDownloadUrl,
    deletePvFile,
    reset,
  };
};

export type ISessionModule = ReturnType<typeof useSession>;
