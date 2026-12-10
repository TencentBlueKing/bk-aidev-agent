import os
import subprocess
import sys
from textwrap import dedent


def test_import_defers_redis_initialization():
    # 独立解释器覆盖部署时的首次导入，避免复用 pytest 已加载的队列。
    script = dedent("""
        import os

        import pytest
        from aidev_agent.services.messages_handler import InMemoryQueueMessageHandler, message_handler_factory

        with pytest.raises(ValueError, match="Redis URL"):
            message_handler_factory.get()

        os.environ["MESSAGE_HANDLER_TYPE"] = "inmemory"
        handler = message_handler_factory.get()
        assert isinstance(handler, InMemoryQueueMessageHandler)
        assert message_handler_factory("inmemory") is handler
    """)
    env = dict(os.environ, MESSAGE_HANDLER_TYPE="redis", MESSAGE_REDIS_URL="invalid-url")
    subprocess.run([sys.executable, "-c", script], env=env, check=True, timeout=60)
