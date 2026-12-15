/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 */

import type { IChatHelper } from '../types';
import type { PageTool } from '@blueking/chat-helper';

/** Bind host pageTools onto a helper-instance-isolated registry. */
export function syncHelperPageTools(
  helper: IChatHelper | null | undefined,
  tools: PageTool[] | undefined,
): (() => void) | undefined {
  const api = helper?.agent?.pageTools;
  if (!api?.register) {
    return undefined;
  }
  api.revoke?.();
  return api.register(tools ?? []);
}

export function disposeHelperPageTools(helper: IChatHelper | null | undefined): void {
  // Revoke only: dispose would permanently disable a shared helper instance.
  helper?.agent?.pageTools?.revoke?.();
}
