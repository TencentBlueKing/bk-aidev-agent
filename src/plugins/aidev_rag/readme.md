# aidev-rag

平台在三个位置调用 SDK：

- **文档导入**：将单篇 Markdown 传给 `AutoChunker.chunk()`，每个分块转成一条 `Document`。
- **图片入库**：用 `ImageInput(image=uri, context=chunk.text, scene="ingest")` 逐张提取摘要和描述，增强索引文本，保留原文。
- **带图查询**：用 `ImageInput(image=uri, scene="query")` 逐张提取图片信息，与用户文本拼成检索词，再走原有检索链路。

两个图片场景共用 `ImageTextExtractor.describe()`。SDK 提供同步接口，只依赖 Python 3.11 标准库。平台负责模型调用、媒体鉴权、缓存、并发调度、向量化和检索。

## 1. 快速使用

调用 `chunk()` 或 `describe()` 时，传入待处理的文档或图片和一个 `llm` 回调。回调接收 `LLMRequest`，调用一次模型并返回文本。下面的示例用固定回包演示三个入口，可直接运行，无需网关或真实图片。

```python
from aidev_rag.autochunk import AutoChunker, ChunkInput
from aidev_rag.image_text import ImageInput, ImageTextExtractor
from aidev_rag.runtime import LLMRequest, RuntimeHooks


def fake_llm(request: LLMRequest) -> str:
    if request.images:
        return "摘要：发布任务详情\n描述：任务名称：发布；状态：成功"
    return "<split>p2</split>"


# 离线联调用列表收集调用事件。生产环境的指标回调见第 6 节。
attempts = []
hooks = RuntimeHooks(on_llm_attempt=attempts.append)

# 构造超过默认长度上限的章节，确保实际调用切分模型。
markdown = "# 发布\n![任务详情](task.png)" + "准备" * 600 + "\n" + "执行" * 600
result = AutoChunker().chunk(ChunkInput(markdown, "手册.md"), llm=fake_llm, hooks=hooks)
assert len(result.chunks) == 2 and result.stats.llm_calls == 1
chunk = result.chunks[0]
assert (chunk.chunk_id, chunk.chunk_path) == (0, ["手册.md", "发布"])

extractor = ImageTextExtractor()
uri = "data:image/png;base64,AA=="  # 仅供模拟回包使用，不能发给真实网关
image = ImageInput(image=uri, context=chunk.text, scene="ingest")
info = extractor.describe(image, llm=fake_llm, hooks=hooks)
assert info.usable and info.summary == "发布任务详情"

query_image = ImageInput(image=uri, scene="query")
answer = extractor.describe(query_image, llm=fake_llm, hooks=hooks)
assert answer.as_text() == "摘要：发布任务详情\n描述：任务名称：发布；状态：成功"
assert [event.stage for event in attempts] == ["coarse", "describe", "describe"]
assert all(event.attempt == 1 and event.status == "succeeded" for event in attempts)
```

## 2. 把固定回包换成平台模型

在平台侧保留现有模型初始化、租户鉴权、超时、取消和追踪逻辑。以下适配代码放在平台项目中，使用平台已有的 `langchain_core`。`invoke_once` 接收单个 `HumanMessage`，返回带 `.content` 的模型响应。

```python
from langchain_core.messages import HumanMessage

from aidev_rag.runtime import LLMRequest


def make_invoker(invoke_once):
    def invoke(request: LLMRequest) -> str:
        content = request.prompt
        if request.images:
            content = [{"type": "text", "text": request.prompt}]
            content.extend(
                {"type": "image_url", "image_url": {"url": uri}}
                for uri in request.images
            )
        response = invoke_once(HumanMessage(content=content))
        return response.content if isinstance(response.content, str) else ""

    return invoke
```

在平台的两个调用点分别创建回调：

- 文本模型接收消息列表：`text_llm = make_invoker(lambda message: text_model.invoke([message]))`。
- 视觉模型复用 `ImageDescriber` 的单图限时调用：在该类内部使用 `vision_llm = make_invoker(self._invoke)`。不要再套用原 `describe()` 的重试循环。

接网关时注意三点：

1. 保留 SDK 生成的 Prompt。文本请求只发文本；图片请求在同一条用户消息中先放文本，再按顺序放图片。不要再套一层业务 Prompt。
2. 模型和采样参数由平台控制。示例假设模型初始化时已配置好参数。协议默认 `temperature=0`、`enable_thinking=False`；`max_tokens` 在切块时为 `None`，图生文时默认为 `2048`。如果按请求设置参数，`None` 时省略该项。
3. 关闭客户端自动重试（`max_retries=0`）。请求异常直接抛出，**不要把网关异常转成空字符串**，否则 autochunk 会当作没有切分点。

## 3. 文档导入：autochunk

在平台 `autochunk_chunker` 中，对每篇文档调用一次 `chunk()`。平台先将文件解析为 Markdown，清理内嵌 data URI，保留后续需要定位的图片引用。`doc_name` 传带后缀的文件名，留空时路径根节点为「未知文档」。

```python
from langchain_core.documents import Document

from aidev_rag.autochunk import AutoChunker, AutoChunkOptions, ChunkInput


def split_document(doc, doc_name, llm, hooks=None):
    options = AutoChunkOptions(max_concurrency=2, model_context_tokens=40960)
    result = AutoChunker(options).chunk(
        ChunkInput(text=doc.page_content, doc_name=doc_name),
        llm=llm,
        hooks=hooks,
    )
    docs = [
        Document(
            page_content=chunk.text,
            metadata={**doc.metadata, "chunk_id": chunk.chunk_id, "chunk_path": chunk.chunk_path},
        )
        for chunk in result.chunks
    ]
    return docs, result.stats
```

调用 `docs, stats = split_document(doc, doc_name, text_llm, chunk_hooks)`。`docs` 为空时走平台的无有效内容处理，不写入空分块。否则按返回顺序入库，`chunk_id` 在每篇文档内从 0 开始。`chunk_hooks` 的配置见第 6 节，联调时可省略。

联调时可用 `stats` 判断模型是否实际执行：

- `llm_calls`：实际请求次数，含重试。默认按 H1 分节，单节不超过 2200 字符时直接输出，调用次数为 0 属于正常情况。
- `context_overflow_skips`：超预算跳过模型的批次数。预算按完整 Prompt 的 UTF-8 字节计算，默认 `40960 - 8960 = 32000` 字节。单行超限时走机械切分。
- `refine_fallbacks`：细切重试耗尽的批次数。此时仍可使用返回的分块。

## 4. 图片入库：给分块生成索引文本

在平台 `DocumentImageEnhancer` 中定位图片节点，鉴权、读取并转换为 `data:image/...;base64,...`。每次 `describe()` 只接收一张图片，不接受文件路径或普通 URL。平台负责校验格式和大小（PNG、JPEG、GIF、WEBP、BMP，单图不超过 10 MiB）。

下面的函数返回一个可插入的文本片段和对应的引用信息。`llm` 传适配后的视觉模型回调，`context` 使用分块原文，SDK 默认截取前 4000 个字符。

```python
from aidev_rag.image_text import ImageInput, ImageTextExtractor

extractor = ImageTextExtractor()


def describe_node(doc, url, data_uri, llm, hooks=None):
    image = ImageInput(image=data_uri, context=doc.page_content, scene="ingest")
    info = extractor.describe(image, llm=llm, hooks=hooks)
    if not info.usable:
        return None
    reference = {
        "url": url,
        "page": doc.metadata.get("page"),
        "summary": info.summary,
        "description": info.description,
    }
    return extractor.inline_evidence(info), reference
```

调用 `result = describe_node(doc, url, data_uri, vision_llm, ingest_hooks)`，其中 `doc` 是上一步切出的单个分块，`ingest_hooks` 见第 6 节：

1. 返回 `None` 时保留原图片，跳过本张描述。多图去重时同时考虑图片和所在分块的上下文。
2. 否则用 `fragment, reference = result` 解包。将 `fragment` 插到**索引副本**的对应图片节点后，把副本写入 `metadata["image_index_text"]`，将 `reference` 收集到 `metadata["image_references"]`。不要覆盖 `doc.page_content`。
3. 只有引用信息、没有索引副本时，可用 `extractor.append_evidence(text, descriptions)` 生成文末附录。传入已过滤的 `ImageDescription` 列表，避免给已有行内描述的文本重复追加。

## 5. 图片查询：生成最终检索词

平台先拆分用户文本和图片。查询侧使用 `scene="query"`，不传分块上下文。SDK 返回两行 `摘要：…\n描述：…`，平台负责拼接用户文本。下例按输入顺序处理，可将逐图调用替换为平台的有序并发实现。

```python
from aidev_rag.image_text import ImageInput, ImageTextExtractor, LLMCallError


def build_query_text(query_text, data_uris, llm, hooks=None):
    extractor = ImageTextExtractor()
    parts = []
    for uri in data_uris:
        try:
            info = extractor.describe(ImageInput(image=uri, scene="query"), llm=llm, hooks=hooks)
        except LLMCallError:
            # 这里由平台记录单图失败，保留其他可用图片和用户文本。
            continue
        if info.usable:
            parts.append(info.as_text())

    image_text = "\n".join(parts)
    if not query_text.strip() and not image_text:
        raise ValueError("未能提取有效图片信息，请补充文字或重试")
    if not query_text.strip():
        return image_text
    return f"{query_text}\n图片信息：{image_text}" if image_text else query_text
```

调用 `build_query_text(query_text, data_uris, vision_llm, query_hooks)`，`query_hooks` 见第 6 节。纯文本传空列表，直接返回原文，不调用视觉模型。纯图片传空字符串，只返回摘要和描述。图文混合时，例如用户问「发布成功了吗？」，传给检索链路的字符串为：

```text
发布成功了吗？
图片信息：摘要：发布任务详情
描述：任务名称：发布；状态：成功
```

## 6. 生产接入：埋点、取消、重试与缓存

### 6.1 autochunk：接入平台现有模型指标

SDK 通过 `RuntimeHooks.on_llm_attempt` 传递单次调用事件，平台负责写入监控系统。**不传回调就没有调用事件**，但 `chunk()` 正常返回时仍有 `result.stats`。接入后移除原调用处的重复上报，避免一次请求计数两次。

在平台切块模块中，将 `LLMAttempt` 转成 `knowledge_metrics.py` 现有函数需要的关键字参数。模型名取自平台配置；取消检查、任务过期异常和并发执行器复用导入链路的实现。

```python
from django.conf import settings

from aidev.resource.knowledge_base.knowledge_metrics import record_knowledge_import_autochunk_llm_attempt
from aidev_rag.runtime import LLMAttempt, RuntimeHooks


def record_chunk_attempt(event: LLMAttempt) -> None:
    record_knowledge_import_autochunk_llm_attempt(
        model=settings.KNOWLEDGE_BASE_AUTOCHUNK_MODEL,
        attempt=event.attempt,
        status=event.status,
        duration_seconds=event.duration_seconds,
        prompt_bytes=event.prompt_bytes,
    )


chunk_hooks = RuntimeHooks(
    check_cancelled=execution_guard,
    fatal_exceptions=(StaleImportTaskError,),
    map_ordered=bounded_map_in_order,
    on_llm_attempt=record_chunk_attempt,
)
```

联调时检查这三个平台指标：

- `knowledge_import_autochunk_llm_attempts_total`：每次尝试加 1，含重试。`attempt` 从 1 开始，表示当前请求的第几次尝试。
- `knowledge_import_autochunk_llm_duration_seconds`：单次尝试耗时，单位为秒，不含重试前的等待时间。
- `knowledge_import_autochunk_prompt_bytes`：完整 Prompt 的 UTF-8 字节数，不含图片。

SDK 用 `event.stage` 区分粗切 `coarse` 和细切 `refine`。平台现有函数不接收 `stage`，上述指标合并两个阶段。若需分阶段观察，在回调中单独消费该字段。

### 6.2 autochunk：按文档汇总调用和降级次数

第 3 节的 `split_document()` 返回 `(docs, stats)`。可在同一次导入任务内按文档汇总，任务结束后将汇总值交给平台的任务统计逻辑：

```python
from collections import Counter
from dataclasses import asdict

totals = Counter()
for doc, doc_name in documents:
    docs, stats = split_document(doc, doc_name, text_llm, chunk_hooks)
    totals.update(asdict(stats))
    # 继续处理本篇 docs，空列表按无有效内容处理。
```

`documents` 为平台提供的 `(Document, 文件名)` 序列。`totals` 累加 `llm_calls`、`refine_fallbacks` 和 `context_overflow_skips`，字段含义见第 3 节。不要将 `llm_calls` 再累加到尝试次数指标。粗切失败抛异常时没有 `stats`，已发生的普通失败仍可从回调观察。

### 6.3 图生文：区分入库和查询

两种场景的 `event.stage` 均为 `describe`。创建回调时绑定 `scene` 和实际视觉模型名。`emit` 是平台提供的上报函数，示例按关键字传参；不要把图生文事件写入 autochunk 的指标。

```python
from dataclasses import asdict

from aidev_rag.runtime import LLMAttempt, RuntimeHooks


def make_image_hooks(scene, model, budget, emit):
    def record_attempt(event: LLMAttempt) -> None:
        emit(scene=scene, model=model, **asdict(event))

    return RuntimeHooks(
        check_cancelled=budget.remaining,
        fatal_exceptions=(TimeoutError, StaleImportTaskError),
        on_llm_attempt=record_attempt,
    )


# 分别放在第 4 节的入库调用点和第 5 节的查询调用点。
ingest_hooks = make_image_hooks("ingest", vision_model_name, ingest_budget, emit)
query_hooks = make_image_hooks("query", vision_model_name, query_budget, emit)
```

单次调用的 `status` 与图片最终是否可用是两个统计口径：

- 首次输出格式错误、重试成功：收到 `failed`、`succeeded` 两条事件，图片只处理了一张。
- 模型按格式返回「无可提取的有效信息。」：事件为 `succeeded`，结果为 `usable=False`，不重试。
- 命中平台缓存且未调用 `describe()`：没有调用事件。平台仍需根据缓存结果统计图片是否可用。

图片数量、成功数、失败数和查询降级状态由平台在汇总图片结果后记录，不能直接用模型尝试次数推算。

### 6.4 并发与取消

- `map_ordered(func, items, max_concurrency)` 只用于粗切多批次，且需设置 `max_concurrency > 1`。结果必须与输入同序。细切串行，多图调度由平台处理。
- 回调可能并发执行，使用支持并发的指标实现。上报异常会向调用方传播，平台应在回调内处理监控组件自身的错误。
- 按单图计时时，逐图创建 `budget` 和对应的 hooks。`check_cancelled` 抛错或模型抛出 `fatal_exceptions` 中的异常时，SDK 原样上抛，不重试、不降级。模型抛出的致命异常不触发本次指标回调，取消与超时由平台单独记录。

### 6.5 调用失败怎么处理

- **autochunk**：调用失败默认重试两次，分别等待 5、10 秒。粗切耗尽抛 `aidev_rag.autochunk.LLMCallError`，平台终止本篇导入。细切耗尽由 SDK 降级。返回文本解析不出切点时按无切点处理，不额外重试。
- **图生文**：调用失败或未按摘要、描述两行返回，默认立即重试一次。耗尽抛 `aidev_rag.image_text.LLMCallError`。入库时按平台策略终止导入；查询时可保留其余有效输入。模型明确返回「无可提取的有效信息。」时，`usable=False`，不抛错、不重试。
- **参数错误**：对应模块抛 `InvalidOptionsError`，检查配置后再调用。两模块的同名异常是不同类型，分别捕获。

### 6.6 复用图片描述

缓存由平台读写。调用 `describe()` 前计算缓存键，命中后用 `ImageDescription(**cached)` 恢复。未命中时仅缓存 `usable=True` 的 `summary` 和 `description`。

```python
from hashlib import sha256


def image_cache_key(extractor, image, namespace, model):
    identity = extractor.cache_identity(image)
    digest = sha256(f"{namespace}:{model}:{identity}".encode("utf-8")).hexdigest()
    return f"knowledge-image:{digest}"
```

`namespace` 必须区分租户、场景及知识库或用户。`cache_identity()` 不含场景名，入库和查询使用不同模板，不能共用命名空间。不要记录原文、图片、完整请求、模型响应或未哈希的标识。

平台生成导入策略快照时，分别读取 `chunker.strategy()` 和 `extractor.strategy()`，再补入平台模型信息。默认快照沿用首版协议；切换到优化模板时建议更换图片缓存命名空间。SDK 不操作历史数据。

## 7. 联调验证

接入真实网关后，用一篇含图片的长文档验证：分块编号连续、原文未改写、索引副本含图片描述。再分别发起纯文本、纯图片和图文混合查询，核对传给检索器的最终字符串。

联调埋点时，先用第 1 节示例确认收到 1 条粗切和 2 条图生文事件，再接平台回调。对正常返回的单篇文档，`coarse` 和 `refine` 事件数之和应等于 `stats.llm_calls`。检查两次 `describe` 分别归入 `ingest` 和 `query`。离线用例不验证网关鉴权、监控系统入库或真实模型效果。
