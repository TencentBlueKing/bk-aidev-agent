#!/bin/sh
set -eu
cd /app/adapter/run
export AIDEV_ADAPTER_SUPERVISED=1
unset PYTHONPATH PYTHONHOME
exec /app/adapter/.venv/bin/aidev-agent-adapter serve --runner
