.DEFAULT_GOAL := help
PYTHON ?= /usr/bin/python3
RUN := uv run --locked --python "$(PYTHON)"
SERVICE := local-mcp.service
UNITS := $(SERVICE) local-mcp-admin.socket local-mcp-agent.socket

.PHONY: help sync dev dev-stdio tools lock test test-ui test-mcp lint format format-check check
.PHONY: test-installed build check-units snap install uninstall ui stdio start stop restart status logs follow clean

help: ## Show available commands
	@awk '/^##@ / {print "\n" substr($$0, 5)} /^[a-z-]+:.*## / {split($$0, a, "## "); sub(/:.*/, "", a[1]); printf "  make %-15s %s\n", a[1], a[2]}' Makefile

##@ Local development
sync: ## Install the locked development environment
	uv sync --locked --python "$(PYTHON)"

dev: ## Start the foreground server and desktop UI
	$(RUN) local-mcp dev

dev-stdio: ## Connect to the development server using LOCAL_MCP_TOKEN
	@exec $(RUN) local-mcp stdio --dev

tools: ## Validate bundled tools and optional LOCAL_MCP_TOOLS_DIR
	@$(RUN) python -m local_mcp.registry

lock: ## Refresh uv.lock after dependency changes
	uv lock --python "$(PYTHON)"

##@ Quality checks
test: ## Run all tests offscreen (supports PYTEST_ADDOPTS)
	QT_QPA_PLATFORM=offscreen $(RUN) pytest

test-ui: ## Run desktop and permission picker tests offscreen
	QT_QPA_PLATFORM=offscreen $(RUN) pytest tests/test_ui.py

test-mcp: ## Run the MCP integration and protocol tests
	$(RUN) pytest tests/test_mcp.py

lint: ## Run Ruff lint checks
	$(RUN) ruff check .

format: ## Format source, tools and tests in place
	$(RUN) ruff format src tools tests

format-check: ## Check formatting without writing changes
	$(RUN) ruff format --check src tools tests

check: lint format-check tools test ## Run lint, formatting checks, tool validation and tests

##@ Ubuntu packaging
build: ## Build the release environment using system Python
	scripts/build

check-units: build ## Build and verify staged systemd units
	scripts/check-units

snap: check-units ## Pack the public Ubuntu release as a classic Snap in dist/
	/usr/bin/python3 -I scripts/pack_snap.py

ifneq ($(filter install,$(MAKECMDGOALS)),)
ifeq ($(and $(strip $(OPERATOR)),$(strip $(AGENTS))),)
$(error Usage: make install OPERATOR="$$(id -un)" AGENTS=agentuser. See README.md for Ubuntu account setup)
endif

build: check-accounts
.PHONY: check-accounts
check-accounts:
	@set -f; \
	for account in "$$OPERATOR" $$AGENTS; do \
		if ! id -u -- "$$account" >/dev/null 2>&1; then \
			printf 'Unknown Linux account "%s". Use OPERATOR="%s" for this desktop user. See README.md, Ubuntu Desktop installation, step 2 for agent setup.\n' "$$account" "$$(id -un)" >&2; \
			exit 1; \
		fi; \
	done
endif

install: check-units ## Install or update with OPERATOR="$(id -un)" AGENTS=agentuser
	@build/env/bin/python -I -m local_mcp.registry
	@set -f; sudo scripts/install --tools-dir "$$LOCAL_MCP_TOOLS_DIR" "$$OPERATOR" $$AGENTS

uninstall: ## Remove installed files and units, preserving vault and accounts
	sudo scripts/uninstall

##@ Installed service
AGENT ?= agentuser
export AGENT
test-installed: ## Check installed MCP as AGENT=agentuser with a temporary token
	@sudo -H -u "$$AGENT" -- /opt/local-mcp/env/bin/python -I - < scripts/test_installed.py

ui: ## Open the installed operator window
	/usr/local/bin/local-mcp-ui

stdio: ## Connect to the installed service using LOCAL_MCP_TOKEN
	@exec /usr/local/bin/local-mcp stdio

start: ## Start the service and sockets
	sudo systemctl start $(UNITS)

stop: ## Stop the service and both activation sockets
	sudo systemctl stop $(UNITS)

restart: ## Restart the daemon and lock the vault
	sudo systemctl restart $(SERVICE)

status: ## Show service and socket status
	systemctl --no-pager status $(UNITS)

logs: ## Show the last 100 daemon log entries
	journalctl --no-pager -u $(SERVICE) -n 100

follow: ## Stream daemon logs
	journalctl -u $(SERVICE) -f

##@ Housekeeping
clean: ## Remove build and test caches, keeping .venv and vaults
	rm -rf -- build/env build/local-mcp.svg .pytest_cache .ruff_cache
	find src tools tests -type d -name __pycache__ -prune -exec rm -rf -- {} +
