/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 */

import { toWireDeclarations } from './wire';

import type { PageTool, PageToolDeclaration } from './types';

export interface PageToolRegistry {
  dispose: () => void;
  freezeDeclarations: () => PageToolDeclaration[];
  get: (name: string) => PageTool | undefined;
  list: () => PageTool[];
  register: (tools: PageTool[]) => () => void;
  revoke: () => void;
}

/** Helper-instance-isolated registry. Host registers and gets dispose. */
export function createPageToolRegistry(): PageToolRegistry {
  let tools: PageTool[] = [];
  let frozen: PageToolDeclaration[] | null = null;

  const register = (next: PageTool[]) => {
    tools = [...next];
    frozen = null;
    return () => {
      tools = [];
      frozen = null;
    };
  };

  const revoke = () => {
    tools = [];
    frozen = null;
  };

  return {
    register,
    dispose: revoke,
    revoke,
    list: () => tools,
    get: name => tools.find(tool => tool.name === name),
    freezeDeclarations: () => {
      frozen = toWireDeclarations(tools);
      return frozen;
    },
  };
}
