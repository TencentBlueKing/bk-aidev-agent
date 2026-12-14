"""仅在 Adapter 本地任务上下文中携带经平台授权的单轮模型，不经 W3C baggage 传播。"""

import re

from opentelemetry import context

SESSION_MODEL = context.create_key("aidev.session_model")
SAFE_MODEL_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
