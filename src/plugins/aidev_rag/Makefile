.PHONY: init test lint build

PLUGIN := src/plugins/aidev_rag

init:
	uv sync --python 3.11 --group dev --locked

test:
	uv run --no-sync pytest $(if $(path),$(path),tests) $(args)

lint:
	cd ../../.. && uv run --project $(PLUGIN) --no-sync ruff check --config pyproject.toml $(PLUGIN)
	cd ../../.. && uv run --project $(PLUGIN) --no-sync ruff format --check --config pyproject.toml $(PLUGIN)

build:
	uv build --python 3.11
