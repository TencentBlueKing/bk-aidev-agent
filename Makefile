# 导入子目录中的 Makefile 文件
ROOT_DIR?=$(shell git rev-parse --show-toplevel)
TEMPLATE_DIR := template/builtin
TEMPLATE_PROJECT_DIR := $(TEMPLATE_DIR)/{{cookiecutter.project_name}}

.PHONY: ALL e2e-setup e2e-up e2e-down e2e e2e-browser e2e-api e2e-ai-blueking e2e-metrics e2e-wxbot
ALL: init-project

E2E_MAKE := $(MAKE) -C $(ROOT_DIR)/dev/e2e
E2E_DEFAULT_MODULES := api,ai-blueking,metrics,wxbot

e2e-setup:
	$(E2E_MAKE) setup $(if $(env_file),ENV_FILE="$(env_file)",)

e2e-up:
	$(E2E_MAKE) up DB=$(if $(db),$(db),sqlite) $(if $(env_file),ENV_FILE="$(env_file)",)

e2e-down:
	$(E2E_MAKE) down

e2e:
	$(E2E_MAKE) run MODULES=$(E2E_DEFAULT_MODULES) DB=$(if $(db),$(db),sqlite) HEADLESS=$(if $(headless),$(headless),true) $(if $(env_file),ENV_FILE="$(env_file)",)

e2e-browser:
	$(E2E_MAKE) browser MODULES=$(if $(modules),$(modules),ai-blueking) DB=$(if $(db),$(db),sqlite) $(if $(env_file),ENV_FILE="$(env_file)",)

e2e-api e2e-ai-blueking e2e-metrics e2e-wxbot:
	$(E2E_MAKE) $(patsubst e2e-%,%,$@) DB=$(if $(db),$(db),sqlite) HEADLESS=$(if $(headless),$(headless),true) $(if $(env_file),ENV_FILE="$(env_file)",)

uv.lock: pyproject.toml
	uv lock

.PHONY: requirements
requirements: requirements.txt

.PHONY: requirements.txt
requirements.txt: uv.lock pyproject.toml
	uv pip freeze | grep -v "file" > requirements.txt

.PHONY: init-project
init-project: uv-install .git/hooks/pre-commit .git/hooks/pre-push
	@echo "Project initialization complete."

.PHONY: uv-install
uv-install:
	uv --version
	uv sync

.git/hooks/pre-commit: ${ROOT_DIR}/.pre-commit-config.yaml
	uv run pre-commit install -t pre-commit
	@echo "Pre-commit hook installed."

.git/hooks/pre-push: ${ROOT_DIR}/.pre-commit-config.yaml
	uv run pre-commit install -t pre-push

.PHONY: clean
clean:
	rm -f .git/hooks/pre-commit
	rm -f .git/hooks/pre-push
	uv clean

.PHONY: lint
lint:
	uv run pre-commit run -a --hook-stage commit

FRONTEND_LOCK_MODE ?= --no-frozen-lockfile
.PHONY: build-aidev-ai-blueking
build-aidev-ai-blueking:
	rm -rf ${ROOT_DIR}/src/plugins/aidev_ai_blueking/aidev_ai_blueking/templates
	rm -rf ${ROOT_DIR}/src/plugins/aidev_ai_blueking/aidev_ai_blueking/static
	cd ${ROOT_DIR}/src/frontend/ai-blueking && pnpm install $(FRONTEND_LOCK_MODE) && pnpm run build:helper && pnpm run build:ui && pnpm run build:ai
	cd ${ROOT_DIR}/src/frontend && pnpm install $(FRONTEND_LOCK_MODE)
	cd ${ROOT_DIR}/src/frontend/publish-template/ && rm -rf node_modules/.cache && pnpm run build
	mv ${ROOT_DIR}/src/frontend/publish-template/dist/static ${ROOT_DIR}/src/plugins/aidev_ai_blueking/aidev_ai_blueking
	mkdir ${ROOT_DIR}/src/plugins/aidev_ai_blueking/aidev_ai_blueking/templates
	mv ${ROOT_DIR}/src/frontend/publish-template/dist/index.html ${ROOT_DIR}/src/plugins/aidev_ai_blueking/aidev_ai_blueking/templates/home.html
	cd ${ROOT_DIR}/src/plugins/aidev_ai_blueking && uv build
	@echo "aidev-ai-blueking built."

.PHONY: release_ai_blueking
release_ai_blueking:
	@VERSION=$$(echo $(filter-out $@,$(MAKECMDGOALS)) | awk '{print $$1}'); \
	if [ -z "$$VERSION" ]; then \
		echo "Error: VERSION is required. Usage: make release_ai_blueking 1.3.0rc4"; \
		exit 1; \
	fi; \
	echo "Updating ai-blueking version to $$VERSION..."; \
	sed -i 's/"version": "[^"]*"/"version": "'"$$VERSION"'"/' ${ROOT_DIR}/src/frontend/ai-blueking/package.json; \
	sed -i 's/^version = "[^"]*"/version = "'"$$VERSION"'"/' ${ROOT_DIR}/src/plugins/aidev_ai_blueking/pyproject.toml; \
	sed -i 's/^aidev-ai-blueking==[^ ]*/aidev-ai-blueking=='"$$VERSION"'/' ${ROOT_DIR}/${TEMPLATE_PROJECT_DIR}/requirements.txt; \
	sed -i 's/"aidev-ai-blueking==[^"]*"/"aidev-ai-blueking=='"$$VERSION"'"/' ${ROOT_DIR}/${TEMPLATE_PROJECT_DIR}/pyproject.toml; \
	echo "Version updated successfully to $$VERSION"; \
	echo "Updated files:"; \
	echo "  - src/frontend/ai-blueking/package.json"; \
	echo "  - src/plugins/aidev_ai_blueking/pyproject.toml"; \
	echo "  - ${TEMPLATE_PROJECT_DIR}/requirements.txt"; \
	echo "  - ${TEMPLATE_PROJECT_DIR}/pyproject.toml"

.PHONY: release_versions
TEMPLATES ?= builtin,remote
EFFECTIVE_ADAPTER_VERSION = $(if $(aidev_agent_adapter_version),$(aidev_agent_adapter_version),$(ADAPTER_VERSION))
release_versions:
	@if [ -z "$(strip $(TEMPLATES))" ]; then \
		echo "Error: TEMPLATES cannot be empty (comma-separated, e.g. TEMPLATES=builtin,remote)"; \
		echo "Example: make release_versions VERSION=2.0.0b1 TEMPLATES=builtin,remote"; \
		exit 1; \
	fi
	@if [ -n "$(ADAPTER_VERSION)" ] && [ -n "$(aidev_agent_adapter_version)" ] && [ "$(ADAPTER_VERSION)" != "$(aidev_agent_adapter_version)" ]; then \
		echo "Error: ADAPTER_VERSION ($(ADAPTER_VERSION)) and aidev_agent_adapter_version ($(aidev_agent_adapter_version)) conflict"; \
		exit 1; \
	fi
	@if [ -n "$(VERSION)" ]; then \
		echo "Updating package versions to $(VERSION) (templates: $(TEMPLATES))..."; \
		uv run python scripts/update_versions.py "$(VERSION)" --templates "$(TEMPLATES)" \
			$(if $(aidev_agent_version),--aidev-agent-version "$(aidev_agent_version)") \
			$(if $(aidev_bkplugin_version),--aidev-bkplugin-version "$(aidev_bkplugin_version)") \
			$(if $(aidev_wxbot_version),--aidev-wxbot-version "$(aidev_wxbot_version)") \
			$(if $(aidev_template_version),--aidev-template-version "$(aidev_template_version)") \
			$(if $(aidev_ai_blueking_version),--aidev-ai-blueking-version "$(aidev_ai_blueking_version)") \
			$(if $(EFFECTIVE_ADAPTER_VERSION),--aidev-agent-adapter-version "$(EFFECTIVE_ADAPTER_VERSION)"); \
	elif [ -n "$(aidev_agent_version)$(aidev_bkplugin_version)$(aidev_wxbot_version)$(aidev_template_version)$(aidev_ai_blueking_version)$(EFFECTIVE_ADAPTER_VERSION)" ]; then \
		echo "Updating package versions (specified components only, templates: $(TEMPLATES))..."; \
		uv run python scripts/update_versions.py \
			--templates "$(TEMPLATES)" \
			$(if $(aidev_agent_version),--aidev-agent-version "$(aidev_agent_version)") \
			$(if $(aidev_bkplugin_version),--aidev-bkplugin-version "$(aidev_bkplugin_version)") \
			$(if $(aidev_wxbot_version),--aidev-wxbot-version "$(aidev_wxbot_version)") \
			$(if $(aidev_template_version),--aidev-template-version "$(aidev_template_version)") \
			$(if $(aidev_ai_blueking_version),--aidev-ai-blueking-version "$(aidev_ai_blueking_version)") \
			$(if $(EFFECTIVE_ADAPTER_VERSION),--aidev-agent-adapter-version "$(EFFECTIVE_ADAPTER_VERSION)"); \
	else \
		echo "Error: set VERSION=2.0.0b1 or pass at least one per-component version"; \
		echo "Example: make release_versions VERSION=2.0.0b1 ADAPTER_VERSION=0.2.89 TEMPLATES=builtin,remote"; \
		exit 1; \
	fi

ifneq ($(filter 1 true yes y,$(sync)),)
	UV_PYTHON="$(ROOT_DIR)/.venv/bin/python" $(MAKE) -C "$(ROOT_DIR)/src/agent"
	UV_PYTHON="$(ROOT_DIR)/.venv/bin/python" $(MAKE) -C "$(ROOT_DIR)/src/plugins/aidev_bkplugin"
	UV_PYTHON="$(ROOT_DIR)/.venv/bin/python" $(MAKE) -C "$(ROOT_DIR)/src/plugins/aidev_wxbot"
	@case ",$(TEMPLATES)," in \
		*,builtin,*) UV_PYTHON="$(ROOT_DIR)/.venv/bin/python" $(MAKE) -C "$(ROOT_DIR)/$(TEMPLATE_PROJECT_DIR)" requirements ;; \
	esac
endif

.PHONY: sync_template_sdk_versions
sync_template_sdk_versions:
	@echo "Syncing template SDK versions from repository packages..."
	@uv run python scripts/update_versions.py --sync-template-sdk-versions $(if $(TEMPLATES),--templates "$(TEMPLATES)")

.PHONY: dev
dev:
	uv run --no-sync python scripts/template_debug.py --env-file "$(env_file)"
	$(MAKE) -C '$(TEMPLATE_PROJECT_DIR)' dev

# Catch-all rule to prevent Make from complaining about unknown targets
%:
	@:
