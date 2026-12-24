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

import type { IResume } from '../event/type';
import type { IRequestConfig } from '../http/fetch';
import type { IMessage, IMessageProperty, IUserMessage } from '../message/type';

export interface ISupportUpload {
  vision: boolean;
}

export interface IAgentCommand {
  agentId: number;
  alias?: string;
  components: IAgentCommandComponent[];
  content: null | string;
  icon?: string;
  id: string;
  name: string;
  status: string;
  supportUpload?: ISupportUpload;
}

export interface IAgentCommandApi {
  agent_id: number;
  alias?: string;
  components: IAgentCommandComponentApi[];
  content: null | string;
  icon: string;
  id: string;
  name: string;
  selectedText?: null | string;
  status: string;
  support_upload?: ISupportUpload;
}

export interface IAgentCommandComponent {
  default?: null | string;
  fillBack?: boolean;
  fillRegx?: null | string;
  hide?: boolean;
  key: string;
  max?: null | number;
  min?: null | number;
  name: string;
  options?: unknown;
  placeholder?: null | string;
  required?: boolean;
  rows?: null | number;
  selectedText?: null | string;
  showSendButton?: boolean;
  type: string;
}

export interface IAgentCommandComponentApi {
  default: null | string;
  fill_back: boolean;
  fill_regx: null | string;
  key: string;
  max: null | number;
  min: null | number;
  name: string;
  options: unknown;
  placeholder: null | string;
  required: boolean;
  rows: null | number;
  type: string;
}

export interface IAgentCapabilitiesApi {
  msg_delete?: boolean;
  msg_edit?: boolean;
  msg_observability?: boolean;
  msg_rebuild?: boolean;
  session_fork?: boolean;
  session_steer?: boolean;
  [key: string]: unknown;
}

export interface IAgentCapabilities {
  messageDelete?: boolean;
  messageEdit?: boolean;
  messageRebuild?: boolean;
  msgObservability?: boolean;
  sessionFork?: boolean;
  sessionSteer?: boolean;
  [key: string]: unknown;
}

/** GET agent/observability/ 原始响应 */
export interface IAgentObservabilityApi {
  app_name?: string;
  bkmonitor_url?: string;
  enabled?: boolean;
  space_uid?: string;
  trace_url_template?: string;
}

/** GET agent/observability/ 归一化结果；关闭时四键为空串 */
export interface IAgentObservability {
  appName: string;
  bkmonitorUrl: string;
  enabled: boolean;
  spaceUid: string;
  traceUrlTemplate: string;
}

export interface IAgentInfo {
  agentName?: string;
  /** Agent 类型：single 为普通智能体，claw 为 Claw 智能体，flow 为流程智能体 */
  agentType?: 'claw' | 'flow' | 'single' | string;
  /** 后端 agent_sdk_version，如 2.2.2rc17；用于上传等接口兼容分流 */
  agentSdkVersion?: string;
  /** agent/info 的 capabilities，已映射本次消费的键，其余字段原样保留 */
  capabilities?: IAgentCapabilities;
  relatedSkills?: IRelatedSkill[];
  resources?: IAgentResourceItem[];
  saasUrl?: string;
  chatGroup?: {
    enabled: boolean;
    staff: string[];
    username: string;
  };
  conversationSettings?: {
    commands?: IAgentCommand[];
    enableChatSession?: boolean;
    enableWordSelectionPopup?: boolean;
    openingRemark?: string;
    predefinedQuestions?: string[];
  };
  promptSetting?: {
    content?: IMessage[];
    supportUpload?: ISupportUpload;
  };
}

export interface IAgentInfoApi {
  agent_name: string;
  /** Agent 类型：single 为普通智能体，claw 为 Claw 智能体，flow 为流程智能体 */
  agent_type?: 'claw' | 'flow' | 'single' | string;
  agent_sdk_version?: string;
  capabilities?: IAgentCapabilitiesApi;
  related_skills?: IRelatedSkillApi[];
  resources?: IAgentResourceItem[];
  saas_url?: string;
  chat_group?: {
    enabled: boolean;
    staff: string[];
    username: string;
  };
  conversation_settings?: {
    commands?: IAgentCommandApi[];
    enable_chat_session?: boolean;
    enable_word_selection_popup?: boolean;
    opening_remark?: string;
    predefined_questions?: string[];
  };
  prompt_setting?: {
    content?: IMessage[];
    support_upload?: ISupportUpload;
  };
}

export interface IAgentResourceItem {
  code: string;
  icon: null | string;
  id: null | number;
  name: string;
  type: string;
}

export interface IRelatedSkill {
  description: string;
  icon: string;
  id: number;
  skill_code: string;
  skill_name: string;
}

export interface IRelatedSkillApi {
  description: string;
  icon: string;
  id: number;
  skill_code: string;
  skill_name: string;
}

/** @deprecated 后端已改为扁平列表 IAgentResourceItem[]，不再使用分组结构 */
export interface IAgentResources {
  command?: IAgentResourceItem[];
  knowledgebase?: IAgentResourceItem[];
  mcp?: IAgentResourceItem[];
  tool?: IAgentResourceItem[];
}

/** 思考深度档位（由浅到深）。对话请求只接受这些值或 null，不接受 "default" */
export type ReasoningEffort = 'high' | 'low' | 'max' | 'medium' | 'minimal' | 'none' | 'xhigh';

/** 单个思考深度档位，展示名与说明由接口下发 */
export interface IReasoningEffortOption {
  desc?: string;
  key: ReasoningEffort;
  value: string;
}

/** 模型的思考深度能力（后端 property.reasoning）；null 表示不支持 */
export interface ILlmReasoning {
  default_effort?: ReasoningEffort;
  mandatory?: boolean;
  supported_efforts: IReasoningEffortOption[];
}

/** 模型能力属性（后端 property 字段） */
export interface ILlmProperty {
  agent_type?: string;
  default?: boolean;
  is_self_host?: boolean;
  max_model_len?: number;
  /** 思考深度；null 或缺省表示该模型不支持 */
  reasoning?: ILlmReasoning | null;
  support_summary?: boolean;
  support_thinking?: boolean;
  support_thinking_quick?: boolean;
  support_tools?: boolean;
  support_vision?: boolean;
  support_window?: boolean;
}

/** 可用模型列表查询参数 */
export interface ILlmListQuery {
  /** 模糊搜索关键词，按 llm_name / description / base_model 匹配 */
  fuzzy?: string;
  /** 模型类型，不传时默认 chat.completion */
  llm_type?: string;
  /** 按模型支持的功能过滤，逗号分隔，如 tool_call,vision */
  supports?: string;
}

/**
 * 可用模型项（对齐 plugin_api/llms/ 与 chat-x IModelOption）
 * 字段以 snake_case 与后端保持一致，便于直接透传给 ModelSelector
 */
export interface ILlmItem {
  /** 基础模型标识，如 hunyuan */
  base_model?: string;
  /** 模型描述 */
  description?: string;
  /** 是否禁用（前端扩展字段） */
  disabled?: boolean;
  /** 模型图标地址 */
  icon?: string;
  /** 模型主键 id */
  id: number;
  /** 模型编码（chat_completion 热切换传此值） */
  llm_code: string;
  /** 模型展示名（ModelSelector v-model 选中值） */
  llm_name: string;
  /** 模型类型，如 chat.completion */
  llm_type: string;
  /** 最大 token 数 */
  max_token_size: number;
  /** 模型能力属性 */
  property: ILlmProperty;
  /** 空间维度鉴权模式 */
  space_auth_mode: string;
  /** 标签名列表 */
  tag_names?: string[];
  /** 用户维度鉴权模式 */
  user_auth_mode: string;
}

/** 后端 llms/ 原始响应项（字段可能缺省） */
export interface ILlmItemApi {
  base_model?: string;
  description?: string;
  icon?: string;
  id?: number;
  llm_code: string;
  llm_name: string;
  llm_type?: string;
  max_token_size?: number;
  property?: ILlmProperty | null;
  space_auth_mode?: string;
  tag_names?: string[];
  user_auth_mode?: string;
}

/**
 * chat_completion execute_kwargs.stream_mode
 * - start: 可创建生产者，开新一轮执行（默认）
 * - attach: 仅接管/回放已有流，不允许新建生产者
 */
export type StreamMode = 'start' | 'attach';

/**
 * agent.steer 参数
 */
export interface ISteerParams {
  config?: IRequestConfig;
  content: IUserMessage['content'];
  model?: string;
  property?: IMessageProperty;
  reasoningEffort?: ReasoningEffort | null;
  sessionCode: string;
  url?: string;
}

/**
 * agent.streamRequest 公开参数
 */
export interface IStreamRequestOptions {
  config?: IRequestConfig;
  input?: string;
  /** 内部静默重连，不重置重连计数 */
  isReconnect?: boolean;
  lastMessageId?: string;
  model?: string;
  /**
   * 本轮思考深度。小鲸不读会话档位，start 时必须显式传入。
   * 未传时回落到当前会话的 effectiveReasoningEffort；null 表示模型不支持。
   */
  reasoningEffort?: ReasoningEffort | null;
  resume?: IResume;
  sessionCode: string;
  /** start 可启动新一轮执行；attach 仅接管/回放已有流 */
  streamMode?: StreamMode;
  url?: string;
}
