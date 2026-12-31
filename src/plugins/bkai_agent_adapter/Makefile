VERSION ?= 0.0.0
OUT ?= bin
COMMANDS := aidev-agent-adapter aidev-openclaw-adapter
.PHONY: build test race lint help

build:
	@printf '%s\n' "$(VERSION)" | grep -Eq '^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)((a|b|rc)(0|[1-9][0-9]*))?$$' && test $$(printf %s "$(VERSION)" | wc -c) -le 32
	@mkdir -p "$(OUT)/$(VERSION)"
	@set -e; umask 022; for name in $(COMMANDS); do \
		file="$(OUT)/$(VERSION)/$$name"; \
		CGO_ENABLED=1 go build -trimpath -ldflags "-X aidev/adapter/internal/runner.Version=$(VERSION)" -o "$$file" "./cmd/$$name"; \
		test "$$("$$file" --version)" = "$$name $(VERSION)"; \
		if command -v sha256sum >/dev/null; then sha256sum "$$file"; else shasum -a 256 "$$file"; fi > "$$file.sum"; \
		cut -d ' ' -f 1 "$$file.sum" > "$$file.sha256"; chmod 755 "$$file"; chmod 644 "$$file.sha256"; rm "$$file.sum"; \
	done

test:
	go test -count=1 ./...

race:
	go test -race -count=1 ./...

lint:
	@test -z "$$(gofmt -l cmd internal)"
	go vet ./...

help:
	@echo '在目标 Linux 架构上使用 Go 1.18+ 和 C 编译器构建，Pi 扩展测试需要 Node.js。'
	@echo 'make lint test race && make build VERSION=1.0.0'
	@echo '将 bin 下各版本目录只读挂载到 AIDEV_ADAPTER_RELEASES 指定的绝对路径，限制为可信发布方可写。'
	@echo '将对应入口复制到独占、可写且允许执行和硬链接的本地目录，保留文件名。引擎用户不可写此目录。'
	@echo '通过 AIDEV_ADAPTER_CONFIG 传入配置，设置 Runner 连接与凭据环境变量，执行 aidev-agent-adapter serve --runner。'
	@echo 'Hermes 内置工具走 Go 模型代理，需启用平台模型。网关模式需允许 Adapter 只读访问 HERMES_HOME 下的 state.db 及 WAL。'
	@echo '升级按目标版本读取同名文件与 .sha256，校验内容和 --version 后原子替换，exec 失败自动还原。'
	@echo '重启后检查 --version 和 Runner 注册。若新进程启动后异常，停止服务，将同目录的 .previous 改回原名再启动。'
