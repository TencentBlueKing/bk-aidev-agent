# -*- coding: utf-8 -*-
"""标准运维插件核心契约：Session 轮询 + Chat / Flow 编排。"""

import sys
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, patch

import pytest

try:
    import django  # noqa: F401

    _has_django = True
except ImportError:
    _has_django = False

if "pkg_resources" not in sys.modules:
    sys.modules["pkg_resources"] = MagicMock()

_bk_plugin_framework = MagicMock()
_bk_plugin_framework.kit.decorators.inject_user_token = lambda func: func
sys.modules.setdefault("bk_plugin_framework", _bk_plugin_framework)
sys.modules.setdefault("bk_plugin_framework.kit", _bk_plugin_framework.kit)
sys.modules.setdefault("bk_plugin_framework.kit.decorators", _bk_plugin_framework.kit.decorators)

from aidev_agent.enums import (  # noqa: E402
    AgentBuildType,
    AgentCapability,
    AgentType,
    ChannelType,
    ChatContentStatus,
    PromptRole,
    SessionsStatus,
)
from aidev_agent.services.messages_handler import (  # noqa: E402
    GeneratorStreamingHelper,
    InMemoryQueueMessageHandler,
    RetryableHeartbeatTimeoutError,
)
from aidev_agent.services.messages_handler.producer import run_producer_inline  # noqa: E402
from aidev_bkplugin import tasks as background_tasks  # noqa: E402
from aidev_bkplugin.enums import PluginPollTaskState  # noqa: E402
from aidev_bkplugin.services import agent_bkplugin, plugin_execution  # noqa: E402
from aidev_bkplugin.services.agent_session import SessionManager  # noqa: E402
from opentelemetry import context  # noqa: E402


class _FakeApi:
    def __init__(self, contents, status=SessionsStatus.FINISHED.value):
        self._contents = contents
        self._status = status

    def retrieve_chat_session(self, *, path_params, headers):
        return {"data": {"status": self._status}}

    def get_chat_session_contents(self, *, params, headers):
        return {"data": self._contents}


def _patch_poll_client(monkeypatch, contents, status):
    monkeypatch.setattr(SessionManager, "_client", lambda self: type("C", (), {"api": _FakeApi(contents, status)})())


@pytest.mark.parametrize(
    "status,contents,turn_id,expected",
    [
        (SessionsStatus.RUNNING.value, [], "", (PluginPollTaskState.RUNNING, "")),
        (
            SessionsStatus.FINISHED.value,
            [{"role": PromptRole.ASSISTANT.value, "status": ChatContentStatus.COMPLETE.value, "content": "done"}],
            "",
            (PluginPollTaskState.SUCCESS, "done"),
        ),
        (
            SessionsStatus.FINISHED.value,
            [
                {
                    "role": PromptRole.AI.value,
                    "status": ChatContentStatus.SUCCESS.value,
                    "content": "old",
                    "property": {"turn_id": "t-old"},
                },
                {
                    "role": PromptRole.AI.value,
                    "status": ChatContentStatus.SUCCESS.value,
                    "content": "hit",
                    "property": {"turn_id": "t-now"},
                },
                {
                    "role": PromptRole.AI.value,
                    "status": ChatContentStatus.SUCCESS.value,
                    "content": "other",
                    "property": {"turn_id": "t-x"},
                },
            ],
            "t-now",
            (PluginPollTaskState.SUCCESS, "hit"),
        ),
        (
            SessionsStatus.FINISHED.value,
            [{"role": PromptRole.USER.value, "status": ChatContentStatus.COMPLETE.value, "content": "hi"}],
            "",
            (PluginPollTaskState.SUCCESS, ""),
        ),
    ],
)
def test_poll_task_state(status, contents, turn_id, expected, monkeypatch):
    _patch_poll_client(monkeypatch, contents, status)
    assert SessionManager("alice").poll_task_state("sc", turn_id=turn_id) == expected


def test_prepare_session_turn_uses_user_content_turn_id(monkeypatch):
    sm = SessionManager("alice")
    seen_channel_types: list[str] = []

    def _get_or_create(_thread_id, channel_type):
        seen_channel_types.append(channel_type)
        return "sc-1"

    monkeypatch.setattr(sm, "get_or_create_by_thread_id", _get_or_create)
    saved: list[tuple[str, str]] = []

    def _save(session_code, role, content, **kw):
        saved.append((role, kw.get("turn_id", "")))
        return {"property": {"turn_id": kw.get("turn_id") or "generated-turn"}}

    monkeypatch.setattr(sm, "save_content", _save)

    assert sm.prepare_session_turn("thread-a", input_text="q") == ("sc-1", "generated-turn")
    assert seen_channel_types == [ChannelType.POPUP.value]
    assert saved == [(PromptRole.USER.value, "")]


@pytest.mark.skipif(not _has_django, reason="Django and plugin env required")
class TestBkpluginExecution:
    @pytest.mark.django_db
    @pytest.mark.parametrize("agent_type", [AgentType.FLOW, AgentType.CHAT])
    @pytest.mark.parametrize("preview_trace_id", ["", "trace-1"])
    def test_dispatch_async_returns_storage(self, agent_type, preview_trace_id):
        from aidev_bkplugin.services.agent_bkplugin import build_bkplugin_runner

        with (
            patch("aidev_bkplugin.services.agent_bkplugin.AgentConfigFetcher.get_info") as mock_info,
            patch("aidev_bkplugin.services.agent_bkplugin.SessionManager") as mock_sm_cls,
        ):
            mock_info.return_value = {"agent_type": agent_type.value, "prompt_setting": {"content": []}}
            mock_sm = mock_sm_cls.return_value
            mock_sm.prepare_session_turn.return_value = ("sess-1", "turn-1")
            task = MagicMock()
            agent = build_bkplugin_runner(
                chat_history=[],
                execute_kwargs={"session_code": "thread-1"},
                input_text="hi",
                username="alice",
                preview_trace_id=preview_trace_id,
            )
            with patch("aidev_bkplugin.services.agent_bkplugin.run_bkplugin_background_agent_task", task):
                storage = agent.dispatch_async()

        mock_sm.prepare_session_turn.assert_called_once_with(
            "thread-1",
            input_text="hi",
            turn_id=ANY,
            channel_type=ChannelType.BKPLUGIN.value,
        )
        assert storage["turn_id"] and storage["agent_type"] == agent_type.value
        task.delay.assert_called_once()
        execute_payload = task.delay.call_args.kwargs["execute_payload"]
        assert execute_payload["turn_id"] == "turn-1"
        assert execute_payload["stream"] is True
        if agent_type is AgentType.CHAT:
            assert storage["plugin_execution_id"] == (preview_trace_id or execute_payload["_plugin_execution_id"])
        else:
            assert "plugin_execution_id" not in storage
        if preview_trace_id and agent_type is AgentType.CHAT:
            assert execute_payload["_preview_trace_id"] == preview_trace_id
            assert storage["output_stream_enabled"] is True
        else:
            assert "_preview_trace_id" not in execute_payload
            assert "output_stream_enabled" not in storage

    @staticmethod
    def _chat_agent(event_handler, resources, reply):
        from ag_ui.core import CustomEvent, EventType
        from aidev_agent.core.ag_ui.types import SessionPersistenceEventNames

        def generate():
            event_handler(
                CustomEvent(
                    type=EventType.CUSTOM,
                    name=SessionPersistenceEventNames.ChatModelEnd.value,
                    value={
                        "message_id": reply,
                        "reasoning_content": reply,
                        "content": reply,
                        "tool_calls": [],
                        "deferred_tool_calls": [],
                    },
                )
            )
            yield 'data: {"type":"RUN_FINISHED"}'

        def execute(ek):
            handler = agent_bkplugin.message_handler_factory.get()
            helper = GeneratorStreamingHelper(handler, thread_id=ek.session_code, resource_manager=resources)
            return helper.stream(generate(), on_complete=event_handler.set_streaming_finished, expected_run_id=reply)

        return MagicMock(event_handler=event_handler, execute=execute)

    @pytest.fixture
    def chat_history(self, mocker):
        mocker.patch.object(agent_bkplugin.OutputStreamObserver, "_enqueue")
        factory = mocker.patch.object(agent_bkplugin, "message_handler_factory", MagicMock())
        factory.get.return_value = InMemoryQueueMessageHandler()
        contents = []
        client = MagicMock()

        def create(*, json, headers):
            contents.append(json)
            return {"data": {"id": len(contents), **json}}

        client.api.create_chat_session_content.side_effect = create
        client.api.get_chat_session_contents.return_value = {"data": contents}
        client.api.retrieve_chat_session.side_effect = AssertionError("execution must not read the session status")
        mocker.patch.object(SessionManager, "_client", return_value=client)
        mocker.patch.object(SessionManager, "get_or_create_by_thread_id", return_value="session")
        mocker.patch.object(agent_bkplugin.AgentHelper, "get_client", return_value=client)
        mocker.patch.object(agent_bkplugin.AgentHelper, "get_checkpointer")
        mocker.patch.object(agent_bkplugin.AgentConfigFetcher, "get_role_info", return_value=[])
        replies = iter(("A", "B"))
        mocker.patch.object(
            agent_bkplugin.AgentInstanceFactory,
            "build_agent",
            side_effect=lambda **kw: self._chat_agent(kw["event_handler"], kw["resource_manager"], next(replies)),
        )
        task = agent_bkplugin.run_bkplugin_background_agent_task
        mocker.patch.object(task, "delay", side_effect=lambda **kw: task.run(**deepcopy(kw)))
        return contents

    @pytest.mark.django_db
    @pytest.mark.parametrize("explicit_turn", [False, True])
    @pytest.mark.parametrize("first_trace,second_trace", [("first", ""), ("", "second"), ("first", "second")])
    def test_chat_isolates_same_turn(self, chat_history, explicit_turn, first_trace, second_trace):
        from aidev_bkplugin.services.execution_preview import get_turn_reasoning_messages

        first = agent_bkplugin.BkpluginChat(
            chat_history=[],
            execute_kwargs={"session_code": "session", "turn_id": "shared" if explicit_turn else ""},
            input_text="question",
            preview_trace_id=first_trace,
        ).dispatch_async()
        turn = first["turn_id"]
        assert turn and (not explicit_turn or turn == "shared")
        second = agent_bkplugin.BkpluginChat(
            chat_history=[{"role": "user", "content": "question"}],
            execute_kwargs={"session_code": "session", "turn_id": turn if explicit_turn else ""},
            preview_trace_id=second_trace,
        ).dispatch_async()

        assert second["turn_id"] == turn
        assert [row["role"] for row in chat_history] == ["user", "reasoning", "assistant", "reasoning", "assistant"]
        assert all(row["property"]["turn_id"] == turn for row in chat_history)
        assert "extra" not in chat_history[0]["property"]
        for record, preview, text in [(first, first_trace, "A"), (second, second_trace, "B")]:
            assert bool(record.get("output_stream_enabled")) == bool(preview)
            assert agent_bkplugin.poll_bkplugin_agent(record) == (PluginPollTaskState.SUCCESS, text, AgentType.CHAT)
            if preview:
                assert [m["content"] for m in get_turn_reasoning_messages(chat_history, turn, preview)] == [[text]]

    @staticmethod
    def _dispatch(trace_id, preview=True, **kwargs):
        return agent_bkplugin.build_bkplugin_runner_from_plugin(
            SimpleNamespace(input="question", execute_kwargs={"turn_id": "shared", **kwargs}),
            SimpleNamespace(trace_id=trace_id, data=SimpleNamespace(executor="alice")),
            preview_trace_id=trace_id if preview else "",
        ).dispatch_async()

    @pytest.fixture
    def dispatch(self, mocker, chat_history):
        mocker.patch.object(agent_bkplugin, "resolve_executor_username", return_value="alice")
        mocker.patch.object(agent_bkplugin.AgentConfigFetcher, "get_info", return_value={"agent_type": "chat"})
        return self._dispatch

    @pytest.mark.django_db
    @pytest.mark.parametrize("turn_id", ["shared", "other"])
    @pytest.mark.parametrize("failed_first", [True, False])
    def test_worker_failure_does_not_override_other_execution(self, dispatch, failed_first, turn_id):
        def fail():
            with patch.object(agent_bkplugin.BkpluginChat, "invoke_agent", side_effect=RuntimeError("worker error")):
                return dispatch("failed", turn_id=turn_id)

        if failed_first:
            failed = fail()
        completed = dispatch("completed", preview=False)
        if not failed_first:
            failed = fail()
        assert completed["plugin_execution_id"] == "completed"
        state, detail, _ = agent_bkplugin.poll_bkplugin_agent(failed)
        assert state == PluginPollTaskState.FAILED and "worker error" in detail
        assert agent_bkplugin.poll_bkplugin_agent(completed)[:2] == (PluginPollTaskState.SUCCESS, "A")
        assert SessionManager._client().api.update_chat_session.call_count == 2

    @pytest.mark.django_db
    def test_legacy_stream_and_preview_keep_their_own_output(self, dispatch):
        preview = dispatch("preview")
        build = agent_bkplugin.AgentInstanceFactory.build_agent

        def legacy(event_handler, **kwargs):
            return MagicMock(
                event_handler=event_handler, execute=lambda _: iter(['data: {"event":"text","content":"legacy"}'])
            )

        build.side_effect = legacy
        ordinary = dispatch("ordinary", preview=False, legacy_streaming=True)
        assert agent_bkplugin.poll_bkplugin_agent(ordinary)[:2] == (PluginPollTaskState.SUCCESS, "legacy")
        assert agent_bkplugin.poll_bkplugin_agent(preview)[:2] == (PluginPollTaskState.SUCCESS, "A")

    @pytest.mark.django_db
    def test_queued_and_running_do_not_inherit_previous_result(self, dispatch):
        done = dispatch("previous")
        client = SessionManager._client().api
        client.get_chat_session_contents.reset_mock()
        with patch.object(agent_bkplugin.run_bkplugin_background_agent_task, "delay"):
            current = dispatch("current")
        assert agent_bkplugin.poll_bkplugin_agent(current)[:2] == (PluginPollTaskState.RUNNING, "")
        assert plugin_execution.start_execution("current")
        assert agent_bkplugin.poll_bkplugin_agent(current)[:2] == (PluginPollTaskState.RUNNING, "")
        client.get_chat_session_contents.assert_not_called()
        assert agent_bkplugin.poll_bkplugin_agent(done)[:2] == (PluginPollTaskState.SUCCESS, "A")
        agent_bkplugin.record_plugin_poll_failure(done, "poll timeout")
        assert client.update_chat_session.call_count == 2
        assert agent_bkplugin.poll_bkplugin_agent(current)[0] == PluginPollTaskState.RUNNING

    @pytest.mark.django_db(transaction=True)
    def test_competing_worker_fails_before_agent_setup(self, dispatch):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        from django.db import connections

        entered, release = Event(), Event()
        build = agent_bkplugin.AgentInstanceFactory.build_agent
        original = build.side_effect

        def blocked_build(**kwargs):
            entered.set()
            assert release.wait(10)
            return original(**kwargs)

        def run():
            try:
                return dispatch("first")
            finally:
                connections.close_all()

        build.side_effect = blocked_build
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(run)
            try:
                assert entered.wait(10)
                blocked = dispatch("blocked", preview=False)
                assert agent_bkplugin.poll_bkplugin_agent(blocked)[0] == PluginPollTaskState.FAILED
                build.assert_called_once()
                SessionManager._client().api.update_chat_session.assert_not_called()
            finally:
                release.set()
        assert agent_bkplugin.poll_bkplugin_agent(first.result())[:2] == (PluginPollTaskState.SUCCESS, "A")

    @pytest.mark.django_db
    @pytest.mark.parametrize("cancel", [True, False])
    def test_sdk_error_is_not_overwritten_by_next_success(self, dispatch, cancel):
        from ag_ui.core import EventType, RunErrorEvent
        from aidev_agent.utils.event import RunId

        message = RunId.CANCELLED_MESSAGE if cancel else "model failed"
        build = agent_bkplugin.AgentInstanceFactory.build_agent
        original = build.side_effect

        def fail(event_handler, **kwargs):
            def execute(ek):
                event_handler(RunErrorEvent(type=EventType.RUN_ERROR, message=message))
                event_handler.set_streaming_finished()
                return iter(())

            return MagicMock(event_handler=event_handler, execute=execute)

        build.side_effect = fail
        failed = dispatch("error")
        build.side_effect = original
        success = dispatch("success", preview=False)
        expected = SessionsStatus.CANCELLED if cancel else SessionsStatus.FAILED
        assert plugin_execution.execution_status("error")[0] == expected.value
        assert agent_bkplugin.poll_bkplugin_agent(failed)[0] == PluginPollTaskState.FAILED
        assert agent_bkplugin.poll_bkplugin_agent(success)[:2] == (PluginPollTaskState.SUCCESS, "A")

    @pytest.mark.django_db
    def test_dispatch_error_does_not_change_session(self, dispatch):
        task = agent_bkplugin.run_bkplugin_background_agent_task
        with patch.object(task, "delay", side_effect=RuntimeError("queue")), pytest.raises(RuntimeError, match="queue"):
            dispatch("failed")
        assert plugin_execution.execution_status("failed") == (SessionsStatus.FAILED.value, "queue")
        SessionManager._client().api.update_chat_session.assert_not_called()

    @pytest.mark.django_db
    @pytest.mark.parametrize("running", [True, False])
    def test_expired_execution_cannot_restart_or_override_timeout(self, dispatch, running, settings):
        with patch.object(agent_bkplugin.run_bkplugin_background_agent_task, "delay"):
            record = dispatch("delayed")
        if running:
            assert plugin_execution.start_execution("delayed")
        settings.BKAI_CHAT_WAIT_TIMEOUT = settings.BKAI_CHAT_QUEUE_TIMEOUT = 0
        assert not plugin_execution.start_execution("delayed")
        state, detail, _ = agent_bkplugin.poll_bkplugin_agent(record)
        assert state == PluginPollTaskState.FAILED and "超时" in detail
        plugin_execution.finish_execution("delayed", SessionsStatus.FINISHED.value)
        assert agent_bkplugin.poll_bkplugin_agent(record)[0] == PluginPollTaskState.FAILED

    @pytest.mark.django_db
    def test_duplicate_delivery_cannot_run_twice(self, dispatch):
        first = dispatch("first")
        task = agent_bkplugin.run_bkplugin_background_agent_task
        task.run(**task.delay.call_args.kwargs)
        agent_bkplugin.AgentInstanceFactory.build_agent.assert_called_once()
        assert agent_bkplugin.poll_bkplugin_agent(first)[:2] == (PluginPollTaskState.SUCCESS, "A")

    @pytest.mark.django_db(transaction=True)
    def test_duplicate_dispatch_does_not_create_another_turn(self, dispatch, chat_history):
        first = dispatch("first")
        with pytest.raises(RuntimeError, match="重复投递"):
            dispatch("first")
        assert [row["role"] for row in chat_history] == ["user", "reasoning", "assistant"]
        assert agent_bkplugin.poll_bkplugin_agent(first)[:2] == (PluginPollTaskState.SUCCESS, "A")

    @pytest.mark.django_db
    @pytest.mark.parametrize("trace_id,resume", [("", None), ("trace", [{"interruptId": "interrupt-1"}])])
    def test_chat_without_preview_keeps_turn(self, mocker, trace_id, resume):
        mocker.patch.object(SessionManager, "get_or_create_by_thread_id", return_value="session")
        mocker.patch.object(agent_bkplugin.BkpluginChat, "_build_chat_context", return_value=[])
        mocker.patch.object(agent_bkplugin, "run_bkplugin_background_agent_task")
        runner = agent_bkplugin.BkpluginChat(
            chat_history=[], execute_kwargs={"turn_id": "existing", "resume": resume}, preview_trace_id=trace_id
        )
        storage = runner.dispatch_async()
        assert storage["turn_id"] == "existing"
        assert "output_stream_enabled" not in storage

    def test_enqueue_background_uses_delay(self):
        from aidev_bkplugin.services.agent_bkplugin import BkpluginChat

        task = MagicMock()
        agent = BkpluginChat(
            chat_history=[],
            execute_kwargs={},
            username="alice",
        )
        with patch("aidev_bkplugin.services.agent_bkplugin.run_bkplugin_background_agent_task", task):
            storage = agent._enqueue_background(
                "sess-1",
                "turn-1",
                {"turn_id": "turn-1"},
                chat_context=[{"role": "user", "content": "hi"}],
            )

        task.delay.assert_called_once_with(
            session_code="sess-1",
            execute_payload={"turn_id": "turn-1", "stream": True},
            username="alice",
            agent_type_value=AgentType.CHAT.value,
            chat_context=[{"role": "user", "content": "hi"}],
            trace_context=ANY,
        )
        assert storage == {
            "session_code": "sess-1",
            "turn_id": "turn-1",
            "plugin_username": "alice",
            "agent_type": AgentType.CHAT.value,
        }

    @pytest.mark.parametrize("resume", [[], [{"interruptId": "interrupt-1", "data": {"answer": "yes"}}]])
    def test_serial_chat_execute(self, resume):
        with (
            patch("aidev_bkplugin.services.agent_bkplugin.AgentConfigFetcher.get_info") as mock_info,
            patch("aidev_bkplugin.services.agent_bkplugin.SessionManager") as mock_sm_cls,
            patch("aidev_bkplugin.services.agent_bkplugin.build_chat_agent_for_session") as mock_build,
        ):
            mock_info.return_value = {"agent_type": AgentType.CHAT.value, "prompt_setting": {"content": []}}
            mock_sm = mock_sm_cls.return_value
            mock_sm.prepare_session_turn.return_value = ("sess-chat", "turn-chat")
            mock_agent = MagicMock(execute=MagicMock(return_value={"choices": [{"delta": {"content": "ok"}}]}))
            mock_build.return_value = mock_agent
            agent = agent_bkplugin.build_bkplugin_runner(
                chat_history=[{"role": "user", "content": "prev"}],
                execute_kwargs={"session_code": "thread-1", "resume": resume},
                input_text="hi",
                username="alice",
            )
            result = agent.execute()

        assert mock_build.call_args.kwargs["resume"] is bool(resume)
        assert result == "ok"
        assert agent.session_code == "sess-chat"
        assert [x["content"] for x in mock_build.call_args.kwargs["chat_context"]] == ["prev", "hi"]
        assert mock_build.call_args.kwargs["turn_id"] == "turn-chat"
        mock_sm.save_ai_response.assert_called_once_with(
            "sess-chat", {"choices": [{"delta": {"content": "ok"}}]}, turn_id=ANY
        )

    def test_build_chat_context_prepends_role_prompts(self, monkeypatch):
        from aidev_agent.pydantic_models import ChatPrompt
        from aidev_bkplugin.services.agent_bkplugin import BkpluginChat

        role_prompts = [ChatPrompt(role="system", content="role-x")]
        fake_fetcher = MagicMock()
        fake_fetcher.get_role_info.return_value = role_prompts
        monkeypatch.setattr("aidev_bkplugin.services.agent_bkplugin.AgentConfigFetcher", fake_fetcher)

        chat = BkpluginChat(
            chat_history=[{"role": "user", "content": "hi"}],
            execute_kwargs={},
            username="alice",
        )
        context = chat._build_chat_context()

        assert [item["role"] for item in context] == ["system", "user"]
        assert context[0]["content"] == "role-x"

    def test_serial_flow_execute(self):
        from aidev_bkplugin.enums import PluginPollTaskState
        from aidev_bkplugin.services.agent_bkplugin import BkpluginFlow, build_bkplugin_runner

        with (
            patch("aidev_bkplugin.services.agent_bkplugin.AgentConfigFetcher.get_info") as mock_info,
            patch.object(BkpluginFlow, "invoke_agent") as mock_invoke_agent,
            patch("aidev_bkplugin.services.agent_bkplugin.SessionManager") as mock_sm_cls,
        ):
            mock_info.return_value = {"agent_type": AgentType.FLOW.value}
            mock_sm = mock_sm_cls.return_value
            mock_sm.prepare_session_turn.return_value = ("sess-flow", "turn-flow")
            mock_sm.poll_task_state.return_value = (PluginPollTaskState.SUCCESS, "flow out")
            agent = build_bkplugin_runner(
                chat_history=[],
                execute_kwargs={"session_code": "thread-1"},
                input_text="hi",
                username="alice",
            )
            result = agent.execute()

        mock_sm.poll_task_state.assert_called_once_with("sess-flow", turn_id=ANY)
        assert mock_invoke_agent.call_args.args[1]["turn_id"] == "turn-flow"
        assert result == "flow out" and agent.session_code == "sess-flow"

    def test_build_runner_from_plugin_uses_duck_typed_inputs(self):
        from aidev_bkplugin.services.agent_bkplugin import build_bkplugin_runner_from_plugin

        inputs = MagicMock(
            execute_kwargs={"session_code": "thread-x"},
            session_code="thread-x",
            chat_history=[{"role": "user", "content": "prev"}],
            input="hi",
            context=[{"k": "v"}],
        )
        ctx = MagicMock(data=MagicMock(executor="alice"))

        with (
            patch("aidev_bkplugin.services.agent_bkplugin.AgentConfigFetcher.get_info") as mock_info,
            patch("aidev_bkplugin.services.agent_bkplugin.resolve_executor_username") as mock_resolve,
        ):
            mock_info.return_value = {"agent_type": AgentType.CHAT.value, "prompt_setting": {"content": []}}
            mock_resolve.return_value = "alice"
            runner = build_bkplugin_runner_from_plugin(inputs, ctx)

        assert runner.username == "alice"
        assert runner.input_text == "hi"
        assert runner.execute_kwargs["session_code"] == "thread-x"
        assert runner.execute_kwargs["mode"] == "dontInterrupt"
        assert runner._parsed_ek.mode == "dontInterrupt"
        assert runner.plugin_context == [{"k": "v"}]
        mock_resolve.assert_called_once_with("alice")

    def test_plugin_runner_keeps_explicit_mode(self):
        from aidev_bkplugin.services.agent_bkplugin import BkpluginChat

        agent = BkpluginChat(chat_history=[], execute_kwargs={"mode": "default"}, username="alice")
        assert agent.execute_kwargs["mode"] == "default"
        assert agent._parsed_ek.mode == "default"

    def test_run_worker_skips_save_stream_failure_when_session_finished(self, monkeypatch):
        """心跳超时误报：producer 实际已完成（session=FINISHED），不应覆盖为 FAILED。"""
        from aidev_bkplugin.services.agent_bkplugin import BkpluginChat

        agent = BkpluginChat(chat_history=[], execute_kwargs={}, username="alice")
        monkeypatch.setattr(agent, "invoke_agent", MagicMock(side_effect=RuntimeError("生产者心跳超时")))
        mock_sm = MagicMock()
        mock_sm.retrieve_session.return_value = {"status": SessionsStatus.FINISHED.value}
        monkeypatch.setattr(agent_bkplugin, "SessionManager", MagicMock(return_value=mock_sm))

        agent.run_worker("sess-1", {"turn_id": "t1"})

        mock_sm.retrieve_session.assert_called_once_with("sess-1")
        mock_sm.save_stream_failure.assert_not_called()

    def test_run_worker_calls_save_stream_failure_when_session_running(self, monkeypatch):
        """producer 真崩溃：session 仍 RUNNING 时应写失败。"""
        from aidev_bkplugin.services.agent_bkplugin import BkpluginChat

        agent = BkpluginChat(chat_history=[], execute_kwargs={}, username="alice")
        monkeypatch.setattr(agent, "invoke_agent", MagicMock(side_effect=RuntimeError("producer crashed")))
        mock_sm = MagicMock()
        mock_sm.retrieve_session.return_value = {"status": SessionsStatus.RUNNING.value}
        monkeypatch.setattr(agent_bkplugin, "SessionManager", MagicMock(return_value=mock_sm))

        agent.run_worker("sess-1", {"turn_id": "t1"})

        mock_sm.save_stream_failure.assert_called_once_with("sess-1", ANY, turn_id="t1")

    def test_run_worker_skips_session_update_for_retryable_heartbeat_timeout(self, monkeypatch):
        """消费者心跳超时可重试，不应更新 session 终态。"""
        from aidev_bkplugin.services.agent_bkplugin import BkpluginChat

        agent = BkpluginChat(chat_history=[], execute_kwargs={}, username="alice")
        monkeypatch.setattr(
            agent,
            "invoke_agent",
            MagicMock(side_effect=RetryableHeartbeatTimeoutError("生产者心跳超时")),
        )
        manager_factory = MagicMock()
        monkeypatch.setattr("aidev_bkplugin.services.agent_bkplugin.SessionManager", manager_factory)

        agent.run_worker("sess-1", {"turn_id": "t1"})

        manager_factory.assert_not_called()

    def test_execute_skips_session_update_for_retryable_heartbeat_timeout(self, monkeypatch):
        """同步消费遇到可重试心跳超时，也不应覆盖 session 状态。"""
        from aidev_bkplugin.services.agent_bkplugin import BkpluginChat

        agent = BkpluginChat(chat_history=[], execute_kwargs={"session_code": "sess-1"}, username="alice")
        monkeypatch.setattr(
            agent,
            "_do_execute",
            MagicMock(side_effect=RetryableHeartbeatTimeoutError("生产者心跳超时")),
        )
        manager_factory = MagicMock()
        monkeypatch.setattr("aidev_bkplugin.services.agent_bkplugin.SessionManager", manager_factory)

        with pytest.raises(RetryableHeartbeatTimeoutError):
            agent.execute()

        manager_factory.assert_not_called()


@pytest.mark.parametrize("agent_type", [AgentType.CHAT, AgentType.FLOW])
def test_worker_injects_inline_resources_and_restores_execution(agent_type, monkeypatch):
    runner = agent_bkplugin.build_bkplugin_runner(execute_kwargs={}, agent_type=agent_type)
    build = MagicMock()
    monkeypatch.setattr(agent_bkplugin, "build_chat_agent_for_session", build)
    monkeypatch.setattr(agent_bkplugin.AgentInstanceFactory, "build_agent", build)
    monkeypatch.setattr(agent_bkplugin.AgentExecutor, "run_agent_to_completion", MagicMock())
    monkeypatch.setattr(agent_bkplugin, "SessionManager", MagicMock())
    monkeypatch.setattr(agent_bkplugin, "AGUISessionWriter", MagicMock())
    monkeypatch.setattr(agent_bkplugin.AgentHelper, "get_client", MagicMock())
    runner.run_worker("session", {"stream": True, "turn_id": "turn"})
    resource_key = "resource_manager" if agent_type == AgentType.CHAT else "flow_resource_manager"
    manager = build.call_args.kwargs[resource_key]
    if agent_type == AgentType.CHAT:
        assert manager.get_producer_runner().publish_to_queue is False
    else:
        assert manager.get_producer_runner() is run_producer_inline
    assert "producer_runner" not in build.call_args.kwargs
    assert runner._worker_execution is False


def test_background_task_restores_trace_on_build_failure(monkeypatch):
    before = context.get_current()
    monkeypatch.setattr(agent_bkplugin, "build_bkplugin_runner", MagicMock(side_effect=RuntimeError("build failed")))
    with pytest.raises(RuntimeError, match="build failed"):
        background_tasks.run_bkplugin_background_agent_task.run(
            "session",
            {},
            "user",
            AgentType.CHAT.value,
            trace_context={"traceparent": "00-00000000000000000000000000000001-0000000000000002-01"},
        )
    assert context.get_current() == before


def test_background_task_keeps_agent_queue():
    assert background_tasks.run_bkplugin_background_agent_task.queue == "bkai_agent_task"


@pytest.mark.parametrize("resume", [False, True])
def test_chat_build_reuses_explicit_resource_manager(monkeypatch, resume):
    manager = MagicMock()
    build = MagicMock()
    monkeypatch.setattr(agent_bkplugin.AgentInstanceFactory, "build_agent", build)
    monkeypatch.setattr(agent_bkplugin.AgentHelper, "get_client", MagicMock())
    monkeypatch.setattr(agent_bkplugin.AgentHelper, "get_checkpointer", MagicMock())
    agent_bkplugin.build_chat_agent_for_session(
        session_code="session",
        chat_context=[],
        username="user",
        resource_manager=manager,
        resume=resume,
    )
    assert build.call_args.kwargs["build_type"] == (AgentBuildType.SESSION if resume else AgentBuildType.DIRECT)
    assert build.call_args.kwargs["session_context_data"] == (None if resume else [])
    assert build.call_args.kwargs["resource_manager"] is manager
    assert "producer_runner" not in build.call_args.kwargs


@pytest.mark.parametrize("resource_class", [agent_bkplugin.AgentResourceManager, agent_bkplugin.PluginResourceManager])
def test_worker_resources_are_task_local(resource_class):
    original = resource_class(username="first", tenant_id="tenant-first")
    first = agent_bkplugin.ProducerResourceManager(original)
    second = agent_bkplugin.ProducerResourceManager(resource_class(username="second", tenant_id="tenant-second"))
    assert (first.username, first.tenant_id) == ("first", "tenant-first")
    assert (second.username, second.tenant_id) == ("second", "tenant-second")
    assert first.get_producer_runner() is run_producer_inline
    assert original.get_producer_runner() is None
    assert first.get_client == original.get_client


def test_worker_keeps_custom_default_resources(monkeypatch):
    custom = MagicMock(spec=agent_bkplugin.ResourceManagerProtocol)
    monkeypatch.setattr(agent_bkplugin, "resource_manager_factory", lambda: custom)
    build = MagicMock()
    monkeypatch.setattr(agent_bkplugin, "build_chat_agent_for_session", build)
    monkeypatch.setattr(agent_bkplugin.AgentExecutor, "run_agent_to_completion", MagicMock())
    monkeypatch.setattr(agent_bkplugin, "SessionManager", MagicMock())
    runner = agent_bkplugin.build_bkplugin_runner(execute_kwargs={}, agent_type=AgentType.CHAT)
    runner.run_worker("session", {"stream": True, "turn_id": "turn"})
    manager = build.call_args.kwargs["resource_manager"]
    assert manager.get_client is custom.get_client
    assert manager.get_producer_runner().publish_to_queue is False
    assert not hasattr(custom, "get_producer_runner")


@pytest.mark.parametrize("resume", [[], [{"interruptId": "interrupt-1", "data": {"answer": "yes"}}]])
def test_worker_chat_selects_resume_history(monkeypatch, resume):
    build = MagicMock()
    monkeypatch.setattr(agent_bkplugin, "build_chat_agent_for_session", build)
    monkeypatch.setattr(agent_bkplugin.AgentExecutor, "run_agent_to_completion", MagicMock())
    monkeypatch.setattr(agent_bkplugin, "SessionManager", MagicMock())
    runner = agent_bkplugin.BkpluginChat(chat_history=[], execute_kwargs={}, username="alice")
    runner.run_worker("session", {"stream": True, "resume": resume})
    assert build.call_args.kwargs["resume"] is bool(resume)
    producer = build.call_args.kwargs["resource_manager"].get_producer_runner()
    if resume:
        assert producer is run_producer_inline
    else:
        assert producer.publish_to_queue is False


def test_bkplugin_chat_disables_ask_user_question_capability(monkeypatch):
    build = MagicMock()
    monkeypatch.setattr(agent_bkplugin, "build_chat_agent_for_session", build)
    monkeypatch.setattr(agent_bkplugin.AgentExecutor, "run_agent_to_completion", MagicMock())
    monkeypatch.setattr(agent_bkplugin, "SessionManager", MagicMock())
    monkeypatch.setattr(
        agent_bkplugin.BkpluginChat,
        "_prepare_execution_context",
        lambda self: (
            "session-1",
            "turn-1",
            agent_bkplugin.build_execute_kwargs({"mode": "default"}, "alice"),
            MagicMock(),
        ),
    )
    monkeypatch.setattr(agent_bkplugin.BkpluginChat, "_build_chat_context", lambda self: [])
    executor_instance = MagicMock()
    executor_instance.execute_with_save.return_value = "ok"
    monkeypatch.setattr(agent_bkplugin, "AgentExecutor", MagicMock(return_value=executor_instance))
    monkeypatch.setattr(agent_bkplugin.AgentExecutor, "run_agent_to_completion", MagicMock())

    runner = agent_bkplugin.BkpluginChat(chat_history=[], execute_kwargs={"mode": "default"}, username="alice")
    assert runner._do_execute() == "ok"
    assert build.call_args.kwargs["disabled_capabilities"] == (AgentCapability.ASK_USER_QUESTION,)

    build.reset_mock()
    runner.run_worker("session-1", {"stream": True, "mode": "default"})
    assert build.call_args.kwargs["disabled_capabilities"] == (AgentCapability.ASK_USER_QUESTION,)


def test_build_chat_agent_for_session_forwards_disabled_capabilities(monkeypatch):
    build = MagicMock()
    monkeypatch.setattr(agent_bkplugin.AgentInstanceFactory, "build_agent", build)
    monkeypatch.setattr(agent_bkplugin.AgentHelper, "get_client", MagicMock())
    monkeypatch.setattr(agent_bkplugin.AgentHelper, "get_checkpointer", MagicMock())
    agent_bkplugin.build_chat_agent_for_session(
        session_code="session",
        chat_context=[],
        username="user",
        resource_manager=MagicMock(),
        disabled_capabilities=(AgentCapability.ASK_USER_QUESTION,),
    )
    assert build.call_args.kwargs["disabled_capabilities"] == (AgentCapability.ASK_USER_QUESTION,)
