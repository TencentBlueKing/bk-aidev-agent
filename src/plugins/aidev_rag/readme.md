# aidev-rag 使用说明

`aidev_rag` 是知识库算法 SDK，包含 **autochunk 文档切块**、**图片入库描述**、**图片查询描述** 三个能力。

- 适用环境：Python 3.11，纯标准库，无第三方依赖。
- 运行特性：同步 API，不读环境变量与文件、不发网络请求、无全局可变状态，实例可跨线程复用。
- 职责分工：SDK 负责 Prompt、切分算法、输出解析与重试；调用方负责提供单次模型调用函数 `llm`、图片读取转码、缓存、并发池与业务落库/检索。

## 能力与入口总览

| 业务场景 | 入口类与方法 | 输入 | 输出 |
|---|---|---|---|
| 文档切块（autochunk） | `AutoChunker().chunk(doc, llm, hooks)` | `ChunkInput` | `ChunkResult`（含 `chunks` 与 `stats`） |
| 图片入库描述 | `ImageTextExtractor().describe(image, llm, hooks)` | `ImageInput(..., scene="ingest")` | `ImageDescription` |
| 图片查询描述 | `ImageTextExtractor().describe(image, llm, hooks)` | `ImageInput(..., scene="query")` | `ImageDescription` |

---

## 一、实现模型调用回调 `llm`（必读）

SDK 不内置模型客户端。调用任何入口时，都需要传入一个 `llm(request: LLMRequest) -> str` 回调函数，负责**发起一次模型调用并返回模型文本**。

### `LLMRequest` 字段（由 SDK 构造并传入 `llm`）

导入路径：`from aidev_rag.runtime import LLMRequest, LLMInvoker`

| 字段 | 类型 | 说明 |
|---|---|---|
| `prompt` | `str` | SDK 已拼好的完整 Prompt，作为 user 消息的文本部分原样发送 |
| `images` | `tuple[str, ...]` | 图片 data URI 列表（如 `data:image/png;base64,...`）；autochunk 为空，图生文按顺序放在文本后 |

> 模型选择及采样参数（如 `temperature`、`enable_thinking`、`max_tokens`、`top_p` 等）均由调用方自行控制；为兼容协议，`LLMRequest` 对象上仍保留 `temperature`、`enable_thinking`、`max_tokens` 三个默认属性，调用方可忽略或按需覆盖。

### 适配示例

```python
from aidev_rag.runtime import LLMRequest


def call_llm(request: LLMRequest) -> str:
    """以 OpenAI 兼容客户端为例，实际可替换为平台自有的模型网关或 ChatModel。"""
    if request.images:
        content = [{"type": "text", "text": request.prompt}]
        content.extend({"type": "image_url", "image_url": {"url": uri}} for uri in request.images)
    else:
        content = request.prompt

    resp = client.chat.completions.create(  # 客户端需设 max_retries=0
        model="<由调用方配置的模型名>",
        messages=[{"role": "user", "content": content}],
        # 采样参数由调用方自行配置
    )
    text = resp.choices[0].message.content
    return text if isinstance(text, str) else ""
```

### 接入注意

1. **关闭底层自动重试**（`max_retries=0`），重试由 SDK 统一控制。
2. **网络/网关异常直接抛出**，不要捕获后返回空字符串，否则 autochunk 会误判为“没有切分点”。
3. **不要再给 `request.prompt` 包装额外的系统或业务 Prompt**。

---

## 二、autochunk：Markdown 语义切块

导入路径：`from aidev_rag.autochunk import AutoChunker, AutoChunkOptions, ChunkInput, Chunk, ChunkStats, ChunkResult, AutoChunkError, InvalidOptionsError, LLMCallError`

### 调用示例

```python
from aidev_rag.autochunk import AutoChunker, AutoChunkOptions, ChunkInput
from aidev_rag.runtime import LLMRequest


def mock_llm(request: LLMRequest) -> str:
    # 实际接入时替换为第一节的 call_llm
    return "<split>p2</split>"


chunker = AutoChunker(AutoChunkOptions(max_concurrency=2, model_context_tokens=40960))

doc = ChunkInput(
    text="# 发布说明\n" + "准备工作。" * 300 + "\n" + "执行步骤。" * 300,
    doc_name="部署手册.md",
)
result = chunker.chunk(doc, llm=mock_llm)

for chunk in result.chunks:
    print(chunk.chunk_id, chunk.chunk_path, len(chunk.text))
print(result.stats)
```

示例输出：

```text
0 ['部署手册.md', '发布说明'] 1507
1 ['部署手册.md', '发布说明'] 1500
ChunkStats(llm_calls=1, refine_fallbacks=0, context_overflow_skips=0)
```

### 输入结构

**`ChunkInput`**

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `text` | `str` | 必填 | 单篇文档的 Markdown 全文（调用方需先清理内嵌 data URI 图片） |
| `doc_name` | `str` | `""` | 带后缀的文件名，作为 `chunk_path` 第一项；为空时默认 `"未知文档"` |

**`AutoChunkOptions`**（可选，全部有默认值）

| 字段 | 类型 | 默认值 | 是否影响切块产物 | 说明 |
|---|---|---|---|---|
| `max_chunk_length` | `int` | `2000` | 是 | 期望块长上限（字符数） |
| `min_chunk_length` | `int` | `500` | 是 | 短于此长度时尝试与同章节相邻块合并 |
| `overflow_ratio` | `float` | `1.1` | 是 | 超限容忍比例；硬上限 = `int(max_chunk_length * overflow_ratio)`，默认 `2200` |
| `structure_max_level` | `int` | `1` | 是 | 参与章节预切与 `chunk_path` 的最大标题级别（`0..6`，默认 H1） |
| `model_context_tokens` | `int` | `40960` | 是 | 模型上下文上限，与下项共同决定单批 Prompt 的 UTF-8 字节预算 |
| `context_safety_margin` | `int` | `8960` | 是 | 上下文安全余量；默认单批预算 `40960 - 8960 = 32000` 字节 |
| `max_chunk_path_entry_chars` | `int` | `512` | 是 | `chunk_path` 单级最大字符数，超出截断并拼 `...` |
| `max_retries` | `int` | `2` | 否 | 单次模型调用失败后的最大重试次数 |
| `retry_backoff_seconds` | `float` | `5` | 否 | 重试等待基数（秒），第 `n` 次重试前等待 `retry_backoff_seconds * n` |
| `max_concurrency` | `int` | `1` | 否 | 粗切多批次并发度，需配合 `RuntimeHooks.map_ordered` 生效 |

### 输出结构

**`ChunkResult`**

| 字段 | 类型 | 说明 |
|---|---|---|
| `chunks` | `list[Chunk]` | 分块列表；全文空白或无有效内容时返回 `[]` |
| `stats` | `ChunkStats` | 本篇文档的模型调用与降级统计 |

**`Chunk`**

| 字段 | 类型 | 说明 |
|---|---|---|
| `chunk_id` | `int` | 文档内从 `0` 起连续递增的编号 |
| `text` | `str` | 分块正文（与原文内容守恒，长度不超过 `int(max_chunk_length * overflow_ratio)`） |
| `chunk_path` | `list[str]` | 所属标题路径，如 `["部署手册.md", "发布说明"]` |

**`ChunkStats`**

| 字段 | 类型 | 说明 |
|---|---|---|
| `llm_calls` | `int` | 实际发起的模型调用次数（含重试）；章节 ≤ 2200 字符直接落块，此时为 `0` |
| `refine_fallbacks` | `int` | 超长块细切阶段重试耗尽并降级为机械切分的批次数 |
| `context_overflow_skips` | `int` | 单行超出上下文预算、跳过模型直接机械切分的批次数 |

### 策略声明与异常处理

- **`chunker.strategy() -> dict`**：返回链路版本指纹快照。全默认配置时返回：
  ```python
  {"method": "autochunk", "prompt_language": "zh", "output": {"fields": ["chunk_id", "text", "chunk_path"]}}
  ```
  仅当影响产物的配置偏离默认值时，才附加 `"params": {...}`（如 `{"model_context_tokens": 32768}`）。
- **异常**：
  - `InvalidOptionsError`：`AutoChunkOptions` 参数非法（如 `min > max`、负数）。
  - `LLMCallError`：粗切阶段重试耗尽后抛出（`__cause__` 为最后一次原始异常），调用方应终止本篇导入。细切阶段重试耗尽不抛错，由 SDK 自动降级为机械切分。
  - 模型输出无法解析切分点时，按“无切分点”处理，不报错、不额外重试。

---

## 三、image_text：图片入库描述与图片查询描述

导入路径：`from aidev_rag.image_text import ImageTextExtractor, ImageTextOptions, ImageInput, ImageDescription, BLANK_IMAGE_TEXT, ImageTextError, InvalidOptionsError, LLMCallError`

图片入库与图片查询共用 `ImageTextExtractor.describe()`，通过 `ImageInput.scene` 区分场景：
- `scene="ingest"`：使用入库模板，结合图片所在分块的 `context` 生成结构化摘要与描述。
- `scene="query"`：使用独立的查询双行模板，不附带文档上下文。

### 调用示例 1：图片入库（`scene="ingest"`）

```python
from aidev_rag.image_text import ImageInput, ImageTextExtractor
from aidev_rag.runtime import LLMRequest


def mock_vision_llm(request: LLMRequest) -> str:
    return "摘要：发布任务状态页面\n描述：任务名称：发布；状态：成功；耗时：12秒"


extractor = ImageTextExtractor()
data_uri = "data:image/png;base64,AA=="  # 实际接入时由调用方读取图片并转成合法 data URI

image = ImageInput(image=data_uri, context="## 发布流程\n点击发布后查看状态页。", scene="ingest")
desc = extractor.describe(image, llm=mock_vision_llm)

if desc.usable:
    # 生成供索引副本插入的片段，不修改原 chunk 文本
    fragment = extractor.inline_evidence(desc)
    print(fragment)
```

示例输出：

```text

<图片信息>摘要：发布任务状态页面
描述：任务名称：发布；状态：成功；耗时：12秒</图片信息>

```

### 调用示例 2：带图查询（`scene="query"`）

SDK 只负责把单张图片转成文字，用户文本与图片信息的最终拼接由调用方完成。

```python
from aidev_rag.image_text import ImageInput, ImageTextExtractor, LLMCallError


def build_search_query(query_text: str, image_data_uris: list[str], llm) -> str:
    extractor = ImageTextExtractor()
    image_parts = []
    for uri in image_data_uris:
        try:
            desc = extractor.describe(ImageInput(image=uri, scene="query"), llm=llm)
        except LLMCallError:
            continue  # 单图失败可按业务策略降级或上抛
        if desc.usable:
            image_parts.append(desc.as_text())

    image_text = "\n".join(image_parts)
    if not query_text.strip() and not image_text:
        raise ValueError("未能提取有效图片信息")
    if not query_text.strip():
        return image_text  # 纯图片查询
    return f"{query_text}\n图片信息：{image_text}" if image_text else query_text
```

图文混合时（如用户提问「发布成功了吗？」），拼出的检索词为：

```text
发布成功了吗？
图片信息：摘要：发布任务状态页面
描述：任务名称：发布；状态：成功；耗时：12秒
```

### 输入结构

**`ImageInput`**

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `image` | `str` | 必填 | 单张图片的 data URI（仅限 PNG/JPEG/GIF/WEBP/BMP，≤10 MiB，由调用方读取、鉴权和转码） |
| `context` | `str` | `""` | 图片所在分块的 Markdown 原文，用于消除歧义；`scene="query"` 时留空 |
| `scene` | `Literal["ingest", "query"]` | `"ingest"` | 场景标识：`ingest` 为入库，`query` 为用户提问 |

**`ImageTextOptions`**（可选，全部有默认值）

| 字段 | 类型 | 默认值 | 是否影响产物 | 说明 |
|---|---|---|---|---|
| `max_context_chars` | `int` | `4000` | 是 | `context` 最大截断字符数，超出部分丢弃 |
| `max_tokens` | `int` | `2048` | 是 | 写入 `LLMRequest.max_tokens` |
| `max_retries` | `int` | `1` | 否 | 模型调用失败或输出格式不符时的重试次数（默认共尝试 2 次） |
| `retry_backoff_seconds` | `float` | `0` | 否 | 重试退避基数（秒），默认不等待 |

### 输出结构与格式化方法

**`ImageDescription`**

| 成员 | 类型 / 签名 | 说明 |
|---|---|---|
| `summary` | `str` | 整体摘要，单行，已去首尾空白 |
| `description` | `str` | 结构化关键信息，单行，已去首尾空白 |
| `usable` | `bool`（属性） | `summary` 与 `description` 均非空，且 `description != BLANK_IMAGE_TEXT`（`"无可提取的有效信息。"`） |
| `as_text()` | `-> str` | 返回 `"摘要：{summary}\n描述：{description}"` |

**`ImageTextExtractor` 其余方法**

| 方法 | 说明与返回值 |
|---|---|
| `inline_evidence(desc)` | 返回 `"\n<图片信息>" + desc.as_text() + "</图片信息>\n"`，供调用方插在索引副本的图片节点后 |
| `append_evidence(text, descs)` | `descs` 为空原样返回 `text`；否则返回 `text + "\n图片信息：\n" + "\n".join(d.as_text() for d in descs)`（不自动按 `usable` 过滤） |
| `cache_identity(image)` | 返回未哈希的明文输入标识，格式为 `"{revision}:{image.image}:{context[:max_context_chars]}"`（有非默认产物参数时 `revision` 附带参数 JSON） |
| `strategy()` | 返回入库策略快照，默认 `{"prompt_revision": "image-semantics-20260813-v1"}`；有非默认产物参数时附带 `"params"` |

### 缓存接入方式

缓存由调用方读写，建议如下生成缓存键并存取：

```python
from hashlib import sha256
from aidev_rag.image_text import ImageDescription, ImageInput, ImageTextExtractor

extractor = ImageTextExtractor()
image = ImageInput(image=data_uri, context=chunk_text, scene="ingest")

# namespace 必须区分租户、scene（ingest / query）及知识库或用户
identity = extractor.cache_identity(image)
cache_key = "knowledge-image:" + sha256(f"{namespace}:{model_name}:{identity}".encode("utf-8")).hexdigest()

# 命中缓存时只需 summary / description 两字段即可还原
cached = cache.get(cache_key)
if cached:
    desc = ImageDescription(**cached)
else:
    desc = extractor.describe(image, llm=call_llm)
    if desc.usable:
        cache.set(cache_key, {"summary": desc.summary, "description": desc.description})
```

### 异常与失败语义

- `InvalidOptionsError`：`ImageTextOptions` 非法，或 `image.scene` 不是 `"ingest"` / `"query"`。
- `LLMCallError`：模型调用失败或输出未严格匹配 `摘要：…\n描述：…` 两行，重试耗尽后抛出（`__cause__` 为最后一次异常）。
- 模型按格式返回「无可提取的有效信息。」属于合法输出，正常返回且 `usable=False`，**不重试、不报错**。

---

## 四、运行挂钩、并发与埋点（`RuntimeHooks`，可选）

不传 `hooks` 时，SDK 串行运行，不做取消检查和指标回调。生产接入时可按需注入 `RuntimeHooks`。

导入路径：`from aidev_rag.runtime import RuntimeHooks, LLMAttempt`

### `RuntimeHooks` 字段

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `check_cancelled` | `Callable[[], None] \| None` | `None` | 每次模型调用前后检查任务是否取消或超时；超限/过期时抛出调用方自定义异常 |
| `fatal_exceptions` | `tuple[type[BaseException], ...]` | `()` | 致命异常类型（如超时、任务过期）；命中后立即原样上抛，不重试、不降级 |
| `map_ordered` | `Callable[[Callable[[T], R], list[T], int], list[R]] \| None` | `None` | 有序并发执行器 `(func, items, max_concurrency) -> results`，仅 autochunk 粗切多批次且 `max_concurrency > 1` 时使用 |
| `on_llm_attempt` | `Callable[[LLMAttempt], None] \| None` | `None` | 每次模型调用尝试结束后触发，用于上报埋点指标 |

### `LLMAttempt` 字段（指标事件）

| 字段 | 类型 | 说明 |
|---|---|---|
| `stage` | `Literal["coarse", "refine", "describe"]` | 调用阶段：粗切 / 细切 / 图生文 |
| `attempt` | `int` | 当前请求的第几次尝试，从 `1` 开始 |
| `status` | `Literal["succeeded", "failed"]` | 本次尝试结果；图生文输出格式不符也记为 `"failed"` |
| `duration_seconds` | `float` | 单次尝试耗时（秒），不含重试退避等待时间 |
| `prompt_bytes` | `int` | `request.prompt` 的 UTF-8 字节数，不含图片数据 |

### 埋点与取消接入示例

```python
from aidev_rag.autochunk import AutoChunker, AutoChunkOptions, ChunkInput
from aidev_rag.image_text import ImageInput, ImageTextExtractor
from aidev_rag.runtime import LLMAttempt, RuntimeHooks


class TaskCancelledError(Exception):
    pass


def report_metric(scene: str, model: str, event: LLMAttempt) -> None:
    # 替换为平台自身的指标上报逻辑（如 Counter / Histogram）
    print(scene, model, event.stage, event.attempt, event.status, event.duration_seconds, event.prompt_bytes)


# 1) autochunk 挂钩：支持有序并发、任务取消与尝试指标
chunk_hooks = RuntimeHooks(
    check_cancelled=check_task_alive,           # 任务过期时抛出 TaskCancelledError
    fatal_exceptions=(TaskCancelledError,),
    map_ordered=bounded_map_in_order,           # 需保证返回结果与输入同序
    on_llm_attempt=lambda e: report_metric("autochunk", text_model, e),
)
chunk_result = AutoChunker(AutoChunkOptions(max_concurrency=2)).chunk(doc, llm=call_text_llm, hooks=chunk_hooks)
# 文档级汇总统计可从 chunk_result.stats 读取：llm_calls / refine_fallbacks / context_overflow_skips

# 2) 图生文挂钩：通过外层闭包区分 ingest 与 query 场景
ingest_hooks = RuntimeHooks(
    check_cancelled=check_image_budget,         # 超限时抛出 TimeoutError
    fatal_exceptions=(TimeoutError, TaskCancelledError),
    on_llm_attempt=lambda e: report_metric("ingest", vision_model, e),
)
desc = ImageTextExtractor().describe(ImageInput(data_uri, chunk_text, scene="ingest"), llm=call_vision_llm, hooks=ingest_hooks)
```

### 埋点与安全注意事项

1. **避免重复计数**：`on_llm_attempt` 每次模型尝试（含重试）都会触发；不要再把 `ChunkStats.llm_calls` 累加到尝试次数指标中。
2. **区分“调用成功”与“图片可用”**：图生文返回“无可提取的有效信息。”时，`LLMAttempt.status == "succeeded"`，但 `desc.usable == False`。命中缓存未调用 `describe()` 时不触发 `on_llm_attempt`。
3. **致命异常不上报普通失败**：命中 `fatal_exceptions` 时原样上抛，不触发该次 `on_llm_attempt`，取消与超时由调用方单独统计。
4. **日志脱敏**：不要在日志中打印文档原文、图片 data URI、完整 Prompt、模型原始响应或未哈希的 `cache_identity()`。
