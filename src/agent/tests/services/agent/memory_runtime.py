"""测试入口默认补 `enabled=True`，覆盖生产侧未配置即关闭。"""

from aidev_agent.services.agent.memory import automatic_personal_memory as bind_personal_memory


def personal_memory(*args, **kwargs):
    settings = dict(kwargs.get("memory_settings") or {})
    settings.setdefault("enabled", True)
    kwargs["memory_settings"] = settings
    return bind_personal_memory(*args, **kwargs)
