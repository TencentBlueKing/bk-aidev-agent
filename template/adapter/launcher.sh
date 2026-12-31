#!/bin/sh
set -eu
cd /app/adapter/run
export AIDEV_ADAPTER_SUPERVISED=1
export PYTHONPATH=/app/adapter/run/python
exec /app/adapter/.venv/bin/python -P -s -c 'from aidev_agent_adapter.cli import main; main()' serve --runner
