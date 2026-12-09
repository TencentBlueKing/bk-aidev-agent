# -*- coding: utf-8 -*-
"""企微入站 JSON / 正文容错。"""

import json

import pytest
from aidev_wxbot.wxaibot.inbound import loads_wework_json, sanitize_inbound_text


def test_loads_wework_json_allows_raw_control_char():
    dirty = '{"msgtype":"text","text":{"content":"game_msg: \x16idip_protocol_not_exit"}}'
    with pytest.raises(json.JSONDecodeError):
        json.loads(dirty)
    parsed = loads_wework_json(dirty)
    assert parsed["text"]["content"] == "game_msg: \x16idip_protocol_not_exit"


def test_sanitize_inbound_text_strips_c0_keeps_whitespace():
    assert sanitize_inbound_text("game_msg: \ufffdm\x16idip_protocol_not_exit") == "game_msg: \ufffdmidip_protocol_not_exit"
    assert sanitize_inbound_text("a\x00b\n\tc") == "ab\n\tc"
    assert sanitize_inbound_text("") == ""
    assert sanitize_inbound_text(None) == ""
