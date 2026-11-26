"""PTC uses ordinary write/execute and retries protocol requests idempotently."""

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
        assert "exchange-file" in command and len(command) < 1024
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
