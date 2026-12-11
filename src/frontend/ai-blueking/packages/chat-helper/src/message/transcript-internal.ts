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
import { isRef, toRaw, watch, type Ref } from 'vue';

import { type IMessage, MessageRole } from './type';

import type { IMediatorModule } from '../mediator';

export interface ITranscriptPublicState {
  clearedMessagesEvent: Ref<{ seq: number; sessionCode: string | null }>;
  clearRevision: Ref<number>;
  isDeleteLoading: Ref<boolean>;
  isListLoading: Ref<boolean>;
  list: Ref<IMessage[]>;
}

export interface IViewTicket {
  generation: number;
  lifecycle: number;
  owner: string | null;
  selection: number;
}

export interface IStreamTicket {
  detached?: boolean;
  dirty: boolean;
  isLive: () => boolean;
  lifecycle: number;
  selection: number;
  sessionCode: string;
}

export interface ITranscriptController {
  acceptSnapshot(rows: IMessage[], source: IStreamTicket | undefined): void;
  acceptStandaloneSnapshot(rows: IMessage[]): void;
  bindSelection(): void;
  canMutateForSession(sessionCode?: string): boolean;
  captureView(): IViewTicket;
  clearMessages(): Promise<void>;
  createStreamTicket(sessionCode: string, isLive: () => boolean): IStreamTicket;
  deleteMessages(messages: IMessage[]): Promise<void>;
  detachStream(ticket: IStreamTicket): void;
  getMessages(sessionCode: string): Promise<void> | undefined;
  installEmpty(code: string | null): void;
  invalidateSession(code: string): void;
  isCurrent(ticket: IViewTicket): boolean;
  modifyMessage(message: IMessage): void;
  plusMessage(message: IMessage): boolean;
  canSettleDisplayedWrite(ticket: IViewTicket, row: IMessage): boolean;
  recordLocalEdit(row: IMessage): void;
  refreshFromDirtySnapshot(source: IStreamTicket): void;
  replaceRow(from: IMessage, to: IMessage): boolean;
  reset(): void;
  settleStoppedTurnAllowed(sessionCode?: string): boolean;
  unbindForSessionReset(): void;
}

const TEMP_ID_PREFIX = 'temp_';

const controllers = new WeakMap<object, ITranscriptController>();
const streamTicketByProtocol = new WeakMap<object, IStreamTicket | undefined>();

const listKey = (list: Ref<IMessage[]>): object => toRaw(list) as object;

export const registerTranscriptController = (
  list: Ref<IMessage[]>,
  controller: ITranscriptController,
): void => {
  controllers.set(listKey(list), controller);
};

export const lookupTranscriptController = (
  list: Ref<IMessage[]> | undefined | null,
): ITranscriptController | undefined => {
  if (!list) {
    return undefined;
  }
  return controllers.get(listKey(list));
};

export const runWithStreamTicket = (protocol: object, ticket: IStreamTicket | undefined, fn: () => void): void => {
  const previous = streamTicketByProtocol.get(protocol);
  streamTicketByProtocol.set(protocol, ticket);
  try {
    fn();
  } finally {
    streamTicketByProtocol.set(protocol, previous);
  }
};

export const getActiveStreamTicket = (protocol: object): IStreamTicket | undefined =>
  streamTicketByProtocol.get(protocol);

const rawRow = (row: IMessage): IMessage => toRaw(row) as IMessage;

const isTempId = (value: unknown): boolean => typeof value === 'string' && value.startsWith(TEMP_ID_PREFIX);

const hasPersistedId = (id: IMessage['id']): id is NonNullable<IMessage['id']> =>
  id != null && String(id) !== '' && !isTempId(id);

const persistedIdKey = (id: IMessage['id']): string | null => (hasPersistedId(id) ? `id:${String(id)}` : null);

const messageIdKey = (messageId: IMessage['messageId']): string | null => {
  if (!messageId || isTempId(messageId)) {
    return null;
  }
  return `mid:${messageId}`;
};

const identityKeysOf = (row: IMessage): string[] => {
  const keys: string[] = [];
  const idKey = persistedIdKey(row.id);
  const midKey = messageIdKey(row.messageId);
  if (idKey) {
    keys.push(idKey);
  }
  if (midKey) {
    keys.push(midKey);
  }
  return keys;
};

const rowMatchesKeys = (row: IMessage, keys: Set<string>): boolean =>
  identityKeysOf(row).some(key => keys.has(key));

const inferUniformOwner = (rows: IMessage[]): string | null => {
  if (rows.length === 0) {
    return null;
  }
  let code: string | null = null;
  for (const row of rows) {
    if (!row.sessionCode) {
      return null;
    }
    if (code === null) {
      code = row.sessionCode;
    } else if (code !== row.sessionCode) {
      return null;
    }
  }
  return code;
};

const distinctExplicitCodes = (rows: IMessage[]): Set<string> => {
  const codes = new Set<string>();
  for (const row of rows) {
    if (row.sessionCode) {
      codes.add(row.sessionCode);
    }
  }
  return codes;
};

const hasContradictoryCode = (rows: IMessage[], sessionCode: string): boolean =>
  [...distinctExplicitCodes(rows)].some(code => code !== sessionCode);

interface IReadTicket {
  id: object;
  lifecycle: number;
  localAppends: IMessage[];
  localEdits: Map<string, IMessage>;
  owner: string;
  selection: number;
  sessionCode: string;
  settled: boolean;
  successfulRemovalKeys: Set<string>;
  superseded: boolean;
}

interface IDeleteBatch {
  countedInLoading: boolean;
  detached: boolean;
  error: unknown;
  generation: number;
  id: object;
  lifecycle: number;
  owner: string;
  promise: Promise<void>;
  reject: (reason: unknown) => void;
  reservedRowRefs: IMessage[];
  resolve: () => void;
  selection: number;
  settled: boolean;
  targetKeys: Set<string>;
  targets: IMessage[];
  userIds: Array<NonNullable<IMessage['id']>>;
}

interface IClearGroup {
  canNotify: boolean;
  completed: boolean;
  enrollmentInProgress: number;
  firstError: unknown;
  lifecycle: number;
  owner: string;
  pendingCount: number;
  promise: Promise<void>;
  reject: (reason: unknown) => void;
  resolve: () => void;
}

class TranscriptController implements ITranscriptController {
  private owner: string | null = null;
  private listGeneration = 0;
  private lifecycle = 0;
  private selection = 0;
  private latestRead: IReadTicket | null = null;
  private expectedAssignment: IMessage[] | null = null;
  private selectionBound = false;
  private lastSampledCode: string | null | undefined = undefined;
  private readonly pendingDeletes = new Map<string, IDeleteBatch[]>();
  private readonly pendingClears = new Map<string, IClearGroup>();
  private readonly reservedIdentities = new Map<string, IDeleteBatch>();
  private readonly reservedRows = new WeakMap<object, IDeleteBatch>();
  private readonly rowPositions = new WeakMap<object, number>();
  private positionGeneration = -1;
  private nextPosition = 0;
  private deleteLoadingCount = 0;
  private readonly activeStreams = new Set<IStreamTicket>();
  private dirtyRefreshInFlight = false;
  private dirtyRefreshTrailing = false;

  constructor(
    private readonly mediator: IMediatorModule,
    private readonly state: ITranscriptPublicState,
  ) {
    watch(
      this.state.list,
      newList => {
        const raw = toRaw(newList) as IMessage[];
        if (this.expectedAssignment !== null && raw === this.expectedAssignment) {
          this.expectedAssignment = null;
          return;
        }
        this.expectedAssignment = null;
        this.advanceGeneration();
        this.invalidateRead();
        this.resetPositions();
        this.owner = inferUniformOwner(newList);
      },
      { flush: 'sync' },
    );
    this.bindSelection();
  }

  bindSelection(): void {
    if (this.selectionBound) {
      return;
    }
    const current = this.mediator.session?.current;
    if (!current) {
      return;
    }
    this.selectionBound = true;
    this.lastSampledCode = current.value?.sessionCode ?? null;
    if (isRef(current)) {
      watch(
        () => current.value?.sessionCode,
        (next, prev) => {
          if (next === prev) {
            return;
          }
          this.selection += 1;
          this.listGeneration += 1;
          this.lastSampledCode = next ?? null;
          this.invalidateRead();
          this.invalidateStreamRights();
        },
        { flush: 'sync' },
      );
    }
  }

  captureView(): IViewTicket {
    this.ensureSelection();
    return {
      owner: this.owner,
      lifecycle: this.lifecycle,
      selection: this.selection,
      generation: this.listGeneration,
    };
  }

  isCurrent(ticket: IViewTicket): boolean {
    this.ensureSelection();
    return (
      ticket.lifecycle === this.lifecycle &&
      ticket.selection === this.selection &&
      ticket.generation === this.listGeneration
    );
  }

  installEmpty(code: string | null): void {
    this.ensureSelection();
    this.advanceGeneration();
    this.owner = code;
    this.invalidateRead();
    this.resetPositions();
    this.publishList([]);
  }

  invalidateSession(code: string): void {
    this.detachOwner(code);
  }

  unbindForSessionReset(): void {
    this.ensureSelection();
    this.detachAllLiveRecords();
    this.advanceGeneration();
    this.owner = null;
    this.resetPositions();
    this.publishList([]);
    this.state.isListLoading.value = false;
    this.deleteLoadingCount = 0;
    this.state.isDeleteLoading.value = false;
  }

  reset(): void {
    this.lifecycle += 1;
    this.unbindForSessionReset();
  }

  createStreamTicket(sessionCode: string, isLive: () => boolean): IStreamTicket {
    this.ensureSelection();
    const ticket: IStreamTicket = {
      sessionCode,
      lifecycle: this.lifecycle,
      selection: this.selection,
      dirty: false,
      detached: false,
      isLive: () =>
        isLive() && ticket.lifecycle === this.lifecycle && ticket.selection === this.selection && !ticket.detached,
    };
    this.activeStreams.add(ticket);
    return ticket;
  }

  detachStream(ticket: IStreamTicket): void {
    ticket.detached = true;
    this.activeStreams.delete(ticket);
  }

  acceptSnapshot(rows: IMessage[], source: IStreamTicket | undefined): void {
    this.ensureSelection();
    if (!source) {
      this.acceptStandaloneSnapshot(rows);
      return;
    }
    if (!this.isStreamTicketValid(source)) {
      return;
    }
    if (hasContradictoryCode(rows, source.sessionCode)) {
      return;
    }
    if (source.dirty) {
      this.refreshFromDirtySnapshot(source);
      return;
    }
    this.commitSnapshot(rows, source.sessionCode, source);
  }

  acceptStandaloneSnapshot(rows: IMessage[]): void {
    this.ensureSelection();
    const currentCode = this.getCurrentSessionCode();
    const hasSession = this.hasSessionModule();
    if (hasSession) {
      if (!currentCode) {
        return;
      }
      if (inferUniformOwner(rows) !== currentCode) {
        return;
      }
      this.commitSnapshot(rows, currentCode, undefined);
      return;
    }
    const owner = inferUniformOwner(rows);
    this.commitSnapshot(rows, owner, undefined);
  }

  refreshFromDirtySnapshot(source: IStreamTicket): void {
    this.ensureSelection();
    if (!this.isStreamTicketValid(source)) {
      return;
    }
    if (this.dirtyRefreshInFlight) {
      this.dirtyRefreshTrailing = true;
      return;
    }
    this.dirtyRefreshInFlight = true;
    const request = this.getMessages(source.sessionCode);
    const finalize = () => {
      this.dirtyRefreshInFlight = false;
      if (!this.dirtyRefreshTrailing) {
        return;
      }
      this.dirtyRefreshTrailing = false;
      if (this.isStreamTicketValid(source)) {
        this.refreshFromDirtySnapshot(source);
      }
    };
    if (!request) {
      finalize();
      return;
    }
    void request.then(finalize, finalize);
  }

  getMessages(sessionCode: string): Promise<void> | undefined {
    this.ensureSelection();
    const request = this.mediator.http?.message.getMessages(sessionCode);
    if (!request) {
      return undefined;
    }
    const eligible = this.isGetEligible(sessionCode);
    const ticket: IReadTicket | null = eligible
      ? {
          id: {},
          owner: sessionCode,
          sessionCode,
          lifecycle: this.lifecycle,
          selection: this.selection,
          successfulRemovalKeys: new Set<string>(),
          localAppends: [],
          localEdits: new Map<string, IMessage>(),
          superseded: false,
          settled: false,
        }
      : null;
    if (ticket) {
      this.invalidateRead();
      this.latestRead = ticket;
      this.state.isListLoading.value = true;
    }
    return request
      .then(res => {
        if (!ticket || this.latestRead !== ticket || ticket.superseded) {
          return;
        }
        this.ensureSelection();
        if (ticket.lifecycle !== this.lifecycle || ticket.selection !== this.selection) {
          return;
        }
        if (this.hasSessionModule()) {
          const currentCode = this.getCurrentSessionCode();
          if (currentCode !== sessionCode) {
            return;
          }
        }
        if (hasContradictoryCode(res, sessionCode)) {
          throw new Error('Message list response contains a conflicting session_code');
        }
        const merged = this.mergeReadResult(res, ticket);
        this.advanceGeneration();
        this.owner = sessionCode;
        this.resetPositions();
        this.publishList(merged);
      })
      ['finally'](() => {
        if (!ticket) {
          return;
        }
        ticket.settled = true;
        if (this.latestRead === ticket) {
          this.latestRead = null;
          this.state.isListLoading.value = false;
        }
      });
  }

  async deleteMessages(messages: IMessage[]): Promise<void> {
    this.ensureSelection();
    if (messages.length === 0) {
      return;
    }
    const owner = this.requireDestructiveOwner(messages);
    if (owner === null) {
      throw new Error('Cannot delete messages without a proven transcript owner');
    }
    const resolved = this.resolveCanonicalTargets(messages, owner);
    const userTargets = resolved.filter(item => item.role === MessageRole.User);
    if (userTargets.length === 0) {
      return;
    }
    if (userTargets.some(item => !hasPersistedId(item.id))) {
      throw new Error('Cannot delete messages before they are persisted');
    }
    const backend = this.mediator.http?.message.batchDeleteMessages;
    if (!backend) {
      throw new Error('Message delete backend is unavailable');
    }
    const batches = this.enrollPhysicalBatches(owner, resolved);
    if (batches.length === 0) {
      return;
    }
    await Promise.all(batches.map(batch => batch.promise));
  }

  async clearMessages(): Promise<void> {
    this.ensureSelection();
    const snapshot = [...this.state.list.value];
    const owner = this.resolveClearOwner(snapshot);
    if (owner === null) {
      return;
    }
    const group = this.joinClearGroup(owner);
    group.enrollmentInProgress += 1;
    try {
      const unsettled = this.pendingDeletes.get(owner) ?? [];
      for (const batch of unsettled) {
        if (!batch.settled && !batch.detached) {
          this.enrollBatchInGroup(group, batch);
        }
      }
      const uncovered = this.uncoveredTargets(owner, snapshot);
      const userTargets = uncovered.filter(item => item.role === MessageRole.User);
      const localOnly = uncovered.length > 0 && userTargets.length === 0;
      if (userTargets.some(item => !hasPersistedId(item.id))) {
        throw new Error('Cannot delete messages before they are persisted');
      }
      if (userTargets.length > 0) {
        const backend = this.mediator.http?.message.batchDeleteMessages;
        if (!backend) {
          throw new Error('Message delete backend is unavailable');
        }
        const batches = this.enrollPhysicalBatches(owner, uncovered);
        for (const batch of batches) {
          this.enrollBatchInGroup(group, batch);
        }
      } else if (localOnly) {
        if (unsettled.some(batch => !batch.settled && !batch.detached)) {
          const captured = uncovered.map(rawRow);
          const waiter = Promise.all(unsettled.map(batch => batch.promise)).then(() => {
            if (this.owner === owner && this.lifecycle === group.lifecycle) {
              const capturedSet = new Set(captured);
              this.publishList(this.state.list.value.filter(item => !capturedSet.has(rawRow(item))));
              this.maskReadIdentities(owner, captured);
            }
          });
          this.enrollPromiseInGroup(group, waiter);
        } else {
          const capturedSet = new Set(uncovered.map(rawRow));
          this.publishList(this.state.list.value.filter(item => !capturedSet.has(rawRow(item))));
          this.maskReadIdentities(owner, uncovered);
        }
      }
    } catch (error) {
      group.firstError = group.firstError ?? error;
    } finally {
      group.enrollmentInProgress -= 1;
      this.tryCompleteClearGroup(group);
    }
    await group.promise;
  }

  plusMessage(message: IMessage): boolean {
    this.ensureSelection();
    if (!this.canAppendToDisplayed(message)) {
      return false;
    }
    const rows = this.state.list.value;
    if (rows.length === 0) {
      this.initializeOwnerOnEmptyAppend(message);
    }
    rows.push(message);
    this.assignAppendPosition(message);
    if (
      this.latestRead &&
      !this.latestRead.superseded &&
      (this.owner === null || this.latestRead.owner === this.owner)
    ) {
      this.latestRead.localAppends.push(message);
    }
    return true;
  }

  canSettleDisplayedWrite(ticket: IViewTicket, row: IMessage): boolean {
    this.ensureSelection();
    if (ticket.lifecycle !== this.lifecycle || ticket.selection !== this.selection) {
      return false;
    }
    if (ticket.owner !== this.owner) {
      return false;
    }
    const current = this.getCurrentSessionCode();
    if (this.hasSessionModule() && current !== null && ticket.owner !== null && current !== ticket.owner) {
      return false;
    }
    return this.state.list.value.some(item => rawRow(item) === rawRow(row));
  }

  modifyMessage(message: IMessage): void {
    this.ensureSelection();
    const index = this.findUniqueRowIndex(message);
    if (index === -1) {
      return;
    }
    const prev = this.state.list.value[index];
    this.transferPosition(prev, message);
    this.recordLocalEdit(message);
    const next = this.state.list.value.slice();
    next[index] = message;
    this.publishList(next);
  }

  recordLocalEdit(row: IMessage): void {
    if (!this.latestRead || this.latestRead.superseded) {
      return;
    }
    for (const key of identityKeysOf(row)) {
      this.latestRead.localEdits.set(key, row);
    }
  }

  replaceRow(from: IMessage, to: IMessage): boolean {
    const index = this.state.list.value.findIndex(item => rawRow(item) === rawRow(from));
    if (index === -1) {
      return false;
    }
    this.transferPosition(from, to);
    this.recordLocalEdit(to);
    const next = this.state.list.value.slice();
    next[index] = to;
    this.publishList(next);
    if (this.latestRead) {
      const appendIndex = this.latestRead.localAppends.findIndex(item => rawRow(item) === rawRow(from));
      if (appendIndex !== -1) {
        this.latestRead.localAppends[appendIndex] = to;
      }
    }
    return true;
  }

  canMutateForSession(sessionCode?: string): boolean {
    this.ensureSelection();
    if (!sessionCode) {
      return this.owner !== null || !this.hasSessionModule();
    }
    if (this.owner !== null && this.owner !== sessionCode) {
      return false;
    }
    const current = this.getCurrentSessionCode();
    if (this.hasSessionModule() && current !== null && current !== sessionCode) {
      return false;
    }
    return true;
  }

  settleStoppedTurnAllowed(sessionCode?: string): boolean {
    return this.canMutateForSession(sessionCode);
  }

  private commitSnapshot(rows: IMessage[], owner: string | null, source: IStreamTicket | undefined): void {
    if (source) {
      this.supersedeReadForOwner(source.sessionCode);
    } else {
      this.invalidateRead();
    }
    this.advanceGeneration();
    this.owner = owner;
    this.resetPositions();
    this.publishList(rows);
  }

  private isStreamTicketValid(source: IStreamTicket): boolean {
    if (!source.isLive()) {
      return false;
    }
    if (source.lifecycle !== this.lifecycle || source.selection !== this.selection) {
      return false;
    }
    const current = this.getCurrentSessionCode();
    if (this.hasSessionModule() && current !== null && current !== source.sessionCode) {
      return false;
    }
    return true;
  }

  private isGetEligible(sessionCode: string): boolean {
    if (!this.hasSessionModule()) {
      return true;
    }
    const current = this.getCurrentSessionCode();
    if (current === null) {
      return false;
    }
    if (current !== sessionCode) {
      return false;
    }
    return true;
  }

  private mergeReadResult(serverRows: IMessage[], ticket: IReadTicket): IMessage[] {
    const masked = serverRows.filter(row => !rowMatchesKeys(row, ticket.successfulRemovalKeys));
    const used = new Set<string>();
    const merged: IMessage[] = [];
    for (const serverRow of masked) {
      const keys = identityKeysOf(serverRow);
      keys.forEach(key => used.add(key));
      const localEdit = keys.map(key => ticket.localEdits.get(key)).find(Boolean);
      if (localEdit) {
        merged.push({
          ...localEdit,
          id: serverRow.id ?? localEdit.id,
          messageId: serverRow.messageId ?? localEdit.messageId,
        });
      } else {
        merged.push(serverRow);
      }
    }
    for (const append of ticket.localAppends) {
      if (rowMatchesKeys(append, ticket.successfulRemovalKeys)) {
        continue;
      }
      const keys = identityKeysOf(append);
      if (keys.some(key => used.has(key))) {
        continue;
      }
      keys.forEach(key => used.add(key));
      merged.push(append);
    }
    return merged;
  }

  private requireDestructiveOwner(requested: IMessage[]): string | null {
    const rowCodes = distinctExplicitCodes(requested);
    if (rowCodes.size > 1) {
      return null;
    }
    if (this.owner === null) {
      return null;
    }
    if (rowCodes.size === 1 && !rowCodes.has(this.owner)) {
      return null;
    }
    const current = this.getCurrentSessionCode();
    if (this.hasSessionModule()) {
      if (current === null || current !== this.owner) {
        return null;
      }
    }
    return this.owner;
  }

  private resolveClearOwner(snapshot: IMessage[]): string | null {
    const rowCodes = distinctExplicitCodes(snapshot);
    if (rowCodes.size > 1) {
      return null;
    }
    if (this.owner === null) {
      return null;
    }
    if (rowCodes.size === 1 && !rowCodes.has(this.owner)) {
      return null;
    }
    const current = this.getCurrentSessionCode();
    if (this.hasSessionModule()) {
      if (current === null || current !== this.owner) {
        return null;
      }
    }
    return this.owner;
  }

  private resolveCanonicalTargets(inputs: IMessage[], owner: string): IMessage[] {
    const resolved: IMessage[] = [];
    const seen = new Set<object>();
    for (const input of inputs) {
      if (input.sessionCode && input.sessionCode !== owner) {
        throw new Error('Cannot delete messages that belong to another session');
      }
      const canonical = this.matchCanonicalRow(input, owner);
      if (!canonical) {
        throw new Error('Cannot delete messages that are not in the current transcript');
      }
      const raw = rawRow(canonical);
      if (seen.has(raw)) {
        continue;
      }
      seen.add(raw);
      resolved.push(canonical);
    }
    return resolved;
  }

  private matchCanonicalRow(input: IMessage, owner: string): IMessage | undefined {
    const currentRows = this.state.list.value;
    const pendingRows = (this.pendingDeletes.get(owner) ?? []).flatMap(batch => batch.targets);
    const haystack = [...currentRows, ...pendingRows];
    const byRef = haystack.find(item => rawRow(item) === rawRow(input));
    const idKey = persistedIdKey(input.id);
    const midKey = messageIdKey(input.messageId);
    const byId = idKey ? haystack.filter(item => persistedIdKey(item.id) === idKey) : [];
    const byMid = midKey ? haystack.filter(item => messageIdKey(item.messageId) === midKey) : [];
    const uniqueById = uniqueRaw(byId);
    const uniqueByMid = uniqueRaw(byMid);
    if (uniqueById.length > 1 || uniqueByMid.length > 1) {
      throw new Error('Message identity is ambiguous');
    }
    const idHit = uniqueById[0];
    const midHit = uniqueByMid[0];
    if (idHit && midHit && rawRow(idHit) !== rawRow(midHit)) {
      throw new Error('Message identity is conflicting');
    }
    const identityHit = idHit ?? midHit;
    if (byRef && identityHit && rawRow(byRef) !== rawRow(identityHit)) {
      throw new Error('Message identity is conflicting');
    }
    return byRef ?? identityHit;
  }

  private enrollPhysicalBatches(owner: string, targets: IMessage[]): IDeleteBatch[] {
    this.ensurePositions();
    const involved: IDeleteBatch[] = [];
    const uncovered: IMessage[] = [];
    for (const target of targets) {
      const existing = this.findReservedBatch(owner, target);
      if (existing) {
        this.associateCompanions(existing, [target]);
        if (!involved.includes(existing)) {
          involved.push(existing);
        }
        continue;
      }
      uncovered.push(target);
    }
    if (uncovered.length === 0) {
      return involved;
    }
    const userIds = uniqueUserIds(uncovered);
    if (userIds.length === 0) {
      const preceding = this.findPrecedingUserBatch(owner, uncovered);
      if (preceding) {
        this.associateCompanions(preceding, uncovered);
        if (!involved.includes(preceding)) {
          involved.push(preceding);
        }
        return involved;
      }
      return involved;
    }
    const batch = this.createBatch(owner, uncovered, userIds);
    this.publishOptimisticRemoval(batch);
    this.dispatchBatch(batch);
    involved.push(batch);
    return involved;
  }

  private createBatch(
    owner: string,
    targets: IMessage[],
    userIds: Array<NonNullable<IMessage['id']>>,
  ): IDeleteBatch {
    let resolve!: () => void;
    let reject!: (reason: unknown) => void;
    const promise = new Promise<void>((res, rej) => {
      resolve = res;
      reject = rej;
    });
    const batch: IDeleteBatch = {
      id: {},
      owner,
      lifecycle: this.lifecycle,
      selection: this.selection,
      generation: this.listGeneration,
      targets: targets.map(rawRow),
      targetKeys: new Set(targets.flatMap(identityKeysOf)),
      userIds,
      promise,
      resolve,
      reject,
      settled: false,
      detached: false,
      countedInLoading: false,
      error: undefined,
      reservedRowRefs: [],
    };
    const buckets = this.pendingDeletes.get(owner) ?? [];
    buckets.push(batch);
    this.pendingDeletes.set(owner, buckets);
    for (const target of batch.targets) {
      const raw = rawRow(target);
      this.reservedRows.set(raw, batch);
      batch.reservedRowRefs.push(raw);
      for (const key of identityKeysOf(target)) {
        this.reservedIdentities.set(reserveKey(owner, batch.lifecycle, key), batch);
      }
    }
    return batch;
  }

  private dispatchBatch(batch: IDeleteBatch): void {
    this.bumpDeleteLoading(batch, 1);
    const run = async () => {
      try {
        await this.mediator.http?.message.batchDeleteMessages(batch.userIds);
        if (!batch.detached && batch.lifecycle === this.lifecycle) {
          this.onDeleteSuccess(batch);
        }
        batch.resolve();
      } catch (error) {
        batch.error = error;
        if (!batch.detached && this.canRollback(batch)) {
          this.rollbackBatch(batch);
        }
        batch.reject(error);
      } finally {
        this.releaseBatch(batch);
      }
    };
    void run();
  }

  private onDeleteSuccess(batch: IDeleteBatch): void {
    this.unionSuccessfulKeys(batch.owner, batch.targetKeys);
    if (this.owner === batch.owner) {
      this.publishList(this.state.list.value.filter(item => !this.matchesBatch(item, batch)));
    }
    this.markStreamsDirty(batch.owner);
  }

  private canRollback(batch: IDeleteBatch): boolean {
    return (
      batch.lifecycle === this.lifecycle &&
      batch.owner === this.owner &&
      batch.selection === this.selection &&
      batch.generation === this.listGeneration
    );
  }

  private rollbackBatch(batch: IDeleteBatch): void {
    this.ensurePositions();
    const current = [...this.state.list.value];
    const liveKeys = new Set(current.flatMap(identityKeysOf));
    const liveRefs = new Set(current.map(rawRow));
    const restored = current.slice();
    for (const target of batch.targets) {
      const keys = identityKeysOf(target);
      const alreadyLive = liveRefs.has(rawRow(target)) || keys.some(key => liveKeys.has(key));
      if (alreadyLive) {
        continue;
      }
      const position = this.rowPositions.get(rawRow(target)) ?? Number.MAX_SAFE_INTEGER;
      let insertAt = restored.length;
      for (let index = 0; index < restored.length; index += 1) {
        const otherPos = this.rowPositions.get(rawRow(restored[index]));
        if (otherPos !== undefined && otherPos > position) {
          insertAt = index;
          break;
        }
      }
      restored.splice(insertAt, 0, target);
      liveRefs.add(rawRow(target));
      keys.forEach(key => liveKeys.add(key));
    }
    this.publishList(restored);
    if (this.latestRead && this.latestRead.owner === batch.owner && !this.latestRead.superseded) {
      for (const target of batch.targets) {
        if (!this.latestRead.localAppends.some(item => rawRow(item) === rawRow(target))) {
          this.latestRead.localAppends.push(target);
        }
      }
    }
  }

  private publishOptimisticRemoval(batch: IDeleteBatch): void {
    const targetRefs = new Set(batch.targets.map(rawRow));
    this.publishList(this.state.list.value.filter(item => !targetRefs.has(rawRow(item))));
    if (this.latestRead && this.latestRead.owner === batch.owner && !this.latestRead.superseded) {
      this.latestRead.localAppends = this.latestRead.localAppends.filter(item => !targetRefs.has(rawRow(item)));
    }
  }

  private releaseBatch(batch: IDeleteBatch): void {
    batch.settled = true;
    const buckets = this.pendingDeletes.get(batch.owner);
    if (buckets) {
      const next = buckets.filter(item => item !== batch);
      if (next.length > 0) {
        this.pendingDeletes.set(batch.owner, next);
      } else {
        this.pendingDeletes.delete(batch.owner);
      }
    }
    for (const key of batch.targetKeys) {
      const reserve = reserveKey(batch.owner, batch.lifecycle, key);
      if (this.reservedIdentities.get(reserve) === batch) {
        this.reservedIdentities.delete(reserve);
      }
    }
    for (const row of batch.reservedRowRefs) {
      if (this.reservedRows.get(row) === batch) {
        this.reservedRows.delete(row);
      }
    }
    this.bumpDeleteLoading(batch, -1);
    this.notifyClearGroups(batch);
  }

  private joinClearGroup(owner: string): IClearGroup {
    const existing = this.pendingClears.get(owner);
    if (existing && !existing.completed) {
      return existing;
    }
    let resolve!: () => void;
    let reject!: (reason: unknown) => void;
    const promise = new Promise<void>((res, rej) => {
      resolve = res;
      reject = rej;
    });
    const group: IClearGroup = {
      owner,
      lifecycle: this.lifecycle,
      pendingCount: 0,
      enrollmentInProgress: 0,
      firstError: undefined,
      completed: false,
      canNotify: true,
      promise,
      resolve,
      reject,
    };
    this.pendingClears.set(owner, group);
    return group;
  }

  private enrollBatchInGroup(group: IClearGroup, batch: IDeleteBatch): void {
    this.enrollPromiseInGroup(group, batch.promise);
  }

  private enrollPromiseInGroup(group: IClearGroup, promise: Promise<void>): void {
    group.pendingCount += 1;
    void promise.then(
      () => {
        group.pendingCount -= 1;
        this.tryCompleteClearGroup(group);
      },
      error => {
        group.firstError = group.firstError ?? error;
        group.pendingCount -= 1;
        this.tryCompleteClearGroup(group);
      },
    );
  }

  private tryCompleteClearGroup(group: IClearGroup): void {
    if (group.completed || group.enrollmentInProgress > 0 || group.pendingCount > 0) {
      return;
    }
    group.completed = true;
    if (this.pendingClears.get(group.owner) === group) {
      this.pendingClears.delete(group.owner);
    }
    if (group.firstError !== undefined) {
      group.reject(group.firstError);
      return;
    }
    if (group.canNotify && group.owner && group.lifecycle === this.lifecycle) {
      this.state.clearRevision.value += 1;
      this.state.clearedMessagesEvent.value = {
        seq: this.state.clearedMessagesEvent.value.seq + 1,
        sessionCode: group.owner,
      };
    }
    group.resolve();
  }

  private notifyClearGroups(batch: IDeleteBatch): void {
    const group = this.pendingClears.get(batch.owner);
    if (!group || group.completed) {
      return;
    }
    this.tryCompleteClearGroup(group);
  }

  private uncoveredTargets(owner: string, snapshot: IMessage[]): IMessage[] {
    return snapshot.filter(item => !this.findReservedBatch(owner, item));
  }

  private findReservedBatch(owner: string, row: IMessage): IDeleteBatch | undefined {
    const byRef = this.reservedRows.get(rawRow(row));
    if (
      byRef &&
      !byRef.settled &&
      byRef.owner === owner &&
      byRef.lifecycle === this.lifecycle &&
      !byRef.detached
    ) {
      return byRef;
    }
    for (const key of identityKeysOf(row)) {
      const reserved = this.reservedIdentities.get(reserveKey(owner, this.lifecycle, key));
      if (reserved && !reserved.settled && !reserved.detached) {
        return reserved;
      }
    }
    return undefined;
  }

  private associateCompanions(batch: IDeleteBatch, rows: IMessage[]): void {
    for (const row of rows) {
      const raw = rawRow(row);
      if (!batch.targets.some(item => rawRow(item) === raw)) {
        batch.targets.push(raw);
      }
      for (const key of identityKeysOf(row)) {
        batch.targetKeys.add(key);
        this.reservedIdentities.set(reserveKey(batch.owner, batch.lifecycle, key), batch);
      }
      this.reservedRows.set(raw, batch);
      if (!batch.reservedRowRefs.includes(raw)) {
        batch.reservedRowRefs.push(raw);
      }
    }
  }

  private findPrecedingUserBatch(owner: string, companions: IMessage[]): IDeleteBatch | undefined {
    const rows = this.state.list.value;
    const companionSet = new Set(companions.map(rawRow));
    let precedingUser: IMessage | undefined;
    for (const row of rows) {
      if (row.role === MessageRole.User) {
        precedingUser = row;
      }
      if (companionSet.has(rawRow(row))) {
        break;
      }
    }
    if (!precedingUser) {
      const batches = this.pendingDeletes.get(owner) ?? [];
      return batches.find(batch => !batch.settled && !batch.detached);
    }
    return this.findReservedBatch(owner, precedingUser);
  }

  private matchesBatch(item: IMessage, batch: IDeleteBatch): boolean {
    return batch.targets.some(target => rawRow(target) === rawRow(item)) || rowMatchesKeys(item, batch.targetKeys);
  }

  private unionSuccessfulKeys(owner: string, keys: Set<string>): void {
    if (this.latestRead && this.latestRead.owner === owner && !this.latestRead.superseded) {
      keys.forEach(key => this.latestRead?.successfulRemovalKeys.add(key));
    }
  }

  private maskReadIdentities(owner: string, rows: IMessage[]): void {
    const keys = new Set(rows.flatMap(identityKeysOf));
    this.unionSuccessfulKeys(owner, keys);
  }

  private markStreamsDirty(owner: string): void {
    for (const ticket of this.activeStreams) {
      if (ticket.sessionCode === owner && ticket.isLive()) {
        ticket.dirty = true;
      }
    }
  }

  private canAppendToDisplayed(message: IMessage): boolean {
    const code = message.sessionCode;
    if (!code) {
      return true;
    }
    if (this.owner !== null && this.owner !== code) {
      return false;
    }
    const current = this.getCurrentSessionCode();
    if (this.hasSessionModule() && current !== null && current !== code) {
      return false;
    }
    return true;
  }

  private initializeOwnerOnEmptyAppend(message: IMessage): void {
    if (this.owner !== null || !message.sessionCode) {
      return;
    }
    const current = this.getCurrentSessionCode();
    if (this.hasSessionModule() && current !== null && current !== message.sessionCode) {
      return;
    }
    this.owner = message.sessionCode;
  }

  private findUniqueRowIndex(message: IMessage): number {
    const rows = this.state.list.value;
    const byRef = rows.findIndex(item => rawRow(item) === rawRow(message));
    if (byRef !== -1) {
      return byRef;
    }
    const idKey = persistedIdKey(message.id);
    const midKey = messageIdKey(message.messageId);
    const idMatches = idKey ? rows.reduce<number[]>((acc, item, index) => {
      if (persistedIdKey(item.id) === idKey) {
        acc.push(index);
      }
      return acc;
    }, []) : [];
    const midMatches = midKey ? rows.reduce<number[]>((acc, item, index) => {
      if (messageIdKey(item.messageId) === midKey) {
        acc.push(index);
      }
      return acc;
    }, []) : [];
    if (idMatches.length > 1 || midMatches.length > 1) {
      return -1;
    }
    if (idMatches.length === 1 && midMatches.length === 1 && idMatches[0] !== midMatches[0]) {
      return -1;
    }
    if (idMatches.length === 1) {
      return idMatches[0];
    }
    if (midMatches.length === 1) {
      return midMatches[0];
    }
    return -1;
  }

  private ensureSelection(): void {
    this.bindSelection();
    const code = this.getCurrentSessionCode();
    const hasSession = this.hasSessionModule();
    if (!hasSession) {
      return;
    }
    if (this.lastSampledCode === undefined) {
      this.lastSampledCode = code;
      return;
    }
    if (code !== this.lastSampledCode) {
      this.selection += 1;
      this.listGeneration += 1;
      this.lastSampledCode = code;
      this.invalidateRead();
      this.invalidateStreamRights();
    }
  }

  private publishList(next: IMessage[]): void {
    this.expectedAssignment = toRaw(next) as IMessage[];
    this.state.list.value = next;
  }

  private advanceGeneration(): void {
    this.listGeneration += 1;
  }

  private invalidateRead(): void {
    if (!this.latestRead) {
      this.state.isListLoading.value = false;
      return;
    }
    this.latestRead.superseded = true;
    this.latestRead.localAppends.length = 0;
    this.latestRead.localEdits.clear();
    this.latestRead.successfulRemovalKeys.clear();
    this.latestRead = null;
    this.state.isListLoading.value = false;
  }

  private supersedeReadForOwner(owner: string): void {
    if (this.latestRead && this.latestRead.owner === owner) {
      this.invalidateRead();
    }
  }

  private invalidateStreamRights(): void {
    for (const ticket of this.activeStreams) {
      ticket.detached = true;
    }
  }

  private detachOwner(code: string): void {
    const batches = this.pendingDeletes.get(code) ?? [];
    for (const batch of batches) {
      this.detachBatch(batch);
    }
    this.pendingDeletes.delete(code);
    const group = this.pendingClears.get(code);
    if (group) {
      group.canNotify = false;
      this.pendingClears.delete(code);
    }
    for (const ticket of [...this.activeStreams]) {
      if (ticket.sessionCode === code) {
        this.detachStream(ticket);
      }
    }
    if (this.latestRead?.owner === code) {
      this.invalidateRead();
    }
  }

  private detachAllLiveRecords(): void {
    for (const owner of [...this.pendingDeletes.keys()]) {
      this.detachOwner(owner);
    }
    for (const group of this.pendingClears.values()) {
      group.canNotify = false;
    }
    this.pendingClears.clear();
    for (const ticket of [...this.activeStreams]) {
      this.detachStream(ticket);
    }
    this.invalidateRead();
  }

  private detachBatch(batch: IDeleteBatch): void {
    if (batch.detached) {
      return;
    }
    batch.detached = true;
    this.bumpDeleteLoading(batch, -1);
  }

  private bumpDeleteLoading(batch: IDeleteBatch, delta: number): void {
    if (batch.lifecycle !== this.lifecycle) {
      return;
    }
    if (delta > 0) {
      if (batch.countedInLoading || batch.detached) {
        return;
      }
      batch.countedInLoading = true;
      this.deleteLoadingCount += 1;
    } else if (batch.countedInLoading) {
      batch.countedInLoading = false;
      this.deleteLoadingCount = Math.max(0, this.deleteLoadingCount - 1);
    }
    this.state.isDeleteLoading.value = this.deleteLoadingCount > 0;
  }

  private ensurePositions(): void {
    if (this.positionGeneration === this.listGeneration) {
      return;
    }
    this.nextPosition = 0;
    for (const row of this.state.list.value) {
      this.rowPositions.set(rawRow(row), this.nextPosition);
      this.nextPosition += 1;
    }
    this.positionGeneration = this.listGeneration;
  }

  private resetPositions(): void {
    this.positionGeneration = -1;
    this.nextPosition = 0;
  }

  private assignAppendPosition(row: IMessage): void {
    if (this.positionGeneration !== this.listGeneration) {
      return;
    }
    if (!this.rowPositions.has(rawRow(row))) {
      this.rowPositions.set(rawRow(row), this.nextPosition);
      this.nextPosition += 1;
    }
  }

  private transferPosition(from: IMessage, to: IMessage): void {
    const position = this.rowPositions.get(rawRow(from));
    if (position !== undefined) {
      this.rowPositions.set(rawRow(to), position);
    }
  }

  private hasSessionModule(): boolean {
    return Boolean(this.mediator.session?.current);
  }

  private getCurrentSessionCode(): string | null {
    return this.mediator.session?.current?.value?.sessionCode ?? null;
  }
}

const uniqueRaw = (rows: IMessage[]): IMessage[] => {
  const seen = new Set<object>();
  const unique: IMessage[] = [];
  for (const row of rows) {
    const raw = rawRow(row);
    if (seen.has(raw)) {
      continue;
    }
    seen.add(raw);
    unique.push(row);
  }
  return unique;
};

const uniqueUserIds = (rows: IMessage[]): Array<NonNullable<IMessage['id']>> => {
  const ids: Array<NonNullable<IMessage['id']>> = [];
  const seen = new Set<string>();
  for (const row of rows) {
    if (row.role !== MessageRole.User || !hasPersistedId(row.id)) {
      continue;
    }
    const key = String(row.id);
    if (seen.has(key)) {
      continue;
    }
    seen.add(key);
    ids.push(row.id);
  }
  return ids;
};

const reserveKey = (owner: string, lifecycle: number, identity: string): string =>
  `${owner}:${lifecycle}:${identity}`;

export const createTranscriptController = (
  mediator: IMediatorModule,
  state: ITranscriptPublicState,
): ITranscriptController => new TranscriptController(mediator, state);
