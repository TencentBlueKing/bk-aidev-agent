/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 */

export { PageToolCallAggregator, opaqueRunId } from './aggregate';
export { createPageToolRegistry } from './registry';
export { createPageToolRuntime } from './runtime';
export type { PageToolRuntime } from './runtime';
export { boundJsonContent, parseToolArguments, redactDiffs, sameOriginContext, toWireDeclarations } from './wire';
export type {
  AggregatedPageToolCall,
  FieldDiff,
  PageContext,
  PageTool,
  PageToolConfirmState,
  PageToolDeclaration,
  PageToolEffect,
  PageToolWireResult,
  SafeResult,
} from './types';
