# -*- coding: utf-8 -*-
"""企微入站正文容错。

callback 解密后的明文 JSON 偶发带未转义 C0 控制符（游戏 IDIP 等二进制头被粘贴进聊天），
Python ``json.loads`` 默认 ``strict=True`` 会直接炸，机器人表现为没反应。
长连接 SDK 已把帧解成 dict，但仍要把控制符从正文剥掉，避免脏字节进模型。
"""

from __future__ import annotations

import json
import re

# 去掉除 \t \n \r 外的 C0/DEL 控制符。
_INBOUND_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def loads_wework_json(plain: str) -> dict:
    """解析企微解密后的明文 JSON。``strict=False`` 只放宽控制符，其它仍按标准 JSON 校验。"""
    return json.loads(plain, strict=False)


def sanitize_inbound_text(text: str | None) -> str:
    """去掉入站正文里的控制字符，保留 tab / 换行 / 回车。"""
    return _INBOUND_CONTROL_RE.sub("", text or "")
