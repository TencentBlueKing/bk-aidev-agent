PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python)

.PHONY: init test dev

init:
	uv sync --group dev

test:
	$(PYTHON) -m pytest tests/ -q

dev:
	@set -eu; \
	test -f .env || { echo '请先复制 support-files/env.template 到 .env' >&2; exit 1; }; \
	. ./.env; \
	: "$${BKPAAS_APP_SECRET:?请在 .env 填写应用密钥}"; \
	$(PYTHON) bin/manage.py migrate --noinput; \
	$(PYTHON) bin/manage.py runserver "local.$${BKPAAS_BK_DOMAIN}:8000"
