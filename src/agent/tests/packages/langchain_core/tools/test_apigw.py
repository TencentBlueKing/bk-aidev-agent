# -*- coding: utf-8 -*-
"""APIGW 工具编码协议契约测试。"""

import pytest

from aidev_agent.packages.langchain_core.tools.apigw import (
    build_apigw_tool_code,
    parse_apigw_tool_code,
)


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("apigw__bk-cmdb__search_host", ("bk-cmdb", "search_host")),
        ("apigw__gw1__Get_Item_2", ("gw1", "Get_Item_2")),
        ("apigw__gw1__v2__get_host", ("gw1", "v2__get_host")),
        ("platform_tool", None),
        ("apigw__BAD-GW__res", None),
        ("apigw__gw_bad__res", None),
        ("apigw__gw__bad-res", None),
        ("apigw__gw__", None),
        (None, None),
    ],
)
def test_parse_and_build_apigw_tool_code(code, expected):
    assert parse_apigw_tool_code(code) == expected
    if expected is not None:
        assert build_apigw_tool_code(*expected) == code
