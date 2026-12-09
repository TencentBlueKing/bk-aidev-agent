"""
WxBot 流式协议适配层。

协议映射契约：
- stream_id：单次用户消息对应的 wx 轮询键，格式 msg_id_timestamp，用于 RabbitMQ 队列名与客户端拉取。
- thread_id：Agent 会话续传键，按 group_id 由 AgentSession 管理，与 stream_id 一对多（一次会话多次请求共用一个 thread_id）。
- 事件映射：ChatCompletionAgent SSE 事件 -> LlmChunkMsg：
  - think -> think_content（合并后写入缓存，阈值见 CHUNK_FLUSH_THRESHOLD）
  - text -> content
  - reference_doc -> docs（metadata 列表）
  - error -> 单条 is_finish=True 错误消息，终止流
- 完成/错误态：正常结束或任意异常路径均写入 is_finish=True，确保 _reply_stream 不会悬挂。
- 并发：同 group_id 下每条消息独立 stream_id，队列按 stream_id 隔离，互不串流。
"""

import contextlib
import json
import logging
import time
import uuid
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from aidev_agent.core.citations import citation_index, select_cited
from django.conf import settings
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from aidev_wxbot.api.bkaidev import BkAiDevApi
from aidev_wxbot.context import Context, Message
from aidev_wxbot.context.message import MsgType
from aidev_wxbot.wxaibot.constants import QUEUE_EXPIRES_MS, THINKING_MESSAGE
from aidev_wxbot.wxaibot.inbound import sanitize_inbound_text
from aidev_wxbot.wxaibot.stream_registry import stream_registry
from aidev_wxbot.wxaibot.tracing import CLIENT, record_failure, wxbot_span

logger = logging.getLogger(__name__)

# 流式桥接：chunk 合并阈值（think/content 累积超过此长度再写队列）；首包「正在思考中...」由 views 返回，此处不处理
CHUNK_FLUSH_THRESHOLD = 50
MAX_BATCH_CONSUME_COUNT = 30
MAX_THINK_ONLY_BATCH_CONSUME_COUNT = 10
THINKING_MSG = THINKING_MESSAGE


def stream_msg(content, is_finish, stream_id, msg_items: list[dict] | None = None):
    stream = {
        "id": stream_id,
        "finish": is_finish,
        "content": content,
    }
    if is_finish and msg_items:
        stream["msg_item"] = msg_items
    return {
        "msgtype": "stream",
        "stream": stream,
    }


def _escape_markdown_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _normalize_url(raw_url: str) -> str:
    if not raw_url:
        return ""

    parts = urlsplit(raw_url)
    if not parts.scheme:
        return quote(raw_url, safe="/%#?&=:@+-._~")

    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            quote(parts.path, safe="/%:@+-._~"),
            quote(parts.query, safe="=&%:@/+,-._~"),
            # Hash 路由可能包含查询参数，必须保留分隔符及已有的百分号编码。
            quote(parts.fragment, safe="?=&%:@/+,-._~"),
        )
    )


def text_msg(content):
    return {"msgtype": "text", "text": {"content": content}}


def format_reference_documents(documents: list[dict], answer: str = "") -> str:
    """把引用文档渲染为回答之后独立的一段，两种企微传输共用。

    优先按 [n] 筛选；漏标时匹配完整文档标题，匹配不到才列出本次检索到的全部文档。
    空行和分隔线让 Markdown 不把这一段并入回答末尾的列表项；标题与每条文档各自成段，
    与回答正文保持相同的段落间距，避免整段挤在一起。
    """
    if not documents:
        return ""
    cited = select_cited(documents, answer)
    if cited:
        title, numbered = "参考文档", [(citation_index(document), document) for document in cited]
    else:
        title, numbered = "本次检索相关文档", list(enumerate(documents, start=1))
    lines = [
        f"[{number}] [{_escape_markdown_text(str(document.get('display_name', '')))}]"
        f"({_normalize_url(str(document.get('path', '')))})"
        for number, document in numbered
    ]
    return f"\n\n---\n\n**{title}**\n\n" + "\n\n".join(lines) + "\n"


class LlmChunkMsg(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    is_finish: bool = Field(default=False)
    docs: list[dict] = Field(default_factory=list)
    msg_items: list[dict] = Field(default_factory=list)
    content: str = Field(default_factory=str)
    stream_id: str = Field(default_factory=str)
    think_content: str = Field(default_factory=str)
    # Pydantic 私有属性，不参与序列化
    _cached_think_content: str = PrivateAttr(default="")
    _flow_task_id: str = PrivateAttr(default="")
    # wxbot formatters 缓存：轮询过程中的最新节点快照和任务状态，供 _on_flow_end 使用
    _flow_nodes_cache: dict = PrivateAttr(default_factory=dict)
    _flow_last_task_state: str = PrivateAttr(default="")

    @property
    def docs_content(self):
        return format_reference_documents(self.docs, self.content)

    def _is_think_only_chunk(self, message_data: dict) -> bool:
        return bool(message_data.get("think_content")) and not message_data.get("content")

    @staticmethod
    def _safe_delete_queue(rabbitmq_client, queue_name: str):
        """安全删除队列，忽略异常以避免影响主流程"""
        with contextlib.suppress(Exception):
            rabbitmq_client.delete_queue(queue_name)

    def append_to_cache(self, rabbitmq_client):
        """将消息内容发送到RabbitMQ队列"""
        try:
            queue_name = self.stream_id

            # 缓存 think_content 用于企微轮询保持显示
            if self.think_content:
                self._cached_think_content = self.think_content

            if self.is_finish and not self.msg_items:
                from .image_reply import prepare_callback_image_reply

                self.content, self.msg_items = prepare_callback_image_reply(
                    self.content, BkAiDevApi().convert_knowledge_image_urls
                )

            # 准备消息数据，包含 cached_think_content 以支持跨实例读取
            message_data = {
                "content": self.content,
                "think_content": self.think_content,
                "cached_think_content": self._cached_think_content,
                "is_finish": self.is_finish,
                "docs": self.docs,
                "msg_items": self.msg_items,
                "timestamp": time.time(),
            }
            # 使用独立的连接发送消息，避免并发冲突
            queue_expires_ms = max(QUEUE_EXPIRES_MS, (settings.MAX_MESSAGE_TIME + 60) * 1000)
            rabbitmq_client.declare_queue(
                queue_name, durable=False, auto_delete=False, arguments={"x-expires": queue_expires_ms}
            )
            success = rabbitmq_client.publish_message("", queue_name, message_data)
            if not success:
                logger.error(f"发送消息到队列 {queue_name} 失败")

        except Exception as e:
            logger.error(f"append_to_cache 出错: {e}, stream_id: {self.stream_id}")
            raise e

    def wxaibot_msg_json_from_cache(self, rabbitmq_client):
        """从RabbitMQ队列读取消息内容"""
        try:
            queue_name = self.stream_id
            stream_time = int(self.stream_id.split("_")[1])
            # 检查消息是否超时
            if time.time() - stream_time > settings.MAX_MESSAGE_TIME:  # 消息时间太久
                cancelled = stream_registry.cancel(self.stream_id)
                logger.warning(
                    "event=wxbot_stream_timeout stream_id=%s max_message_time=%s agent_cancelled=%s",
                    self.stream_id,
                    settings.MAX_MESSAGE_TIME,
                    cancelled,
                )
                self._safe_delete_queue(rabbitmq_client, queue_name)
                return stream_msg("消息超时！请重新发送！", True, self.stream_id)

            # 等待队列中有消息
            for i in range(3):  # 队列里还没消息
                queue_info = rabbitmq_client.get_queue_info(queue_name)
                if queue_info and queue_info.get("message_count", 0) > 0:
                    break
                else:
                    logger.info(f"stream_id:{self.stream_id} 消息还未有第一次回复...")
                    time.sleep(1)
            else:
                return stream_msg(THINKING_MSG, self.is_finish, self.stream_id)

            latest_message_data = None
            cached_think = ""

            # 批量读取当前积压的消息，但只返回最新快照，避免重复拼接历史内容
            for batch_index in range(MAX_BATCH_CONSUME_COUNT):
                try:
                    message_info = rabbitmq_client.get_message(queue_name, auto_ack=True)
                    if not message_info:
                        if latest_message_data:
                            break
                        time.sleep(0.3)
                        continue

                    latest_message_data = message_info["body"]
                    # 从消息体中恢复缓存，解决跨实例缓存丢失问题
                    cached_think = latest_message_data.get("cached_think_content", "") or cached_think
                    if latest_message_data.get("is_finish", False):
                        break
                    if self._is_think_only_chunk(latest_message_data) and (
                        batch_index + 1 >= MAX_THINK_ONLY_BATCH_CONSUME_COUNT
                    ):
                        break
                except Exception as e:
                    logger.error(f"stream_id:{self.stream_id} 读取队列消息出错: {e}")
                    self._safe_delete_queue(rabbitmq_client, queue_name)
                    return stream_msg("读取消息失败，请重试", True, self.stream_id)

            if not latest_message_data:
                # 队列为空时使用缓存的 think_content 避免内容闪烁
                if cached_think:
                    return stream_msg(f"<think>{cached_think}</think>", self.is_finish, self.stream_id)
                return stream_msg(THINKING_MSG, self.is_finish, self.stream_id)

            self.is_finish = latest_message_data.get("is_finish", False)
            msg_items = latest_message_data.get("msg_items", []) if self.is_finish else []
            content = latest_message_data.get("content", "")
            answer = content
            thinking_content = latest_message_data.get("think_content", "")
            if thinking_content:
                content = f"<think>{thinking_content}</think>{content}"
            if self.is_finish:
                try:
                    rabbitmq_client.delete_queue(queue_name)
                    logger.debug(f"stream_id:{self.stream_id} 队列 {queue_name} 已删除")
                    self.docs = latest_message_data.get("docs", [])
                    content += format_reference_documents(self.docs, answer)
                except Exception as e:
                    logger.error(f"stream_id:{self.stream_id} 删除队列 {queue_name} 失败: {e}")
            logger.info(f"stream_id:{self.stream_id} 回复的内容: {content}")
            return stream_msg(content, self.is_finish, self.stream_id, msg_items)
        except Exception as e:
            logger.error(f"stream_id:{self.stream_id} wxaibot_msg_json_from_cache 出错: {e}")
            return stream_msg("读取消息失败，请重试", True, self.stream_id)


class WxWorkAiBotContext(Context):
    origin_dict: Any = Field(default={})
    stream_id: str = Field(default="")
    msg_id: str = Field(default="")


class ContextGenerator:
    """
    分析原始信息，生成Context

    参看utils/context/__init__.py定义的Context类。
    """

    def __init__(self, payload: dict):
        self.payload = payload
        self.max_recursion = 3

    def generate(self) -> WxWorkAiBotContext:
        logger.info(f"企微传递的参数是 {json.dumps(self.payload, ensure_ascii=False)}")
        sender_code = self.payload.get("from", {}).get("userid")
        with wxbot_span("wxbot.identity.convert_to_rtx", kind=CLIENT) as span:
            try:
                sender_id = BkAiDevApi().convert_to_rtx(sender_code)["userid"]
                span.set_attribute("wxbot.identity.fallback", False)
            except Exception as e:
                record_failure(span, e)
                span.set_attribute("wxbot.identity.fallback", True)
                logger.error("convert_to_rtx 出错: %s", type(e).__name__)
                sender_id = sender_code
        from_type = self.payload.get("chattype")
        chat_id = self.payload.get("chatid")
        ctx_data = {
            "msg_id": self.payload.get("msgid", uuid.uuid4().hex),
            "from_type": from_type,
            "sender_id": sender_id,
            "sender_code": sender_code,
            "to_me": True,
            "origin_dict": self.payload,
            "group_id": chat_id if chat_id else sender_id,
        }

        ctx = WxWorkAiBotContext(**ctx_data)
        message = Message()
        origin_msg_type = self.payload["msgtype"]
        ctx.message = getattr(self, f"_{origin_msg_type}_create")(message, self.payload)
        return ctx

    def _text_create(self, message: Message, payload: dict):
        content = sanitize_inbound_text(payload["text"]["content"])
        message.msg_type = MsgType.Text.value
        message.text = content
        return message

    def _event_create(self, message: Message, payload: dict):
        message.msg_type = MsgType.Event.value
        message.event = payload.get("event", {}).get("eventtype")
        message.event_key = payload.get("event", {}).get("template_card_event", {}).get("event_key")
        message.text = ""
        message.wxaibot_template_card_event = payload.get("event", {}).get("template_card_event")
        return message

    def _stream_create(self, message: Message, payload: dict):
        message.msg_type = MsgType.Stream.value
        message.stream_id = payload.get("stream").get("id")
        return message
