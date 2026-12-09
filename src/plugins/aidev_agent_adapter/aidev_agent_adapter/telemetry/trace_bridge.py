"""向后兼容导出层：OpenClaw trace_bridge 已迁至 aidev_agent_adapter.runtimes.openclaw.trace_bridge。"""

from ..runtimes.openclaw.trace_bridge import install, main

__all__ = ["install", "main"]

if __name__ == "__main__":
    main()
