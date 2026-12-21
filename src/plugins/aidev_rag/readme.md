# aidev-rag API Reference

`aidev-rag` 是面向知识库场景的纯标准库 Python 算法 SDK（同步 API、无状态、零第三方依赖、不发网络请求、不读文件与环境变量），提供 **Markdown 文档语义切块（`aidev_rag.services.autochunk`）** 与 **图片信息提取（`aidev_rag.services.image_text`）** 两个核心服务，共用 **`aidev_rag.protocols`** 调用协议、**`aidev_rag.telemetry`** 指标事件、**`aidev_rag.enums`** 枚举与 **`aidev_rag.exceptions`** 异常体系。

- **Package**: `aidev-rag==0.0.1rc2`（import name: `aidev_rag`）
- **Requires**: Python `>=3.11,<3.12`
- **Dependencies**: None (Python Standard Library only)

## Installation

```bash
uv add "aidev-rag==0.0.1rc2"
```

## Modules & API Overview

本 SDK 遵循 `aidev_agent` 包组织与导出规范：包根 `aidev_rag/__init__.py` 与一级容器（`services/`、`packages/`）保持极简，对外统一按**分层子包门面**导入。

| Module | Exports | Tool / Entry | Input | Output |
|---|---|---|---|---|
| `aidev_rag.protocols` | `LLMInvoker`, `LLMRequest`, `RuntimeHooks`, `OrderedMap`, `ChunkInput`, `AutoChunkOptions`, `Chunk`, `ChunkStats`, `ChunkResult`, `ImageInput`, `ImageTextOptions`, `ImageDescription`, `BLANK_IMAGE_TEXT` | 调用协议与数据契约 | `LLMRequest` | `str` |
| `aidev_rag.telemetry` | `LLMAttempt` | 单次模型尝试指标事件 | - | `LLMAttempt` |
| `aidev_rag.enums` | `LLMStage`, `LLMAttemptStatus`, `ImageScene` | 领域枚举（`StrEnum`） | - | `str` 兼容枚举 |
| `aidev_rag.exceptions` | `AIDevRAGError`, `InvalidOptionsError`, `LLMCallError` | 单继承领域异常树 | - | - |
| `aidev_rag.services.autochunk` | `AutoChunker` | `AutoChunker.chunk()` | `ChunkInput` + `AutoChunkOptions` | `ChunkResult` |
| `aidev_rag.services.autochunk` | `AutoChunker` | `AutoChunker.strategy()` | - | `dict` |
| `aidev_rag.services.image_text` | `ImageTextExtractor` | `ImageTextExtractor.describe()` | `ImageInput` + `ImageTextOptions` | `ImageDescription` |
| `aidev_rag.services.image_text` | `ImageTextExtractor` | `ImageTextExtractor.strategy()` | - | `dict` |
| `aidev_rag.services.image_text` | `ImageTextExtractor` | `ImageTextExtractor.cache_identity()` | `ImageInput` | `str` |
| `aidev_rag.services.image_text` | `ImageTextExtractor` | `ImageTextExtractor.inline_evidence()` | `ImageDescription` | `str` |
| `aidev_rag.services.image_text` | `ImageTextExtractor` | `ImageTextExtractor.append_evidence()` | `str`, `list[ImageDescription]` | `str` |

---

## 1. `aidev_rag.protocols` & `aidev_rag.telemetry`

共用模型调用协议、运行挂钩与单次尝试指标定义。SDK 不内置模型客户端，所有服务均通过调用方传入的 `llm` 回调与可选 `hooks` 完成交互。

```python
from aidev_rag.protocols import (
    LLMInvoker,
    LLMRequest,
    OrderedMap,
    RuntimeHooks,
)
from aidev_rag.telemetry import LLMAttempt
```

### 1.1 `LLMInvoker`（调用方需实现的协议）

```python
LLMInvoker = Callable[[LLMRequest], str]
```

**Input**

| Parameter | Type | Description |
|---|---|---|
| `request` | `LLMRequest` | SDK 构造好的单次模型请求 |

**Returns**

| Type | Description |
|---|---|
| `str` | 模型返回的文本内容；底层响应非字符串或为 `None` 时返回 `""` |

**Contract**
- 底层客户端须关闭自动重试（如 `max_retries=0`），由 SDK 统一控制重试。
- 网络、超时、网关异常须直接抛出，不要捕获后返回 `""`。
- `request.prompt` 作为单条 `user` 消息的文本部分原样发送，不附加额外提示词；`request.images` 非空时按顺序附在文本之后。

**Example**

```python
from aidev_rag.protocols import LLMRequest


def call_llm(request: LLMRequest) -> str:
    content = (
        [{"type": "text", "text": request.prompt}]
        + [{"type": "image_url", "image_url": {"url": uri}} for uri in request.images]
        if request.images
        else request.prompt
    )
    resp = client.chat.completions.create(  # 客户端需设 max_retries=0
        model="<model_name>",
        messages=[{"role": "user", "content": content}],
        temperature=request.temperature,
        max_tokens=request.max_tokens,
        extra_body={"chat_template_kwargs": {"enable_thinking": request.enable_thinking}},
    )
    text = resp.choices[0].message.content
    return text if isinstance(text, str) else ""
```

### 1.2 `LLMRequest`

```python
@dataclass(frozen=True)
class LLMRequest:
    prompt: str
    images: tuple[str, ...] = ()
    temperature: float = 0
    enable_thinking: bool = False
    max_tokens: int | None = None
```

| Field | Type | Default | Description |
|---|---|---|---|
| `prompt` | `str` | *required* | 完整 user 文本提示词 |
| `images` | `tuple[str, ...]` | `()` | 有序图片 data URI 元组；`autochunk` 为空，`image_text` 为单图元组 |
| `temperature` | `float` | `0` | 建议采样温度，调用方可透传或覆盖 |
| `enable_thinking` | `bool` | `False` | 建议是否开启 thinking，调用方可透传或覆盖 |
| `max_tokens` | `int \| None` | `None` | 最大输出 token 数；`autochunk` 为 `None`，`image_text` 取自 `ImageTextOptions.max_tokens` |

### 1.3 `RuntimeHooks`

```python
@dataclass(frozen=True)
class RuntimeHooks:
    check_cancelled: Callable[[], None] | None = None
    fatal_exceptions: tuple[type[BaseException], ...] = ()
    map_ordered: OrderedMap | None = None
    on_llm_attempt: Callable[[LLMAttempt], None] | None = None
```

| Field | Type | Default | Description |
|---|---|---|---|
| `check_cancelled` | `Callable[[], None] \| None` | `None` | 模型调用前后回调；任务取消或超限时由调用方抛出异常 |
| `fatal_exceptions` | `tuple[type[BaseException], ...]` | `()` | 致命异常类型元组；命中后立即原样上抛，不重试、不降级、不触发该次 `on_llm_attempt` |
| `map_ordered` | `OrderedMap \| None` | `None` | 有序并发执行器；仅 `autochunk` 多批并发时调用，为 `None` 则串行执行 |
| `on_llm_attempt` | `Callable[[LLMAttempt], None] \| None` | `None` | 单次模型调用尝试结束后的指标回调 |

### 1.4 `OrderedMap`

```python
class OrderedMap(Protocol):
    def __call__(self, func: Callable[[T], R], items: list[T], max_concurrency: int, /) -> list[R]: ...
```

| Parameter (positional-only) | Type | Description |
|---|---|---|
| `func` | `Callable[[T], R]` | 单项处理函数（可安全并发执行） |
| `items` | `list[T]` | 待处理项列表 |
| `max_concurrency` | `int` | 最大并发度 |
| **Returns** | `list[R]` | 与 `items` 长度相同、顺序严格一致的结果列表 |

### 1.5 `LLMAttempt`（位于 `aidev_rag.telemetry`）

```python
@dataclass(frozen=True)
class LLMAttempt:
    stage: LLMStage
    attempt: int
    status: LLMAttemptStatus
    duration_seconds: float
    prompt_bytes: int
```

| Field | Type | Description |
|---|---|---|
| `stage` | `LLMStage`（`StrEnum`） | 阶段标识：`coarse` / `refine`（autochunk）、`describe`（image_text）；兼容裸字符串比对 |
| `attempt` | `int` | 当前请求的第几次尝试，从 `1` 开始 |
| `status` | `LLMAttemptStatus`（`StrEnum`） | 本次尝试结果：`succeeded` 或 `failed`；兼容裸字符串比对 |
| `duration_seconds` | `float` | 单次尝试耗时（秒），不含重试等待 |
| `prompt_bytes` | `int` | `request.prompt` 的 UTF-8 字节数（不含图片） |

---

## 2. `aidev_rag.services.autochunk`

单篇 Markdown 文档语义切块服务。

```python
from aidev_rag.exceptions import InvalidOptionsError, LLMCallError
from aidev_rag.protocols import (
    AutoChunkOptions,
    Chunk,
    ChunkInput,
    ChunkResult,
    ChunkStats,
    RuntimeHooks,
)
from aidev_rag.services.autochunk import AutoChunker
```

### 2.1 `AutoChunker`

#### `AutoChunker.__init__`

```python
AutoChunker(options: AutoChunkOptions | None = None)
```

| Parameter | Type | Default | Description |
|---|---|---|---|
| `options` | `AutoChunkOptions \| None` | `None` | 切块配置；为 `None` 时使用默认 `AutoChunkOptions()` |

#### `AutoChunker.chunk`

```python
def chunk(
    self,
    doc: ChunkInput,
    llm: LLMInvoker,
    hooks: RuntimeHooks | None = None,
) -> ChunkResult
```

**Parameters**

| Parameter | Type | Required / Default | Description |
|---|---|---|---|
| `doc` | `ChunkInput` | *required* | 单篇 Markdown 文档输入（需先清理内嵌 data URI 图片） |
| `llm` | `LLMInvoker` | *required* | 单次模型调用回调 |
| `hooks` | `RuntimeHooks \| None` | `None` | 可选的取消检查、致命异常、有序并发与指标回调 |

**Returns**

- `ChunkResult`：包含按原文排序的分块列表 `chunks` 与统计对象 `stats`。空文档或纯空白文档返回 `ChunkResult(chunks=[], stats=ChunkStats())`。

**Raises**

- `aidev_rag.exceptions.LLMCallError`：粗切阶段模型调用重试耗尽（`__cause__` 为最后一次原始异常）。细切阶段重试耗尽不抛错，自动降级为机械切分。
- `hooks.fatal_exceptions` 中的调用方异常：命中时原样透传。

#### `AutoChunker.strategy`

```python
def strategy(self) -> dict
```

**Returns**

- `dict`：策略指纹快照字典。
  - 全默认配置返回：
    ```python
    {"method": "autochunk", "prompt_language": "zh", "output": {"fields": ["chunk_id", "text", "chunk_path"]}}
    ```
  - 当影响产物的配置项偏离默认值时，附带 `"params": {key: value, ...}`。

**Example**

```python
from aidev_rag.protocols import AutoChunkOptions, ChunkInput, RuntimeHooks
from aidev_rag.services.autochunk import AutoChunker

chunker = AutoChunker(AutoChunkOptions(max_concurrency=2, model_context_tokens=40960))
result = chunker.chunk(
    ChunkInput(text="# 部署\n准备环境...\n开始发布...", doc_name="部署手册.md"),
    llm=call_llm,
    hooks=RuntimeHooks(check_cancelled=guard, fatal_exceptions=(TaskCancelledError,)),
)

# Output:
# result.chunks -> [Chunk(chunk_id=0, text="# 部署\n准备环境...\n开始发布...", chunk_path=["部署手册.md", "部署"])]
# result.stats  -> ChunkStats(llm_calls=0, refine_fallbacks=0, context_overflow_skips=0)
# chunker.strategy() -> {"method": "autochunk", "prompt_language": "zh", "output": {"fields": ["chunk_id", "text", "chunk_path"]}}
```

### 2.2 Input Types

#### `ChunkInput`

```python
@dataclass(frozen=True)
class ChunkInput:
    text: str
    doc_name: str = ""
```

| Field | Type | Default | Description |
|---|---|---|---|
| `text` | `str` | *required* | 单篇文档 Markdown 全文 |
| `doc_name` | `str` | `""` | 带后缀文件名，作为 `chunk_path[0]`；为空时默认 `"未知文档"` |

#### `AutoChunkOptions`

```python
@dataclass(frozen=True)
class AutoChunkOptions:
    max_chunk_length: int = 2000
    min_chunk_length: int = 500
    overflow_ratio: float = 1.1
    structure_max_level: int = 1
    model_context_tokens: int = 40960
    context_safety_margin: int = 8960
    max_chunk_path_entry_chars: int = 512
    max_retries: int = 2
    retry_backoff_seconds: float = 5
    max_concurrency: int = 1
```

| Field | Type | Default | Constraints | In `strategy()` | Description |
|---|---|---|---|---|---|
| `max_chunk_length` | `int` | `2000` | 整数，`>= min_chunk_length > 0` | Yes | 期望分块上限（字符数） |
| `min_chunk_length` | `int` | `500` | 整数，`0 < v <= max_chunk_length` | Yes | 触发相邻块合并的最小块长（字符数） |
| `overflow_ratio` | `float` | `1.1` | 有限数，`>= 1` | Yes | 超限容忍比例 |
| `structure_max_level` | `int` | `1` | 整数，`0 <= v <= 6` | Yes | 进入章节划分与 `chunk_path` 的最大标题级别 |
| `model_context_tokens` | `int` | `40960` | 整数，`> context_safety_margin` | Yes | 模型上下文预算上限 |
| `context_safety_margin` | `int` | `8960` | 整数，`0 <= v < model_context_tokens` | Yes | 上下文安全预留余量 |
| `max_chunk_path_entry_chars` | `int` | `512` | 整数，`>= 3` | Yes | `chunk_path` 单级最大字符数（超出截断并拼 `"..."`） |
| `max_retries` | `int` | `2` | 整数，`>= 0` | No | 单次模型调用失败后的最大重试次数 |
| `retry_backoff_seconds` | `float` | `5` | 有限数，`>= 0` | No | 重试退避基数（秒），第 `n` 次重试等待 `n * retry_backoff_seconds` |
| `max_concurrency` | `int` | `1` | 整数，`>= 1` | No | 并发度（配合 `RuntimeHooks.map_ordered` 生效） |

只读属性：
- `options.limit -> int`：分块字符硬上限 `int(max_chunk_length * overflow_ratio)`（默认 `2200`）。
- `options.budget -> int`：单批 Prompt 字节预算 `model_context_tokens - context_safety_margin`（默认 `32000`）。

**Raises**
- `aidev_rag.exceptions.InvalidOptionsError`：构造时任一参数不满足约束（注：整数字段不接受 `bool`）。

### 2.3 Output Types

#### `ChunkResult`

```python
@dataclass(frozen=True)
class ChunkResult:
    chunks: list[Chunk]
    stats: ChunkStats
```

| Field | Type | Description |
|---|---|---|
| `chunks` | `list[Chunk]` | 按原文顺序排列的非空分块列表；无有效内容时为 `[]` |
| `stats` | `ChunkStats` | 本篇文档调用与降级统计 |

#### `Chunk`

```python
@dataclass(frozen=True)
class Chunk:
    chunk_id: int
    text: str
    chunk_path: list[str]
```

| Field | Type | Description |
|---|---|---|
| `chunk_id` | `int` | 文档内从 `0` 起连续递增的分块序号 |
| `text` | `str` | 分块正文，非空，且 `len(text) <= options.limit` |
| `chunk_path` | `list[str]` | 层级路径 `[doc_name, 标题1, ...]`，单级长度不超过 `max_chunk_path_entry_chars` |

#### `ChunkStats`

```python
@dataclass(frozen=True)
class ChunkStats:
    llm_calls: int = 0
    refine_fallbacks: int = 0
    context_overflow_skips: int = 0
```

| Field | Type | Default | Description |
|---|---|---|---|
| `llm_calls` | `int` | `0` | 本篇实际发起的模型调用总次数（含重试） |
| `refine_fallbacks` | `int` | `0` | 超长块细切重试耗尽后自动降级处理的批次数 |
| `context_overflow_skips` | `int` | `0` | 单批超上下文预算跳过模型调用的批次数 |

---

## 3. `aidev_rag.services.image_text`

单张图片信息提取与证据文本格式化服务，支持 **入库（`scene="ingest"`）** 与 **查询（`scene="query"`）** 两种场景。

```python
from aidev_rag.enums import ImageScene
from aidev_rag.exceptions import InvalidOptionsError, LLMCallError
from aidev_rag.protocols import (
    BLANK_IMAGE_TEXT,
    ImageDescription,
    ImageInput,
    ImageTextOptions,
    RuntimeHooks,
)
from aidev_rag.services.image_text import ImageTextExtractor
```

### 3.1 Constant

| Name | Type | Value | Description |
|---|---|---|---|
| `BLANK_IMAGE_TEXT` | `str` | `"无可提取的有效信息。"` | 表示图片无可用检索信息的标准文案 |

### 3.2 `ImageTextExtractor`

#### `ImageTextExtractor.__init__`

```python
ImageTextExtractor(options: ImageTextOptions | None = None)
```

| Parameter | Type | Default | Description |
|---|---|---|---|
| `options` | `ImageTextOptions \| None` | `None` | 图生文配置；为 `None` 时使用默认 `ImageTextOptions()` |

#### `ImageTextExtractor.describe`

```python
def describe(
    self,
    image: ImageInput,
    llm: LLMInvoker,
    hooks: RuntimeHooks | None = None,
) -> ImageDescription
```

**Parameters**

| Parameter | Type | Required / Default | Description |
|---|---|---|---|
| `image` | `ImageInput` | *required* | 单张图片输入（含 data URI、上下文与场景标识） |
| `llm` | `LLMInvoker` | *required* | 单次视觉模型调用回调 |
| `hooks` | `RuntimeHooks \| None` | `None` | 可选的取消/超时检查、致命异常与指标回调（不使用 `map_ordered`） |

**Returns**

- `ImageDescription`：提取后的摘要与描述。若图片无有效信息，正常返回且 `result.usable == False`（不重试、不抛错）。

**Raises**

- `aidev_rag.exceptions.InvalidOptionsError`：`image.scene` 不是 `"ingest"` 或 `"query"`。
- `aidev_rag.exceptions.LLMCallError`：模型调用异常或输出未满足 `摘要：...\n描述：...` 两行格式，且重试耗尽（`__cause__` 为最后一次异常）。
- `hooks.fatal_exceptions` 中的调用方异常：命中时原样透传。

#### `ImageTextExtractor.strategy`

```python
def strategy(self) -> dict
```

**Returns**

- `dict`：入库侧策略指纹快照。
  - 全默认配置返回：`{"prompt_revision": "image-semantics-20260813-v1"}`
  - 当 `max_context_chars` 或 `max_tokens` 非默认时，附带 `"params": {...}`。

#### `ImageTextExtractor.cache_identity`

```python
def cache_identity(self, image: ImageInput) -> str
```

**Parameters**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `image` | `ImageInput` | *required* | 待计算缓存标识的图片输入 |

**Returns**

- `str`：未哈希的明文输入标识，格式为 `"{revision}:{image.image}:{image.context[:max_context_chars]}"`（存在非默认产物参数时 `revision` 后附带排序压缩 JSON）。调用方需拼上 `namespace`（须区分租户与 `scene`）和 `model_name` 后自行哈希，禁止写入日志。

#### `ImageTextExtractor.inline_evidence`（staticmethod）

```python
@staticmethod
def inline_evidence(description: ImageDescription) -> str
```

**Parameters**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `description` | `ImageDescription` | *required* | 单张图片的描述对象 |

**Returns**

- `str`：固定返回 `"\n<图片信息>摘要：{summary}\n描述：{description}</图片信息>\n"`。

#### `ImageTextExtractor.append_evidence`（staticmethod）

```python
@staticmethod
def append_evidence(text: str, descriptions: list[ImageDescription]) -> str
```

**Parameters**

| Parameter | Type | Required | Description |
|---|---|---|---|
| `text` | `str` | *required* | 原始正文 |
| `descriptions` | `list[ImageDescription]` | *required* | 图片描述列表（方法不自动按 `usable` 过滤） |

**Returns**

- `str`：`descriptions` 为空时原样返回 `text`；否则返回 `text + "\n图片信息：\n" + "\n".join(d.as_text() for d in descriptions)`。

**Example**

```python
from hashlib import sha256

from aidev_rag.enums import ImageScene
from aidev_rag.protocols import ImageDescription, ImageInput, RuntimeHooks
from aidev_rag.services.image_text import ImageTextExtractor

extractor = ImageTextExtractor()

# 1) 入库场景（scene 支持 ImageScene.INGEST 或裸字符串 "ingest"）
ingest_img = ImageInput(image=data_uri, context="## 发布流程\n点击发布查看状态页。", scene=ImageScene.INGEST)
cache_key = "knowledge-image:" + sha256(
    f"{namespace}:{vision_model}:{extractor.cache_identity(ingest_img)}".encode("utf-8")
).hexdigest()

desc = extractor.describe(
    ingest_img,
    llm=call_vision_llm,
    hooks=RuntimeHooks(check_cancelled=budget_guard, fatal_exceptions=(TimeoutError,)),
)
# desc -> ImageDescription(summary="发布任务状态页", description="任务名称：发布；状态：成功")
# desc.usable -> True
# desc.as_text() -> "摘要：发布任务状态页\n描述：任务名称：发布；状态：成功"
# extractor.inline_evidence(desc) -> "\n<图片信息>摘要：发布任务状态页\n描述：任务名称：发布；状态：成功</图片信息>\n"

# 2) 查询场景（scene="query"，context 留空）
query_img = ImageInput(image=data_uri, scene="query")
q_desc = extractor.describe(query_img, llm=call_vision_llm)
if q_desc.usable:
    image_text = q_desc.as_text()
```

### 3.3 Input Types

#### `ImageInput`

```python
@dataclass(frozen=True)
class ImageInput:
    image: str
    context: str = ""
    scene: ImageScene | Literal["ingest", "query"] = ImageScene.INGEST
```

| Field | Type | Default | Description |
|---|---|---|---|
| `image` | `str` | *required* | 单张图片合法 data URI（PNG/JPEG/GIF/WEBP/BMP，≤10 MiB） |
| `context` | `str` | `""` | 图片所在分块 Markdown 原文；`scene="query"` 时应留空 `""` |
| `scene` | `ImageScene \| Literal["ingest", "query"]` | `ImageScene.INGEST` (`"ingest"`) | 场景标识：`ingest`（入库）或 `query`（查询） |

#### `ImageTextOptions`

```python
@dataclass(frozen=True)
class ImageTextOptions:
    max_context_chars: int = 4000
    max_tokens: int = 2048
    max_retries: int = 1
    retry_backoff_seconds: float = 0
```

| Field | Type | Default | Constraints | In `strategy()` / `cache_identity()` | Description |
|---|---|---|---|---|---|
| `max_context_chars` | `int` | `4000` | 整数，`> 0` | Yes | `context` 最大保留字符数 |
| `max_tokens` | `int` | `2048` | 整数，`> 0` | Yes | 写入 `LLMRequest.max_tokens` |
| `max_retries` | `int` | `1` | 整数，`>= 0` | No | 失败后的重试次数（默认最多尝试 2 次） |
| `retry_backoff_seconds` | `float` | `0` | 有限数，`>= 0` | No | 重试退避基数（秒），默认不等待 |

**Raises**
- `aidev_rag.exceptions.InvalidOptionsError`：构造时任一参数不满足约束（注：整数字段不接受 `bool`）。

### 3.4 Output Types

#### `ImageDescription`

```python
@dataclass(frozen=True)
class ImageDescription:
    summary: str
    description: str

    @property
    def usable(self) -> bool: ...

    def as_text(self) -> str: ...
```

| Member | Type / Signature | Description |
|---|---|---|
| `summary` | `str` | 单行摘要（已去首尾空白）；支持仅凭 `summary` / `description` 从缓存 `ImageDescription(**cached)` 还原 |
| `description` | `str` | 单行结构化描述（已去首尾空白） |
| `usable` | `bool`（property） | `summary` 与 `description` 均非空且 `description != BLANK_IMAGE_TEXT` 时为 `True` |
| `as_text()` | `() -> str` | 返回 `"摘要：{summary}\n描述：{description}"` |

---

## 4. `aidev_rag.enums` & `aidev_rag.exceptions`

### 4.1 Enums（`StrEnum`，与字符串完全兼容）

```python
from aidev_rag.enums import ImageScene, LLMAttemptStatus, LLMStage
```

| Enum | Members | Description |
|---|---|---|
| `LLMStage` | `COARSE = "coarse"`, `REFINE = "refine"`, `DESCRIBE = "describe"` | 模型调用阶段 |
| `LLMAttemptStatus` | `SUCCEEDED = "succeeded"`, `FAILED = "failed"` | 单次模型调用尝试结果 |
| `ImageScene` | `INGEST = "ingest"`, `QUERY = "query"` | 图生文业务场景 |

### 4.2 Exceptions（单继承统一异常树）

```python
from aidev_rag.exceptions import AIDevRAGError, InvalidOptionsError, LLMCallError
```

```text
Exception
└── aidev_rag.exceptions.AIDevRAGError
    ├── aidev_rag.exceptions.InvalidOptionsError
    └── aidev_rag.exceptions.LLMCallError
```

`autochunk` 与 `image_text` 共用同一套异常类，调用方可直接统一捕获 `AIDevRAGError`、`InvalidOptionsError` 或 `LLMCallError`。

---

## 5. Compatibility, Migration & Safety Notes

### 5.1 从 `0.0.1rc1` 迁移至 `0.0.1rc2` 的导入变更

`0.0.1rc2` 按 `aidev_agent` 官方分层结构重组了模块路径；**所有输入输出数据结构、方法签名、Prompt 模板、策略快照、缓存标识与重试/降级行为均保持完全不变**。已按 `0.0.1rc1` 接入的调用方只需替换 `import` 路径（若曾捕获 `AutoChunkError` / `ImageTextError`，改捕 `AIDevRAGError`；若曾引用类型别名 `Stage`，改用 `LLMStage`）：

| `0.0.1rc1` 旧导入 | `0.0.1rc2` 标准导入 |
|---|---|
| `from aidev_rag.runtime import LLMRequest, LLMInvoker, RuntimeHooks, OrderedMap` | `from aidev_rag.protocols import LLMRequest, LLMInvoker, RuntimeHooks, OrderedMap` |
| `from aidev_rag.runtime import LLMAttempt` | `from aidev_rag.telemetry import LLMAttempt` |
| `from aidev_rag.runtime import Stage` | `from aidev_rag.enums import LLMStage` |
| `from aidev_rag.autochunk import AutoChunker` | `from aidev_rag.services.autochunk import AutoChunker` |
| `from aidev_rag.autochunk import AutoChunkOptions, ChunkInput, Chunk, ChunkStats, ChunkResult` | `from aidev_rag.protocols import AutoChunkOptions, ChunkInput, Chunk, ChunkStats, ChunkResult` |
| `from aidev_rag.autochunk import AutoChunkError, InvalidOptionsError, LLMCallError` | `from aidev_rag.exceptions import AIDevRAGError, InvalidOptionsError, LLMCallError` |
| `from aidev_rag.image_text import ImageTextExtractor` | `from aidev_rag.services.image_text import ImageTextExtractor` |
| `from aidev_rag.image_text import ImageTextOptions, ImageInput, ImageDescription, BLANK_IMAGE_TEXT` | `from aidev_rag.protocols import ImageTextOptions, ImageInput, ImageDescription, BLANK_IMAGE_TEXT` |
| `from aidev_rag.image_text import ImageTextError, InvalidOptionsError, LLMCallError` | `from aidev_rag.exceptions import AIDevRAGError, InvalidOptionsError, LLMCallError` |

### 5.2 安全与埋点注意事项

- **指标不重复计数**：`RuntimeHooks.on_llm_attempt` 每次尝试（含重试）均会回调，勿再将 `ChunkStats.llm_calls` 叠加至同一尝试计数指标。
- **区分调用成功与图片可用**：图生文返回 `BLANK_IMAGE_TEXT` 时 `LLMAttempt.status == "succeeded"`，但 `desc.usable == False`；命中缓存未调用 `describe()` 时不触发 `on_llm_attempt`。
- **致命异常不上报普通失败**：命中 `fatal_exceptions` 时原样上抛，不触发该次 `on_llm_attempt`。
- **日志脱敏**：禁止记录 `ChunkInput.text`、`ImageInput.image`、`ImageInput.context`、`LLMRequest.prompt`、模型原始响应及未哈希的 `cache_identity()`。

---

## 6. 开发与本地验证

在插件目录 `src/plugins/aidev_rag` 下执行：

```bash
# 1. 初始化开发虚拟环境（要求 Python 3.11 + uv）
make init

# 2. 运行全量单元测试
make test

# 按指定文件运行单测
make test path=tests/services/test_autochunk.py

# 3. 运行 ruff 代码与格式检查（沿用仓库根 pyproject.toml 规范）
make lint

# 4. 构建分发包（wheel / sdist）
make build
```

---

## 7. 验证范围

- **单元测试覆盖**：4 个算法 Prompt 的 SHA-256 指纹回放、粗切/细切双阶段契约、UTF-8 字节预算分批与有序并发、超长行跳过与机械切分守恒、重试退避/取消检查/致命异常传播、图生文 `ingest`/`query` 双场景与缓存键、`StrEnum` 与统一异常树及公共门面导入一致性。
- **未在 SDK 单测中覆盖**：真实模型网关与鉴权凭据、真实图片读取转码与大小限制、平台侧分布式缓存、业务并发池及向量落库/检索链路（由接入方在联调环境独立验收）。
