import ast
from pathlib import Path

import httpx
import pytest
from aidev_agent_adapter.api.base import Operation
from aidev_agent_adapter.api.bk_aidev import OpenApiGroup, PlatformAPI


def _extract_bk_aidev_operations(bk_aidev_path: Path) -> dict[str, tuple[str, str]]:
    """通过 AST 提取主 SDK bk_aidev.OpenApiGroup 的 (method, path) 声明，避免引入 Django 依赖。"""
    tree = ast.parse(bk_aidev_path.read_text(encoding="utf-8"))
    operations: dict[str, tuple[str, str]] = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != "OpenApiGroup":
            continue
        for stmt in node.body:
            if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
                continue
            if not isinstance(stmt.value, ast.Call):
                continue
            kwargs = {
                kw.arg: kw.value.value
                for kw in stmt.value.keywords
                if kw.arg in {"method", "path"}
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
            }
            if "method" in kwargs and "path" in kwargs:
                operations[stmt.targets[0].id] = (kwargs["method"], kwargs["path"])
    return operations


async def test_agent_info_keeps_path_segments_and_query_parameters_separate(settings):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"result": True, "data": {}})

    client = PlatformAPI(settings, httpx.MockTransport(respond))
    try:
        await client.agent_info("agent/with?delimiter", "draft")
    finally:
        await client.close()

    (request,) = requests
    assert request.method == "GET"
    assert request.url.raw_path.endswith(b"/agents/v1/agents/agent%2Fwith%3Fdelimiter/?version=draft")


async def test_bound_operation_group_supports_direct_operation_calls(settings):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"result": True, "data": {"ok": True}})

    assert PlatformAPI.api is OpenApiGroup
    client = PlatformAPI(settings, httpx.MockTransport(respond))
    try:
        assert client.api.retrieve_agent_info.name == "retrieve_agent_info"
        assert await client.api.retrieve_agent_info({"version": "draft"}, path_params={"agent_code": "demo-app"}) == {
            "ok": True
        }
        assert await client.api.retrieve_resource_v1_skill(
            {"version": "1.0", "agent_version": "draft"}, path_params={"skill_id": 7}
        ) == {"ok": True}
    finally:
        await client.close()

    assert [req.url.path for req in requests] == [
        "/openapi/aidev/agents/v1/agents/demo-app/",
        "/openapi/aidev/resource/v1/agents/skill/7/",
    ]


def test_open_api_group_operations_align_with_bk_aidev():
    bk_aidev_path = Path(__file__).resolve().parents[4] / "agent" / "aidev_agent" / "api" / "bk_aidev.py"
    if not bk_aidev_path.exists():
        pytest.skip("monorepo bk_aidev.py not available in standalone installation")

    bk_aidev_ops = _extract_bk_aidev_operations(bk_aidev_path)
    adapter_ops = {
        name: (value.method, value.path) for name, value in vars(OpenApiGroup).items() if isinstance(value, Operation)
    }
    assert adapter_ops
    for name, expected in adapter_ops.items():
        assert name in bk_aidev_ops, f"{name} missing from aidev_agent.api.bk_aidev.OpenApiGroup"
        assert bk_aidev_ops[name] == expected
