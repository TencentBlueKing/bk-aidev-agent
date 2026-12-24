"""真实 Chat、ReAct 和 Django 缓存，模型按本轮绑定集合选择调用路径。"""

import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aidev_agent.config import settings as sdk
from aidev_agent.pydantic_models import ExecuteKwargs, SecuritySettings
from aidev_agent.services.agent.chat import ChatCompletionAgent
from aidev_agent.services.messages_handler import GeneratorStreamingHelper, InMemoryQueueMessageHandler
from aidev_bkplugin.models import Checkpoint, Write
from aidev_bkplugin.packages.checkpoint.bk_django_saver import BKDjangoSaver
from aidev_bkplugin.services import chat_tasks
from aidev_bkplugin.services.producer_dispatch import ChatExecutionSpec
from aidev_bkplugin.services.tool_popularity import DjangoToolPopularityStore
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import MemorySaver


def echo(value: str):
    """Return the input."""
    return value


class Model(FakeMessagesListChatModel):
    model_name: str = "gpt-4o"
    bound: list[str] = []
    requested: tuple[str, ...] = ("echo", "a", "echo")

    def bind_tools(self, tools, **kwargs):
        self.bound = [t.name if hasattr(t, "name") else t["function"]["name"] for t in tools]
        if not self.responses:
            names = self.requested
            cold = [name for name in dict.fromkeys(names) if name not in self.bound]
            if cold:
                self.responses.append(call("tool_describe", names=cold))
            calls = []
            for index, name in enumerate(names):
                args = {"value": str(index)}
                if name in cold:
                    name, args = "tool_call", {"name": name, "arguments": args}
                calls.append({"name": name, "args": args, "id": f"call-{index}"})
            self.responses.append(AIMessage(content="", tool_calls=calls))
            self.responses.append(AIMessage(content="finished"))
        return self


def call(name, /, **args):
    return AIMessage(content="", tool_calls=[{"id": f"id_{name}", "name": name, "args": args}])


def make_agent(store):
    model = Model(responses=[])
    return ChatCompletionAgent.model_construct(
        checkpointer=MemorySaver(),
        memory_agent_code="demo",
        thread_id="popularity-test",
        tool_popularity_store=store,
        chat_model=model,
        security_settings=SecuritySettings(),
        messages=[HumanMessage(content="echo")],
        tools=[StructuredTool.from_function(echo, name=n) for n in ["echo", "a", "b", "c", "d", "e"]],
    )


@pytest.fixture
def enabled(monkeypatch):
    for k, v in {
        "BKAI_TOOL_POPULARITY_ENABLED": True,
        "BKAI_TOOL_LAZY_LOADING_THRESHOLD": 5,
        "BKAI_TOOL_LAZY_LOADING_ENABLED": True,
    }.items():
        monkeypatch.setitem(sdk._resolved, k, v)
    for method in [
        "_sync_session_caller_context",
        "_prepare_pre_run_history",
        "_update_aidev_agent_header",
        "_fetch_execute_pv",
        "_fetch_platform_pv",
    ]:
        monkeypatch.setattr(ChatCompletionAgent, method, lambda *args: None)
    monkeypatch.setattr(GeneratorStreamingHelper, "_schedule_session_cleanup", Mock())


@pytest.fixture
def file_store(settings, tmp_path):
    settings.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.filebased.FileBasedCache", "LOCATION": str(tmp_path)}
    }
    return DjangoToolPopularityStore()


@pytest.mark.parametrize("stream", [False, True])
def test_cold_then_hot(enabled, file_store, stream):
    store = file_store
    for warm in [False, True]:
        agent = make_agent(store)
        result = agent.execute(ExecuteKwargs(stream=stream, input="echo"))
        if stream:
            assert store.get_scores("demo") == ({"echo": 1, "a": 1} if warm else {})
            events = str(list(result))
            assert "RUN_FINISHED" in events and "RUN_ERROR" not in events
            assert ("tool_describe" in events) != warm
        else:
            assert result["choices"][0]["delta"]["content"] == "finished"
        assert ("echo" in agent.chat_model.bound) == warm
        assert store.get_scores("demo") == dict.fromkeys(("echo", "a"), 1.98 if warm else 1)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("retain_one", [False, True])
def test_new_sessions_after_tool_replacement(enabled, file_store, stream, retain_one):
    """同一 agent_code 发布后保留旧缓存，新会话仅使用新版本的工具。"""
    old = make_agent(file_store)
    old.thread_id = "before-release"
    old.execute(ExecuteKwargs(stream=False, input="echo"))
    assert file_store.get_scores("demo") == {"echo": 1, "a": 1}

    second = "a" if retain_one else "new_second"
    current = ("new_first", second, "n3", "n4", "n5", "n6")
    initially_hot = {"a"} if retain_one else set()
    for index, expected in enumerate([initially_hot, set(current[:2])]):
        agent = make_agent(DjangoToolPopularityStore())
        agent.thread_id = f"after-release-{index}"
        agent.tools = [StructuredTool.from_function(echo, name=name) for name in current]
        agent.chat_model.requested = current[:2]
        result = agent.execute(ExecuteKwargs(stream=stream, input="new tools"))
        if stream:
            events = "".join(result)
            assert "RUN_FINISHED" in events and "RUN_ERROR" not in events
            assert ("tool_describe" in events) == (index == 0)
        else:
            assert result["choices"][0]["delta"]["content"] == "finished"
        bound = set(agent.chat_model.bound)
        assert bound.isdisjoint({"echo", "a"} - set(current))
        assert bound.intersection(current) == expected
        scores = file_store.get_scores("demo")
        assert scores["echo"] > 0
        assert scores["new_first"] == (1 if index == 0 else 1.98)


@pytest.mark.django_db(transaction=True)
def test_worker_flush(enabled, monkeypatch, settings, file_store, submit_chat_task):
    settings.BKAI_CHAT_RESOURCE_MANAGER_FACTORY = Mock()
    backend = InMemoryQueueMessageHandler()
    monkeypatch.setattr(chat_tasks.message_handler_factory, "get", lambda: backend)
    monkeypatch.setattr(chat_tasks.agent_settings, "APP_CODE", "demo")
    monkeypatch.setattr(chat_tasks, "send_chat_reply", Mock())
    monkeypatch.setattr(chat_tasks, "send_startup_reply", Mock())
    store = file_store
    score = 0.0
    for i, (stream, legacy) in enumerate([(False, False), (True, False), (True, True)]):
        agent = make_agent(store)
        agent.thread_id = f"popularity-task-{i}"
        agent.checkpointer = BKDjangoSaver(Checkpoint, Write)
        agent.tool_popularity_store = Mock(wraps=store)
        builder = SimpleNamespace(by_session_code=Mock(return_value=agent), session_manager=Mock())
        monkeypatch.setattr(chat_tasks, "AgentBuilder", Mock(return_value=builder))
        spec = ChatExecutionSpec(
            app_code="demo",
            tenant_id="test",
            username="test",
            agent_code="demo",
            session_code=agent.thread_id,
            execute_kwargs={"input": "echo", "stream": stream, "legacy_streaming": legacy},
        )
        submit_chat_task(agent.thread_id, spec.model_dump(mode="json"), time.time() + 30)
        assert Checkpoint.objects.filter(thread_id=agent.thread_id).exists()
        agent.tool_popularity_store.record_usage.assert_called_once_with("demo", {"echo", "a"})
        score = score * store.DECAY + 1
        assert store.get_scores("demo") == dict.fromkeys(("echo", "a"), score)


@pytest.mark.parametrize("mode", ["off", "missing", "read_error", "write_error", "below_threshold"])
def test_optional_store(enabled, monkeypatch, mode):
    store = Mock()
    store.get_scores.return_value = {}
    if mode == "off":
        monkeypatch.setitem(sdk._resolved, "BKAI_TOOL_POPULARITY_ENABLED", False)
    if mode == "below_threshold":
        monkeypatch.setitem(sdk._resolved, "BKAI_TOOL_LAZY_LOADING_THRESHOLD", 100)
    if mode == "read_error":
        store.get_scores.side_effect = OSError()
    if mode == "write_error":
        store.record_usage.side_effect = OSError()
    agent = make_agent(None if mode == "missing" else store)
    assert agent.execute(ExecuteKwargs(stream=False, input="echo"))["choices"][0]["delta"]["content"] == "finished"
    assert ("echo" in agent.chat_model.bound) == (mode == "below_threshold")
    assert store.get_scores.call_count == int(mode in {"read_error", "write_error"})
    assert store.record_usage.call_count == int(mode == "write_error")


def test_dedicated_cache(settings):
    settings.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"},
        "aidev_bkplugin": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "hot-tools-test"},
    }
    store = DjangoToolPopularityStore()
    store.record_usage("first", {"echo", "other"})
    assert store.get_scores("first") == {"echo": 1, "other": 1}
    assert not store.get_scores("second")


# 独立启动 Worker 时跳过无关的插件 URL 注册；数据库和缓存仍走 Django。
urlpatterns = []


@pytest.fixture
def submit_chat_task(settings):
    if not os.environ.get("BKAI_TEST_POPULARITY_WORKER"):
        yield chat_tasks.run_chat_producer
        return

    from celery import Celery
    from celery.contrib.testing.worker import start_worker

    settings.ROOT_URLCONF = __name__
    app = Celery("popularity_test", broker="memory://", backend="cache+memory://", set_as_current=False)
    task = app.tasks[chat_tasks.run_chat_producer.name]
    queue = "popularity_test"
    with app, start_worker(app, pool="solo", perform_ping_check=False, queues=[queue]):
        yield worker_submitter(task, queue)


def worker_submitter(task, queue):
    from celery.signals import task_postrun

    def submit(*args):
        done = threading.Event()
        results = []

        def completed(state, retval, **kwargs):
            results.append((state, retval, threading.get_ident()))
            done.set()

        task_postrun.connect(completed, sender=task, weak=False)
        try:
            task.apply_async(args=args, queue=queue)
            assert done.wait(25), "Celery task did not finish"
            assert results[0][0] == "SUCCESS", results
            assert results[0][2] != threading.get_ident()
        finally:
            task_postrun.disconnect(completed, sender=task)

    return submit
