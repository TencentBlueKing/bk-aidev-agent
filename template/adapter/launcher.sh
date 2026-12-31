#!/bin/sh
set -eu
cd /app/adapter/run
export AIDEV_ADAPTER_SUPERVISED=1
if [ -x /opt/supervisor/bin/supervisord ]; then
    unset PYTHONPATH PYTHONHOME
    exec /app/adapter/.venv/bin/aidev-agent-adapter serve --runner
fi
# 仅兼容仍由旧基础镜像安装的 Bundle。
export PYTHONPATH=/app/adapter/run/python
exec /app/adapter/.venv/bin/python -P -s -c 'from aidev_agent_adapter.cli import main; main()' serve --runner
