"""PTC uses ordinary write/execute and retries protocol requests idempotently."""

import hashlib
import shlex
from unittest.mock import MagicMock

import pytest
from requests import ConnectionError, ConnectTimeout, HTTPError, ReadTimeout, Response

from aidev_agent.core.tools.ptc.protocol import PtcError
from aidev_agent.core.tools.ptc.session import PtcSessionManager
from aidev_agent.core.tools.runtime_tools.paas_backend import PaasSandboxBackend, PaasSandboxError
from aidev_agent.core.tools.runtime_tools.provider import RuntimeBackendResolver
from aidev_agent.core.tools.runtime_tools.types import ExecuteResult, RuntimeBackend, WriteResult

FILE_KIT_RUNTIME = "paas_sandbox_file-kit"


@pytest.fixture
def manager(ptc_settings):
    backend = RuntimeBackend()
    backend.write = MagicMock(return_value=WriteResult())
    backend.execute = MagicMock(
        return_value=ExecuteResult(
            output='{"type":"running"}\ndiagnostic',
            stdout='{"type":"running"}',
            stderr="diagnostic",
            exit_code=0,
            truncated=False,
        )
    )
    resolver = RuntimeBackendResolver().register_runtime("ptc", backend)
    return PtcSessionManager(resolver, ptc_settings)


class TestPtcSessionRuntime:
    def test_execute_preserves_command_arguments_and_timeout(self, manager):
        manager._prepare()
        command = ["printf", "%s", "two words", "user's input"]
        manager._execute(command, timeout=7)
        call = manager.backend.execute.call_args
        assert shlex.split(call.args[0])[-len(command) :] == command
        assert call.kwargs["timeout"] == 7

    async def test_missing_digest_never_launches_runner(self, manager):
        manager._prepare()
        manager._runner_digest = None
        with pytest.raises(PtcError) as error:
            await manager.exchange({"execution_id": "exec", "op": "start"})
        assert error.value.code == "EXECUTION_LOST"
        manager.backend.execute.assert_not_called()

    @pytest.mark.parametrize(
        "stdout, expected",
        [
            ("invalid", "TRANSPORT_UNCERTAIN"),
            ('{"transport_error":"INVALID_CURSOR"}', "INVALID_CURSOR"),
            ('{"transport_error":"unknown"}', "PROTOCOL_ERROR"),
        ],
    )
    async def test_exchange_preserves_response_error_classification(self, manager, stdout, expected):
        manager._prepare()
        manager.backend.execute.return_value.stdout = stdout
        with pytest.raises(PtcError) as error:
            await manager.exchange({"execution_id": "exec", "op": "attach"})
        assert error.value.code == expected

    @pytest.mark.parametrize("exit_code, stdout", [(1, "{}"), (0, '{"result":"response exceeding limit"}')])
    async def test_incomplete_responses_are_not_accepted(self, manager, monkeypatch, exit_code, stdout):
        monkeypatch.setattr("aidev_agent.core.tools.ptc.session.MAX_RESPONSE", 16)
        manager._prepare()
        response = manager.backend.execute.return_value
        response.exit_code, response.stdout = exit_code, stdout
        with pytest.raises(PtcError) as error:
            await manager.exchange({"execution_id": "exec", "op": "attach"})
        assert error.value.code == "TRANSPORT_UNCERTAIN"
        assert manager.backend.execute.call_args.kwargs["max_output_size"] == 17

    async def test_shutdown_uses_same_verified_runner_as_exchange(self, manager, request_from_command):
        await manager.exchange({"execution_id": "exec", "op": "start"})
        manager.close()
        start, fence, shutdown, cleanup = [call.args[0] for call in manager.backend.execute.call_args_list]
        digest = hashlib.sha256(manager.backend.write.call_args.args[1].encode()).hexdigest()
        assert manager._runner_digest == digest
        for command in (start, fence, shutdown, cleanup):
            args = shlex.split(command)
            assert args[args.index("python3") + 1 : args.index("python3") + 3] == ["-I", "-c"]
        for command in (start, shutdown):
            args = shlex.split(command)
            assert args[args.index("exchange") - 2 : args.index("exchange")] == [digest, manager.asset]
        assert request_from_command(shutdown)["op"] == "shutdown"
        assert digest not in fence and ".closed" in fence
        assert digest not in cleanup and "unlink" in cleanup

    async def test_lost_deployment_during_shutdown_does_not_restart(self, manager, request_from_command):
        for execution_id in ("first", "second"):
            await manager.exchange({"execution_id": execution_id, "op": "start"})

        def execute(command, **kwargs):
            lost = request_from_command(command).get("op") == "shutdown"
            return MagicMock(exit_code=79 if lost else 0)

        manager.backend.execute.side_effect = execute
        manager.close()
        manager.close()
        manager.backend.write.assert_called_once()
        assert manager.backend.execute.call_count == 4

    async def test_existing_write_execute_and_separate_stdout(self, manager, request_from_command):
        request = {"execution_id": "exec", "op": "start"}
        assert await manager.exchange(request) == {"type": "running"}
        await manager.exchange({**request, "op": "attach"})
        manager.backend.write.assert_called_once()
        assert manager.backend.write.call_args.args[0] == manager.asset
        assert manager.backend.execute.call_count == 2
        assert manager.backend.execute.call_args.kwargs["timeout"] == 30
        assert request_from_command(manager.backend.execute.call_args.args[0])["op"] == "attach"
        assert "config" not in manager.backend.execute.call_args.kwargs

    async def test_missing_deployment_redeploys_under_new_name(self, manager):
        await manager.exchange({"execution_id": "exec", "op": "start"})
        old_asset = manager.asset
        manager.backend.execute.return_value.exit_code = 79
        with pytest.raises(PtcError, match="original PTC Runner"):
            await manager.exchange({"execution_id": "exec", "op": "attach"})
        manager.backend.write.assert_called_once()
        manager.backend.execute.return_value.exit_code = 0
        await manager.exchange({"execution_id": "next", "op": "start"})
        assert manager.backend.write.call_count == 2 and manager.asset != old_asset

    async def test_large_payload_uses_ordinary_write(self, manager):
        request = {"execution_id": "exec", "op": "start", "op_id": "op", "code": "x" * 60000}
        await manager.exchange(request)
        command = manager.backend.execute.call_args.args[0]
        assert "exchange-file" in command and len(command) < 2048
        args = shlex.split(command)
        assert args[args.index("exchange-file") - 2 : args.index("exchange-file")] == [
            manager._runner_digest,
            manager.asset,
        ]
        assert manager.backend.write.call_count == 2
        assert manager.backend.write.call_args.args[1].startswith('{"execution_id"')

    async def test_timed_out_deployment_uses_unique_name_on_retry(self, manager):
        backend = manager._runtime_resolver.resolve_backend("ptc")
        backend.write.side_effect = [PaasSandboxError("lost response", retryable=True), WriteResult()]
        with pytest.raises(PtcError, match="connection was interrupted"):
            await manager.exchange({"execution_id": "exec", "op": "start"})
        manager.backend.execute.assert_not_called()
        await manager.exchange({"execution_id": "exec", "op": "start"})
        paths = [call.args[0] for call in manager.backend.write.call_args_list]
        assert len(set(paths)) == 2

    def test_backend_passes_timeout_to_actual_http_request(self):
        backend = PaasSandboxBackend(client=MagicMock(), snapshot="test", snapshot_entrypoint=[], env_vars={})
        backend.client.exec_command.request.return_value.json.return_value = {"stdout": "{}", "exit_code": 0}
        backend.exec_command("fixed-id", ["python3", "bridge.py"], timeout=30)
        assert backend.client.exec_command.request.call_args.kwargs["timeout"] == 30

    def test_provisioning_requests_have_real_timeouts(self):
        client = MagicMock()
        client.create_sandbox.request.return_value.json.return_value = {"uuid": "id"}
        backend = PaasSandboxBackend(
            client=client, snapshot="test", snapshot_entrypoint=[], env_vars={}, app_code="app", request_timeout=30
        )
        backend.create_sandbox()
        backend.upload_file("id", "/tmp/runner.py", b"code")
        assert client.create_sandbox.request.call_args.kwargs["timeout"] == 30
        assert client.upload_file.request.call_args.kwargs["timeout"] == 30


@pytest.mark.parametrize("timeout_type", [ConnectionError, ReadTimeout])
@pytest.mark.parametrize("operation", ["start", "resume"])
@pytest.mark.parametrize("large", [False, True])
async def test_http_timeout_replays_without_reexecuting_code_or_tool(
    timeout_after_execute, ptc_settings, timeout_type, operation, large
):
    backend, requests = timeout_after_execute(operation, timeout_type)
    resolver = RuntimeBackendResolver().register_runtime(FILE_KIT_RUNTIME, backend)
    resolver.register_alias("ptc", FILE_KIT_RUNTIME)
    manager = PtcSessionManager(resolver, ptc_settings)
    calls = []

    async def invoke(event):
        calls.append(event["call_id"])
        return {"ok": True, "value": {"number": 7, "padding": "x" * (60000 if large else 0)}}

    code = "from agent_tools import call\nresult = call('echo', {})['number']" + ("\n#" + "x" * 60000 if large else "")
    try:
        event = await manager.execute("parent", code, {}, invoke)
    finally:
        manager.close()
    assert event["result"] == 7 and len(calls) == 1
    assert len(requests) == 2 and requests[0] == requests[1]
    assert manager.backend is resolver.resolve_backend(FILE_KIT_RUNTIME)


async def test_ptc_timeout_retry_budget_is_bounded(manager, ptc_settings, request_from_command):
    manager._prepare()
    manager.backend.execute.side_effect = PaasSandboxError("unavailable", retryable=True)
    manager.settings = ptc_settings.model_copy(update={"reconnect_attempts": 2})
    with pytest.raises(PtcError, match="connection was interrupted"):
        await manager.execute("parent", "result = 1", {}, None)
    starts = [
        call
        for call in manager.backend.execute.call_args_list
        if request_from_command(call.args[0]).get("op") == "start"
    ]
    assert len(starts) == 3
    manager.backend.write.assert_called_once()


@pytest.mark.parametrize(
    "error, code, retryable",
    [
        (ConnectTimeout(), "CONNECT_TIMEOUT", False),
        (ReadTimeout(), "TRANSPORT_ERROR", True),
        (ConnectionError(), "TRANSPORT_ERROR", True),
    ],
)
def test_paas_error_owns_manager_classification(error, code, retryable):
    converted = PaasSandboxError.from_error(error, "original detail")
    assert converted.code == code and converted.retryable is retryable
    assert str(converted) == "original detail"


def test_paas_error_preserves_not_found_classification():
    response = Response()
    response.status_code = 404
    error = PaasSandboxError.from_error(HTTPError(response=response), "not found")
    assert error.code == "SANDBOX_NOT_FOUND" and not error.retryable
