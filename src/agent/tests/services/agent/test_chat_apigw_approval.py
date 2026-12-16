# -*- coding: utf-8 -*-
"""APIGW 来源工具在 SDK 侧的审批绑定规范化、精确匹配与碰撞隔离测试。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from aidev_agent.services.agent.chat import ChatAgentBuilder


def _make_builder(*, approval_settings: dict, resources: list[dict] | None = None) -> ChatAgentBuilder:
    ctx = MagicMock()
    ctx.agent_config.approval_settings = approval_settings
    ctx.agent_config.resources = resources or []
    return ChatAgentBuilder(ctx)


def test_build_resource_id_map_skips_zero_placeholder_id():
    """APIGW 来源工具在 resources 中下发 id=0，不得写入 (tool, 0) 映射。"""
    id_map = ChatAgentBuilder._build_resource_id_map(
        [
            {"type": "tool", "id": 0, "code": "apigw__bk-cmdb__search_host"},
            {"type": "tool", "id": 0, "code": "apigw__bk-job__exec_script"},
            {"type": "tool", "id": 12, "code": "platform_weather"},
            {"type": "mcp", "id": 7, "code": "demo-mcp"},
        ]
    )
    assert ("tool", 0) not in id_map
    assert id_map == {("tool", 12): "platform_weather", ("mcp", 7): "demo-mcp"}


def test_normalize_apigw_tool_approval_binding():
    """APIGW 绑定不含 tool_id，应解析出 tool_code / apigw_name / 可读 tool_name 与 executor_identity。"""
    builder = _make_builder(
        approval_settings={
            "strategies": [
                {
                    "strategy_id": "s-apigw",
                    "approval_name": "高危网关审批",
                    "approvers": ["alice", "bob"],
                    "is_default": False,
                }
            ],
            "bindings": [
                {
                    "resource_type": "tool",
                    "tool_code": "apigw__bk-cmdb__delete_host",
                    "apigw_name": "bk-cmdb",
                    "tool_name": "delete_host",
                    "approval_strategy_id": "s-apigw",
                    "approval_enabled": True,
                    "executor_identity": "approver",
                },
                {
                    "resource_type": "tool",
                    "tool_code": "apigw__bk-job__fast_execute",
                    "approval_strategy_id": "s-apigw",
                    "approval_enabled": True,
                },
            ],
        },
        resources=[
            {"type": "tool", "id": 0, "code": "apigw__bk-cmdb__delete_host"},
            {"type": "tool", "id": 0, "code": "apigw__bk-job__fast_execute"},
        ],
    )

    bindings = builder._normalize_tool_approval_bindings()
    assert len(bindings) == 2

    first, second = bindings
    assert first["id"] is None
    assert first["tool_type"] == "tool"
    assert first["tool_code"] == "apigw__bk-cmdb__delete_host"
    assert first["apigw_name"] == "bk-cmdb"
    assert first["tool_name"] == "delete_host"
    assert first["approvers"] == ["alice", "bob"]
    assert first["executor_identity"] == "approver"

    # 兼容未下发 apigw_name / tool_name 的旧快照，直接从 tool_code 拆出
    assert second["apigw_name"] == "bk-job"
    assert second["tool_name"] == "fast_execute"


def test_apigw_matching_is_strictly_isolated_by_tool_code():
    """验证 APIGW 工具匹配与平台工具 / 跨网关同名资源 / MCP 之间严格不碰撞。"""
    platform_binding = {
        "resource_type": "tool",
        "tool_type": "tool",
        "id": 1001,
        "tool_code": "search_host",
        "tool_name": "search_host",
        "approval_strategy_id": "s-platform",
        "approvers": ["p-owner"],
    }
    apigw_binding = {
        "resource_type": "tool",
        "tool_type": "tool",
        "id": None,
        "tool_code": "apigw__gw-a__search_host",
        "apigw_name": "gw-a",
        "tool_name": "search_host",
        "approval_strategy_id": "s-apigw",
        "approvers": ["gw-owner"],
        "executor_identity": "approver",
    }
    mcp_binding = {
        "resource_type": "mcp_tool",
        "tool_type": "mcp",
        "mcp_name": "demo-mcp",
        "tool_code": "search_host",
        "tool_name": "search_host",
        "approval_strategy_id": "s-mcp",
        "approvers": ["mcp-owner"],
    }

    # 1. APIGW 工具即使 metadata 携带与平台工具相同的 tool_id=1001，也不会误命中平台绑定
    matched_a = ChatAgentBuilder._match_approval_item(
        {"tool_id": 1001, "tool_code": "apigw__gw-a__search_host"},
        "apigw__gw-a__search_host",
        [platform_binding, apigw_binding, mcp_binding],
    )
    assert matched_a is apigw_binding

    # 2. 另一网关的同名资源不会命中 gw-a 的 APIGW 绑定，也不会命中平台或 MCP 绑定
    matched_b = ChatAgentBuilder._match_approval_item(
        {"tool_id": 1001, "tool_code": "apigw__gw-b__search_host"},
        "apigw__gw-b__search_host",
        [platform_binding, apigw_binding, mcp_binding],
    )
    assert matched_b is None

    # 3. 平台工具 search_host 不会误命中 APIGW 绑定（即使 APIGW 绑定的 tool_name 也是 search_host）
    matched_platform = ChatAgentBuilder._match_approval_item(
        {"tool_id": 999, "tool_code": "search_host"},
        "search_host",
        [apigw_binding],
    )
    assert matched_platform is None

    # 4. 平台工具正常命中自己的绑定
    matched_platform_self = ChatAgentBuilder._match_approval_item(
        {"tool_id": 1001, "tool_code": "search_host"},
        "search_host",
        [apigw_binding, platform_binding],
    )
    assert matched_platform_self is platform_binding


def test_attach_tool_approval_metadata_sets_apigw_name_and_display_name():
    """挂载审批 metadata 时，APIGW 工具应保留 apigw_name 与可读资源名。"""
    builder = _make_builder(
        approval_settings={
            "strategies": [
                {
                    "strategy_id": "s-1",
                    "approval_name": "网关策略",
                    "approvers": ["ops"],
                    "is_default": False,
                }
            ],
            "bindings": [
                {
                    "resource_type": "tool",
                    "tool_code": "apigw__bk-cmdb__delete_host",
                    "apigw_name": "bk-cmdb",
                    "tool_name": "delete_host",
                    "approval_strategy_id": "s-1",
                    "approval_enabled": True,
                    "executor_identity": "approver",
                }
            ],
        },
        resources=[{"type": "tool", "id": 0, "code": "apigw__bk-cmdb__delete_host"}],
    )
    apigw_tool = SimpleNamespace(
        name="apigw__bk-cmdb__delete_host",
        metadata={"tool_code": "apigw__bk-cmdb__delete_host"},
    )
    other_tool = SimpleNamespace(
        name="apigw__bk-other__delete_host",
        metadata={"tool_code": "apigw__bk-other__delete_host"},
    )

    builder._apply_tool_approval_settings([apigw_tool, other_tool])

    assert "approval" in apigw_tool.metadata
    assert apigw_tool.metadata["approval"]["apigw_name"] == "bk-cmdb"
    assert apigw_tool.metadata["approval"]["tool_name"] == "delete_host"
    assert apigw_tool.metadata["approval"]["executor_identity"] == "approver"
    assert apigw_tool.metadata["approval"]["target"]["apigw_name"] == "bk-cmdb"
    assert "approval" not in other_tool.metadata


def test_build_tools_skips_unresolvable_tool_without_blocking_others():
    """单个工具解析失败（如网关侧已删除的 APIGW 工具）仅跳过该工具，不阻断其他工具与智能体构建。"""
    ctx = MagicMock()
    ctx.agent_config = SimpleNamespace(
        tool_codes=["tool-ok", "apigw__gw-gone__deleted_api", "tool-ok-2"],
        mcp_server_config={},
        tool_ssl_verify=True,
        approval_settings={},
        resources=[],
    )
    ctx.username = "tester"

    def _construct_tool(tool_code, **kwargs):
        if tool_code == "apigw__gw-gone__deleted_api":
            raise RuntimeError("工具不存在或无权访问")
        return SimpleNamespace(name=tool_code, metadata={"tool_code": tool_code})

    ctx.resource_manager.construct_tool.side_effect = _construct_tool
    ctx.resource_manager.construct_mcp.return_value = SimpleNamespace(tools=[], fetch_failures=[])

    builder = ChatAgentBuilder(ctx)
    tools = builder.build_tools()

    assert [tool.name for tool in tools] == ["tool-ok", "tool-ok-2"]
