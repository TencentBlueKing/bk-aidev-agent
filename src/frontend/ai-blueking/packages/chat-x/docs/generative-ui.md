# 在 chat-x 中接入 Generative UI

Agent 在 Assistant 的 Markdown 正文中写出结论，在顶层 `generative_ui` 围栏中提供 Vue spec。ChatContainer 默认校验并渲染 chat-x 自带的基础组件，根节点由 Agent 选择。下面这段 Assistant 消息可以直接展示一个进度条。

这沿用 json-render 的分工。Catalog 声明可用组件和动作，Agent 决定 spec 的布局和数据绑定，Vue registry 将节点映射为真实组件。Markdown 围栏是 chat-x 在消息正文中传输这份 spec 的约定。[json-render 官方说明](https://json-render.dev/docs)

````markdown
发布进度为 72%，第二批实例正在部署。

```generative_ui
{
  "root": "progress",
  "elements": {
    "progress": { "type": "bk.Progress", "props": { "percent": 72 }, "children": [] }
  }
}
```
````

## 从 chat-x 读取基础组件契约

Vue 应用在入口导入 `@blueking/chat-x/dist/index.css`。如果宿主已经加载同版本的 BKUI 样式，可直接复用。尚未加载时，再导入 `@blueking/chat-x/dist/bkui.css`，其中包含 BKUI 的全局样式。

执行 `pnpm add @blueking/chat-x` 后，Node 可以直接读取包内 JSON。下面的 CommonJS 示例先在目录中找到 `bk.Input`，再取出它的 `modelValue` 属性定义。[组件目录](../generative-ui/catalog.json) · [全量组件 Schema](../generative-ui/components.schema.json)

```js
const catalog = require('@blueking/chat-x/generative-ui/catalog.json');
const schema = require('@blueking/chat-x/generative-ui/components.schema.json');
const input = catalog.components['bk.Input'];
const props = schema.$defs[input.props.slice('#/$defs/'.length)];
console.log(input.slots, input.events, props.properties.modelValue);
```

部署 Python Agent 时，在安装了 chat-x 的项目中复制这两份文件，随 Agent 代码一同发布。

```sh
mkdir -p agent/contracts
cp node_modules/@blueking/chat-x/generative-ui/*.json agent/contracts/
```

放在 `agent/` 下的 Python 程序可以用标准库离线读取它们。

```py
import json
from pathlib import Path

contracts = Path(__file__).resolve().parent / "contracts"
catalog = json.loads((contracts / "catalog.json").read_text(encoding="utf-8"))
schema = json.loads((contracts / "components.schema.json").read_text(encoding="utf-8"))
entry = catalog["components"]["bk.Input"]
props = schema["$defs"][entry["props"].split("/")[-1]]
print(props["properties"]["modelValue"])
```

`components.schema.json` 可校验单个 `{ type, props }` 的原生属性字面值。Agent 要输出包含子组件、状态绑定和宿主动作的完整界面时，使用当前助手导出的 `spec.schema.json`。[导出助手契约](#将契约交给-agent)

## 添加业务动作

展示基础组件或绑定界面内的状态时，直接使用 ChatContainer 即可。按钮需要打开业务详情页时，由宿主声明动作名、参数和处理函数。前端与 Agent 构建脚本共享这份扩展目录。下面用 Zod 4 描述查询参数。

```ts
import { z } from 'zod';
import { baseCatalog, defineUICatalog } from '@blueking/chat-x/generative-ui/catalog';

export const catalog = defineUICatalog({
  id: 'deploy',
  version: '1',
  extends: [baseCatalog],
  actions: {
    'deploy.lookup': {
      description: '查看用户输入的发布单',
      params: z.strictObject({ id: z.string().min(1) }),
    },
  },
});
```

如果某个助手只需要部分组件，可以在 `components` 中按名称选取 `baseCatalog.components` 的条目。Agent 和前端均使用这个助手的目录。

## 在 Vue 中绑定业务动作

在承载 ChatContainer 的父组件 `setup` 中注册业务处理函数，或直接传入 `<ChatContainer :generative-ui="runtime" />`。chat-x 会为目录中的基础组件提供渲染实现，分享视图保持只读。

```ts
import { createGenerativeUI, provideGenerativeUI } from '@blueking/chat-x/generative-ui/vue';
import { catalog } from './catalog';

const runtime = createGenerativeUI({
  catalog,
  actions: {
    'deploy.lookup': ({ id }) => openDeployment(id),
  },
});
provideGenerativeUI(() => runtime);
```

`openDeployment` 对应应用自己的详情入口。上传服务等宿主能力可通过 `createGenerativeUI({ catalog, hostProps, actions })` 提供。例如，`hostProps["bk.Upload"].customRequest` 接收用户选择的文件并调用应用的上传服务。

## 将契约交给 Agent

在 Node 端调用 `exportAgentContract(catalog, { exampleSpec })`，取得当前助手的 `catalog`、`schema` 和 `prompt`。提示词供模型生成正文与完整围栏，Schema 用于结构校验；执行 `validateUISpec(catalog, output)` 还会检查树引用和状态值。把校验通过的 `result.data` 序列化为围栏 JSON。宿主也会在每次渲染、执行动作前检查实际属性与参数。[后端输出协议与 SSE 示例](./generative-ui/spec.md)

随 chat-x 发布的 `catalog.json` 描述基础组件。业务助手导出的 `catalog.json` 内嵌本助手开放的组件属性，并列出已绑定的业务动作；`spec.schema.json` 校验该助手的完整 spec。它们可以和 `prompt.md` 一起随 Agent 部署。[可运行的导出脚本](../playground/generative-ui/export-contract.mjs)

## 运行和验证示例

在 chat-x 包目录运行 `pnpm dev`，选择 **Generative UI**。等待界面出现，编辑告警 ID 后点击 **查看详情**，确认宿主收到当前输入值。**回放历史** 可重新解析保存的消息正文，**分享预览** 展示只读模式。[示例 spec](../playground/generative-ui/alarm-spec.json)

导出相同业务目录并验证 Python Agent 的 Markdown 输出，可执行以下命令（Node 22.18+）。

```sh
pnpm exec vite build
node playground/generative-ui/export-contract.mjs ./dist/monitor-agent
uv run playground/generative-ui/agent.py markdown --text '支付网关延迟超过阈值。'
```

## chat-x 维护者更新内置契约

生成器、基础组件目录、属性 Schema 和 Vue 适配器都由 chat-x 维护。调整组件支持范围时，从 chat-x 仓库运行以下命令。参数是与 chat-x 固定依赖版本一致的组件库源码根目录。当前契约使用 [bkui-vue 2.0.2-beta.81 的版本提交](https://github.com/TencentBlueKing/bkui-vue3/commit/515f052e6fee22968bd8e76dceca16fac0a4537c)，生成的基础目录通过 `bkuiVersion` 记录版本。

```sh
pnpm generative-ui:generate /path/to/bkui-vue3
pnpm generative-ui:generate /path/to/bkui-vue3 --check
```

将生成的 `generative-ui/catalog.json` 和 `generative-ui/components.schema.json` 与 chat-x 代码一同提交。日常构建和发布使用仓内文件，发布前会校验目录引用及属性定义。
