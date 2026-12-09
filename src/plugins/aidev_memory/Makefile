REPO_ROOT?=$(shell git rev-parse --show-toplevel)
ROOT_DIR?=${REPO_ROOT}/src/plugins/aidev_memory
pytest = PYTHONPATH=${ROOT_DIR}:$${PYTHONPATH} uv run --no-sync pytest -c ${ROOT_DIR}/pyproject.toml

.PHONY: ALL init uv-install test ci-test lint build clean
ALL: init

uv.lock: pyproject.toml
	uv lock
	uv lock --check

init: uv-install
	@echo "aidev-memory initialization complete."

uv-install:
	uv --version
	uv sync --inexact

test:
	$(eval path ?= ${ROOT_DIR}/tests)
	$(eval maxfail ?= --maxfail=2)
	$(eval warnings ?= --disable-pytest-warnings)
	${pytest} ${path} \
		${maxfail} \
		${warnings} \
		${args}

ci-test:
	${pytest} ${ROOT_DIR}/tests ${args}

lint:
	uv run --no-sync ruff check ${ROOT_DIR}
	uv run --no-sync ruff format --check ${ROOT_DIR}

build:
	rm -rf ${ROOT_DIR}/dist
	cd ${ROOT_DIR} && uv build

clean:
	find ${ROOT_DIR} -name '*.pyc' -type f -delete
	find ${ROOT_DIR} -name '__pycache__' -exec rm -rf {} +
	rm -rf ${ROOT_DIR}/dist ${ROOT_DIR}/.venv ${ROOT_DIR}/.pytest_cache
