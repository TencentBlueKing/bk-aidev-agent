# 类型定义 (ai-blueking)

本文档列出 `@blueking/ai-blueking` 包中的核心类型定义。

## IHostResourceItem / IHostSkillItem

宿主传入的资源 / 技能项，保持旧字段形状。内部由 `buildMenuSources` 映射为 chat-x `IInputMenuItem`。

```typescript
interface IHostResourceItem {
  [key: string]: unknown;
  code?: string;
  icon?: null | string;
  id?: null | number | string;
  name: string;
  type: string;
}

interface IHostSkillItem {
  description?: string;
  icon?: string;
  skill_code: string;
  skill_name: string;
}
```

`AIBlueking` 只有 `resources`，没有 `skills`。

## NimbusSize / NimbusPosition

悬浮球尺寸与相对视口边缘的定位。

```typescript
type NimbusSizePreset = 'large' | 'normal' | 'small';
type NimbusSize = NimbusSizePreset | number;
type NimbusOffset = number | string;

interface NimbusPosition {
  bottom?: NimbusOffset;
  left?: NimbusOffset;
  right?: NimbusOffset;
  top?: NimbusOffset;
}
```

- `nimbusSize` 预设对应 40 / 48 / 56px；传入数字时按像素直径（钳制 28–120，非法值回退 `normal`）
- `nimbusPosition` 水平 `left` 优先于 `right`（缺省 `right: 16`），垂直 `top` 优先于 `bottom`（缺省 `bottom: 40`）
- 偏移支持数字 px、`'24px'`、视口百分比 `'20%'`

## AIBluekingProps

`AIBlueking` 组件的 Props 类型。

```typescript
interface AIBluekingProps {
  // 基础配置
  /** API 服务地址 */
  url?: string;
  /** 组件标题 */
  title?: string;
  /** 渲染模式：chat(默认)、share(分享)、test(测试) */
  renderMode?: RenderMode;
  /** 请求配置 */
  requestOptions?: MaybeRefOrGetter<IRequestOptions>;
  /** 自定义 CSS 类名 */
  extCls?: string;
  /** 输入框占位文本 */
  placeholder?: string;
  /** 欢迎语 */
  helloText?: string;
  /** 预设提示词列表（`\` 触发） */
  prompts?: string[];
  /** 资源列表（输入 @ 触发）；内部映射为 menuSources */
  resources?: IHostResourceItem[];
  /** 自定义 AI 消息主工具组（透传 ChatBot）。内置 fork（≥ v3.2.0）由 ChatBot 处理，不走 agent-action */
  messageTools?: IToolBtn[];
  /** 自定义 AI 消息反馈工具组（透传 ChatBot） */
  updateTools?: IToolBtn[];

  // 功能开关
  /** 是否启用选中文本弹窗（AiSelection）；与 info enableWordSelectionPopup 联动 */
  enablePopup?: boolean;
  /** 是否可拖拽 */
  draggable?: boolean;
  /** 是否展示历史/新建会话入口；与 info enableChatSession 联动。仅 UI，不阻断建会话和初始化 */
  enableChatSession?: boolean;
  /**
   * 是否启用模型选择（默认 true，≥ v2.2.2）
   * 为 true 时 bootstrap 拉取 GET llms/；列表非空才展示 ModelSelector
   */
  enableModelSelect?: boolean;
  /**
   * 外部传入的模型列表（≥ v2.2.2；有值时跳过内部拉取，优先使用）
   */
  models?: ILlmItem[] | IModelOption[];
  /** 是否隐藏头部 */
  hideHeader?: boolean;
  /** 是否隐藏悬浮球 */
  hideNimbus?: boolean;
  /** 是否隐藏默认触发器 */
  hideDefaultTrigger?: boolean;
  /** 是否禁用输入 */
  disabledInput?: boolean;
  /** 接口错误时是否自动弹出 Message 提示，默认 true（≥ v2.1.4-beta.25） */
  errorToast?: boolean;
  /** 忽略的接口错误 URL 模式（≥ v2.1.4-beta.25） */
  ignoreErrors?: Array<RegExp | string>;

  // 容器配置
  /** 渲染目标（CSS 选择器） */
  teleportTo?: string;
  /** 默认宽度 */
  defaultWidth?: number;
  /**
   * 主聊天区最小宽度，也是浮窗收起侧栏时的最小宽度，默认 400（≥ v3.1.1）。
   * 侧栏打开后浮窗下限 = minWidth + 当前侧栏宽度。
   * 同时传了 resizeProps.mainMin 时以 mainMin 为准。
   */
  minWidth?: number;
  /** 默认高度 */
  defaultHeight?: number;
  /** 默认左侧位置 */
  defaultLeft?: number;
  /** 默认顶部位置 */
  defaultTop?: number;
  /** 最大宽度 */
  maxWidth?: number | string;
  /** 最小化时的内边距 */
  miniPadding?: number;
  /** 默认聊天输入框位置 */
  defaultChatInputPosition?: 'bottom' | undefined;

  // Nimbus 配置
  /** 悬浮球大小：预设档位或像素直径 */
  nimbusSize?: NimbusSize;
  /** 悬浮球相对视口边缘的定位 */
  nimbusPosition?: NimbusPosition;
  /** 是否默认最小化 */
  defaultMinimize?: boolean;

  // Popup 配置
  /** 快捷操作列表 */
  shortcuts?: IShortcut[];
  /** 快捷操作显示数量限制 */
  shortcutLimit?: number;
  /** 快捷操作过滤函数 */
  shortcutFilter?: (shortcut: IShortcut, selectedText: string) => boolean;

  // 会话配置
  /** 初始会话编码 */
  initialSessionCode?: string;
  /** 是否自动切换到初始会话 */
  autoSwitchToInitialSession?: boolean;
  /** 挂载时是否加载最近会话 */
  loadRecentSessionOnMount?: boolean;

  // Header 图标控制
  /** 是否显示历史记录图标 */
  showHistoryIcon?: boolean;
  /** 是否显示新建会话图标 */
  showNewChatIcon?: boolean;
  /** 是否显示压缩图标 */
  showCompressionIcon?: boolean;
  /** 是否显示更多图标 */
  showMoreIcon?: boolean;
  /** 是否展示侧栏展开/收起按钮，默认 true（仅 AIHeader；hideHeader 时一并消失） */
  showAsideToggle?: boolean;
  /** 下拉菜单配置 */
  dropdownMenuConfig?: DropdownMenuConfig;

  // 高级配置
  /** Nimbus 点击前钩子函数，返回 false 阻止默认 showPanel 行为 */
  beforeNimbusClick?: () => boolean | Promise<boolean | void> | void;
  /** ResizeLayout 配置（侧栏拖拽） */
  resizeProps?: {
    disabled?: boolean;
    initialDivide?: number | string;
    max?: number;
    /** 主聊天区最小宽度，默认 400（≥ v3.1.1） */
    mainMin?: number;
    min?: number;
  };
  /** 字号主题档位，透传至 ChatBot → ChatContainer（`small` 默认 12px / `normal` 14px） */
  size?: 'normal' | 'small';
  /** 消息时间展示所用的 IANA 时区名（≥ v2.2.3），透传至 ChatBot → ChatContainer；未配置时按浏览器时区展示 */
  timezone?: string;

  /** 保留字段。chat-x 3.0.0 起 ChatContainer 不读取，设置后没有「执行情况」Tab 可隐藏 */
  executionTabVisible?: boolean;
  /**
   * 是否启用所有轮次消息的顶层折叠及过程状态栏（默认 true，透传内层 ChatBot）
   * 为 false 时完整展示每组消息，并隐藏过程状态栏
   */
  enableMessageCollapse?: boolean;

  /** 自定义侧栏内容区渲染（≥ v2.1.4-beta.7，透传内层 ChatBot） */
  getSideRenderComponent?: GetSideRenderComponent;
  /** 自定义侧栏 Tab 标签渲染（≥ v2.1.4-beta.7） */
  getSideTabRenderComponent?: GetSideTabRenderComponent;
  /** 侧栏自定义 Tab 切换时拉取详情（≥ v2.1.4-beta.7） */
  onCustomTabChange?: OnCustomTabChange;
}
```

## AIBluekingExpose

`AIBlueking` 组件暴露的方法。

```typescript
interface AIBluekingExpose {
  // 面板控制（await 后在 sessionList 就绪后 resolve；loadRecentSessionOnMount 时含当前会话初始化）
  show: (sessionCode?: string, options?: { isTemporary?: boolean }) => Promise<void>;
  hide: () => void;
  handleShow: (sessionCode?: string) => Promise<void>;
  handleClose: () => void;

  // 消息操作
  sendMessage: (message: string) => Promise<void>;
  stopGeneration: () => void;
  setCiteText: (text: string) => void;
  focusInput: () => void;

  // 快捷方式操作
  /** 选择快捷指令并显示表单，不会自动提交 */
  selectShortcut: (shortcut: IShortcut, selectedText?: string) => void;
  /** 直接发送快捷指令（跳过表单） */
  sendShortcut: (shortcut: IShortcut, selectedText?: string) => Promise<void>;

  // 会话管理
  addNewSession: (options?: CreateSessionOptions) => Promise<void>;
  switchToSession: (sessionCode: string) => Promise<void>;
  updateSessionName: (sessionCode: string, newName: string) => Promise<void>;

  // 容器控制
  updatePosition: (x: number, y: number) => void;
  updateSize: (w: number, h: number) => void;
  updatePositionAndSize: (x: number, y: number, w: number, h: number) => void;

  /** 主动刷新 agentInfo 并更新内部状态（≥ v2.1.4-beta.14） */
  updateAgentInfo: () => Promise<IAgentInfo | null>;

  /** 统一 SDK 错误出口（≥ v2.1.4-beta.25） */
  reportSdkError: (options: ReportSdkErrorOptions) => void;

  // 其他
  /** 获取 chatHelper 实例，用于访问 agent/session/message 等底层模块 */
  getChatHelper: () => IChatHelper | null;
}
```

## AIBluekingEmits

`AIBlueking` 组件的事件类型。

```typescript
interface AIBluekingEmits {
  // 面板事件
  (e: 'show'): void;
  (e: 'close'): void;

  // 拖拽事件
  (e: 'dragging', position: PositionAndSize): void;
  (e: 'resizing', position: PositionAndSize): void;
  (e: 'drag-stop', position: PositionAndSize): void;
  (e: 'resize-stop', position: PositionAndSize): void;

  // 消息事件
  (e: 'send-message', message: string): void;
  (e: 'receive-start'): void;
  (e: 'receive-text'): void;
  (e: 'receive-end'): void;
  (e: 'stop'): void;

  // 快捷方式事件
  (e: 'shortcut-click', data: { shortcut: IShortcut; source: 'main' | 'popup' }): void;

  // 会话事件
  (e: 'session-initialized', data: { openingRemark: string; predefinedQuestions: string[] }): void;
  (e: 'new-chat'): void;
  (e: 'new-chat-created', session: { sessionCode: string; sessionName?: string; createdAt?: string }): void;
  (e: 'history-click', event: Event): void;
  (e: 'auto-generate-name'): void;
  (e: 'help-click'): void;
  (e: 'rename', newName: string, sessionCode: string): void;
  (e: 'share'): void;

  // 消息选择事件
  (e: 'transfer-messages', data: { messageIds: string[] }): void;
  (e: 'share-messages', data: { messageIds: string[] }): void;
  /** 确认分享/多选；自定义 source 不走内置分享 */
  (e: 'confirm-share', messages: Message[], source?: IToolBtn): void;
  /** 自定义消息工具点击（非内置 cite/rebuild/fork/delete/like/unlike） */
  (e: 'agent-action', tool: IToolBtn, messages: Message[]): void;

  // 错误事件（apiName 为业务语义，非 HTTP 层接口名）
  (e: 'sdk-error', data: SdkErrorPayload): void;
}

## SdkErrorApiName

sdk-error 业务语义 apiName（**≥ v2.1.4-beta.25**）。

```typescript
type SdkErrorApiName = 'chat' | 'getAgentInfo' | 'init' | 'session' | 'share';
```

## SdkErrorSource

sdk-error 错误来源（**≥ v2.1.4-beta.25**）。

```typescript
type SdkErrorSource = 'business' | 'http' | 'protocol';
```

## SdkErrorPayload

sdk-error 事件 payload（**≥ v2.1.4-beta.25**）。

```typescript
interface SdkErrorPayload {
  /** 业务动作标识（可选） */
  action?: string;
  /** 业务语义 apiName */
  apiName: SdkErrorApiName;
  /** 错误码 */
  code: number;
  /** 错误数据 */
  data: unknown;
  /** 错误消息 */
  message: string;
  /** 错误来源 */
  source?: SdkErrorSource;
}
```

## ReportSdkErrorOptions

`reportSdkError` 方法选项（**≥ v2.1.4-beta.25**）。

```typescript
interface ReportSdkErrorOptions {
  /** 业务动作标识（可选） */
  action?: string;
  /** 业务语义 apiName */
  apiName: SdkErrorApiName;
  /** 错误对象 */
  error: unknown;
  /** 是否弹出 toast，默认 true */
  shouldToast?: boolean;
  /** 错误来源 */
  source?: SdkErrorSource;
}
```

## ChatBotProps

`ChatBot` 组件的 Props 类型。

```typescript
interface ChatBotProps {
  // 基础配置
  /** API 服务地址（独立模式） */
  url?: string;
  /** ChatHelper 实例（集成模式，优先级高于 url） */
  chatHelper?: IChatHelper;
  /** 请求配置（仅独立模式有效） */
  requestOptions?: MaybeRefOrGetter<IRequestOptions>;

  // 会话配置
  /** 是否自动加载 */
  autoLoad?: boolean;
  /** 会话编码 */
  sessionCode?: string;

  // 快捷方式与资源
  /** 快捷方式列表 */
  shortcuts?: IShortcut[];
  /** 资源列表（输入 @ 触发）；内部映射为 menuSources */
  resources?: IHostResourceItem[];
  /** 技能列表（输入 / 触发）；仅 ChatBot */
  skills?: IHostSkillItem[];
  /** 预设提示词列表（`\` 触发） */
  prompts?: string[];

  // 界面配置
  /** 欢迎语 */
  helloText?: string;
  /** 输入框占位文本 */
  placeholder?: string;
  /** 渲染模式：chat(默认)、share(分享)、test(测试) */
  renderMode?: RenderMode;
  /** 高度 */
  height?: number | string;
  /** 最大宽度 */
  maxWidth?: number | string;
  /** 自定义 CSS 类名 */
  extCls?: string;
  /**
   * 侧栏折叠态。传入后严格受控；不传时由组件内部自持（默认折叠）。
   * 侧栏固定从右侧展开，已移除 placement。嵌入模式须业务 Header 提供开关。
   */
  asideCollapsed?: boolean;

  // 分享与选择
  /** 是否启用消息选择 */
  enableSelection?: boolean;
  /** 分享操作是否加载中 */
  shareLoading?: boolean;

  // 功能开关
  /**
   * 是否启用模型选择（默认 true，≥ v2.2.2）
   * 为 true 时拉取 GET llms/；列表非空才展示 ModelSelector
   */
  enableModelSelect?: boolean;
  /**
   * 外部传入的模型列表（≥ v2.2.2；有值时跳过内部拉取，优先使用）
   */
  models?: ILlmItem[] | IModelOption[];

  // 高级配置
  /** MessageTools 的 tippy 弹窗配置 */
  messageToolsTippyOptions?: MessageToolsTippyOptions;
  /** 自定义 AI 消息主工具组（与内置按 id 合并）。内置 fork（≥ v3.2.0）由 ChatBot 处理，不走 agent-action */
  messageTools?: IToolBtn[];
  /** 自定义 AI 消息反馈工具组（与内置按 id 合并） */
  updateTools?: IToolBtn[];
  /** ResizeLayout 配置（侧栏拖拽） */
  resizeProps?: {
    disabled?: boolean;
    initialDivide?: number | string;
    max?: number;
    /** 主聊天区最小宽度，默认 400（≥ v3.1.1） */
    mainMin?: number;
    min?: number;
  };
  /** 字号主题档位，透传至 ChatContainer（`small` 默认 12px / `normal` 14px） */
  size?: 'normal' | 'small';
  /** 消息时间展示所用的 IANA 时区名（≥ v2.2.3），透传至 ChatContainer；未配置时按浏览器时区展示 */
  timezone?: string;

  /** 保留字段。chat-x 3.0.0 起 ChatContainer 不读取，设置后没有「执行情况」Tab 可隐藏 */
  executionTabVisible?: boolean;
  /**
   * 是否启用所有轮次消息的顶层折叠及过程状态栏（默认 true，透传 ChatContainer）
   * 为 false 时完整展示每组消息，并隐藏过程状态栏
   */
  enableMessageCollapse?: boolean;

  /** 自定义侧栏内容区渲染（≥ v2.1.4-beta.7，透传 ChatContainer） */
  getSideRenderComponent?: GetSideRenderComponent;
  /** 自定义侧栏 Tab 标签渲染（≥ v2.1.4-beta.7） */
  getSideTabRenderComponent?: GetSideTabRenderComponent;
  /** 侧栏自定义 Tab 切换时拉取详情（≥ v2.1.4-beta.7） */
  onCustomTabChange?: OnCustomTabChange;
}
```

## GetSideRenderComponent

自定义侧栏**内容区**渲染函数（**≥ v2.1.4-beta.7**）。

```typescript
import type { h, VNode } from 'vue';

type GetSideRenderComponent = (
  createElement: typeof h,
  props?: Record<string, unknown>,
) => VNode | undefined;
```

- `props` 为当前选中 Tab 的 `data.props`（Flow 场景常为 snake_case）
- 返回 `VNode`：作为侧栏内容根组件
- 返回 `undefined`：使用 `addCustomTab` 注册的 `data.component`

## GetSideTabRenderComponent

自定义侧栏 **Tab 标签**渲染函数（**≥ v2.1.4-beta.7**）。

```typescript
import type { CustomTab } from '@blueking/chat-x';
import type { h, VNode } from 'vue';

type GetSideTabRenderComponent = (
  createElement: typeof h,
  tab: CustomTab<Record<string, unknown>>,
  events: { removeCustomTab: (tabName: string) => void },
) => VNode | undefined;
```

## OnCustomTabChange

侧栏自定义 Tab 切换时的数据拉取（**≥ v2.1.4-beta.7**）。

```typescript
import type { CustomBkFlowTab } from '@blueking/chat-x';

type OnCustomTabChange = (tab: CustomBkFlowTab) => Promise<unknown>;
```

`ChatBot` 未传入时，对 Flow 节点 Tab 默认调用 `chatHelper.message.getFlowAgentTaskNodeInfo(task_id, node_id)`。

## ChatBotExpose

`ChatBot` 组件暴露的方法和属性。

```typescript
interface ChatBotExpose {
  // 消息操作
  sendMessage: (message: string) => Promise<void>;
  stopGeneration: () => void;
  setCiteText: (text: string) => void;
  focusInput: () => void;

  // 快捷方式操作
  /** 选择快捷指令并显示表单 */
  selectShortcut: (shortcut: IShortcut, selectedText?: string) => void;
  /** 直接发送快捷指令（跳过表单） */
  sendShortcut: (shortcut: IShortcut, selectedText?: string) => Promise<void>;

  // 会话操作
  switchSession: (sessionCode: string) => Promise<void>;

  // 分享操作
  /** 进入分享选择模式 */
  enterShareMode: () => void;
  /** 退出分享选择模式 */
  exitShareMode: () => void;

  // 其他
  /** 获取 chatHelper 实例 */
  getChatHelper: () => IChatHelper | null;
  /** 当前消息列表（响应式） */
  messages: ComputedRef<Message[]>;
  /** 当前会话（响应式） */
  currentSession: Ref<ISession | null>;
  /** 是否正在生成（响应式） */
  isGenerating: Ref<boolean>;

  /** 是否已完成初始化（≥ v2.1.4-beta.13） */
  isReady: boolean;
  /** 等待初始化完成（≥ v2.1.4-beta.13） */
  whenReady: () => Promise<void>;

  /** 主动刷新 agentInfo 并更新内部状态（≥ v2.1.4-beta.14） */
  updateAgentInfo: () => Promise<IAgentInfo | null>;
}
```

## ChatMessageSlotProps

`ChatBot` / `AIBlueking` 的 `#message` 插槽作用域：chat-x `MessageSlotProps` 再加一份已绑定当前消息的默认渲染。

```typescript
type ChatMessageSlotProps = MessageSlotProps & {
  renderDefault: () => VNode;
};
```

`MessageSlotProps` 含 `message`、`messageTools`、`messageToolsStatus`、已绑定当前消息的 `onAction` / `onInputConfirm` / `onShortcutConfirm`、`onInterruptResume`、`onForkSourceClick`、`tippyOptions`。详见 [消息自定义渲染](/guide/core-features/custom-message-rendering)。

## ChatBotEmits

`ChatBot` 组件的事件类型。

```typescript
interface ChatBotEmits {
  'send-message': [message: string];
  'receive-start': [];
  'receive-text': [];
  'receive-end': [];
  'stop': [];
  'error': [error: Error];
  'session-switched': [session: ISession | null];
  'shortcut-click': [data: { shortcut: IShortcut; source: 'main' | 'popup' }];
  /** 独立模式初始化完成（与 whenReady 成功时机一致） */
  'agent-info-loaded': [chatHelper: IChatHelper];
  'feedback': [tool: IToolBtn, message: Message, reasonList: string[], otherReason: string];
  'confirm-share': [messages: Message[], source?: IToolBtn];
  /** 自定义消息工具点击（非内置 cite/rebuild/fork/delete/like/unlike） */
  'agent-action': [tool: IToolBtn, messages: Message[]];
  'cancel-share': [];
  'request-share': [];
  'execution-panel-change': [isCollapse: boolean, resizeAsideWidth?: number];
  'update:asideCollapsed': [collapsed: boolean];
}
```

## IShortcut

快捷指令类型，扩展自 `IAgentCommand`。

```typescript
interface IShortcut extends IAgentCommand {
  /** 用于强制重新渲染组件的唯一键值 */
  bindKey?: string;
  /** 是否启用自动回填（划词选择的内容会自动回填到 fill_back_component_key 指定的字段） */
  enable_fill_back?: boolean;
  /** 自动回填的目标字段 key */
  fill_back_component_key?: string;
  /** 是否隐藏底部按钮区域，默认为 false */
  hideFooter?: boolean;
  /** 指令模式：simple 简单模式（无 header/footer），advanced 高级模式（默认） */
  mode?: 'advanced' | 'simple';
  /** 自定义 icon 渲染函数 */
  iconRender?: (h: (type: any, props?: any, children?: any) => any) => VNode;
}
```

## IShortcutComponent

快捷指令组件类型，扩展自 `IAgentCommandComponent`。

```typescript
interface IShortcutComponent extends IAgentCommandComponent {
  /** 组件模式：simple 无 label，advanced 有 label */
  mode?: 'advanced' | 'simple';
  /** 选中的文本内容 */
  selectedText?: null | string;
  /** 当前输入模块是否显示发送按钮，默认为 false */
  showSendButton?: boolean;
}
```

## IRequestOptions

请求配置类型。`headers` / `data` 使用 `MaybeRequestValue`（来自 `@blueking/chat-helper`），支持普通对象、零参函数、`ref`、`computed`；组件 props 上整体可为 `MaybeRefOrGetter<IRequestOptions>`。

```typescript
import type { MaybeRequestValue, RequestData, RequestHeaders } from '@blueking/chat-helper';
import type { MaybeRefOrGetter } from 'vue';

interface IRequestOptions {
  headers?: MaybeRequestValue<RequestHeaders>;
  data?: MaybeRequestValue<RequestData>;
  /** 上下文信息，合并到消息的 property.extra.context（≥ v2.1.4-beta.15） */
  context?: MaybeRequestValue<RequestData | Array<Record<string, unknown>>>;
}

// AIBlueking / ChatBot / useChatBootstrap
type RequestOptionsProp = MaybeRefOrGetter<IRequestOptions>;
```

`data` 在 chat-helper 层按 HTTP 方法合并：**POST/PUT/PATCH/DELETE** → body；**GET/HEAD/OPTIONS** → query。

`context` 自动合并到消息的 `property.extra.context`，支持简单 KV（`Record`）和结构化数组两种格式；与快捷指令 context 合并时，key 冲突以 `requestOptions.context` 为准。详见 [自定义请求 — 上下文参数 context](/guide/advanced-usage/custom-requests#上下文参数-context)。

### 用法示例

```typescript
import { computed, ref } from 'vue';

// 静态配置
const requestOptions: IRequestOptions = {
  headers: { 'X-Custom-Token': 'abc123' },
  data: { appCode: 'my-app' },
};

// 函数：每次请求前求值
const requestOptionsFn: IRequestOptions = {
  headers: () => ({ Authorization: `Bearer ${getToken()}` }),
  data: () => ({ timestamp: Date.now() }),
};

// ref / computed（推荐用于登录态、租户切换）
const token = ref('a');
const requestOptionsReactive = computed<IRequestOptions>(() => ({
  headers: { Authorization: `Bearer ${token.value}` },
  data: { app_id: 'my-app' },
}));

// context：注入业务上下文（≥ v2.1.4-beta.15）
const requestOptionsWithContext: IRequestOptions = {
  headers: { Authorization: `Bearer ${getToken()}` },
  context: { page: 'dashboard', role: 'admin' },
};
```

详见 [自定义请求](/guide/advanced-usage/custom-requests#响应式示例-ref-computed)。

## DropdownMenuConfig

下拉菜单配置类型。

```typescript
interface DropdownMenuConfig {
  /** 是否显示自动生成名称选项 */
  showAutoGenerate?: boolean;
  /** 是否显示重命名选项 */
  showRename?: boolean;
  /** 是否显示分享选项 */
  showShare?: boolean;
}
```

## IAgentInfoData

Agent 信息数据类型。

```typescript
interface IAgentInfoData {
  /** Agent 名称 */
  agentName?: string;
  /** SaaS URL */
  saasUrl?: string;
  /** 聊天群组配置 */
  chatGroup?: {
    enabled: boolean;
    staff: string[];
    username: string;
  };
  /** 会话设置 */
  conversationSettings?: {
    /** 是否展示历史/新建会话入口。仅 UI，不阻断建会话 */
    enableChatSession?: boolean;
    enableWordSelectionPopup?: boolean;
    openingRemark?: string;
    predefinedQuestions?: string[];
  };
}
```

## IChatHelper

ChatHelper 实例类型，由 `useChatHelper` 返回。

```typescript
interface IChatHelper {
  /** Agent 模块 - 管理 agent 信息和聊天 */
  agent: IAgentModule;
  /** HTTP 模块 */
  http: unknown;
  /** Message 模块 - 管理消息 */
  message: IMessageModule;
  /** Session 模块 - 管理会话 */
  session: ISessionModule;
}
```

## PositionAndSize

位置和尺寸类型。

```typescript
interface PositionAndSize {
  x: number;
  y: number;
  width: number;
  height: number;
}
```

## CreateSessionOptions

创建会话选项类型。

```typescript
interface CreateSessionOptions {
  /** 是否为临时会话 */
  isTemporary?: boolean;
  /** 会话名称 */
  name?: string;
  /** 会话编码 */
  sessionCode?: string;
}
```

## BootstrapPhase

启动阶段枚举，表示 `useChatBootstrap` 的当前初始化阶段。

```typescript
enum BootstrapPhase {
  /** 空闲状态 */
  IDLE = 'idle',
  /** 正在加载 Agent 信息 */
  LOADING_AGENT = 'loading-agent',
  /** 正在加载会话 */
  LOADING_SESSION = 'loading-session',
  /** 就绪 */
  READY = 'ready',
  /** 出错 */
  ERROR = 'error',
}
```

## ChatBootstrapOptions

`useChatBootstrap` 的配置选项。

```typescript
interface ChatBootstrapOptions {
  /** chat-helper 实例或创建选项 */
  chatHelper?: IChatHelper | IUseChatHelperOptions;
  /** API 地址前缀 */
  url?: string;
  /** 请求配置 */
  requestOptions?: MaybeRefOrGetter<IRequestOptions>;
  /** 是否自动加载最近会话 */
  autoLoad?: boolean;
  /** 初始会话编码 */
  sessionCode?: string;
}
```

## ChatBootstrapReturn

`useChatBootstrap` 的返回类型。

```typescript
interface ChatBootstrapReturn {
  /** 当前启动阶段 */
  phase: Ref<BootstrapPhase>;
  /** chat-helper 实例 */
  chatHelper: IChatHelper;
  /** 组件管理器 */
  componentManager: ComponentManager;
  /** 聊天业务管理器 */
  chatBizManager: ChatBusinessManager;
  /** 会话业务管理器 */
  sessionBizManager: SessionBusinessManager;
  /** 快捷指令管理器 */
  shortcutManager: ShortcutManager;
  /** UI 状态管理器 */
  uiStateManager: UIStateManager;
  /** 启动函数 */
  bootstrap: () => Promise<void>;
}
```
