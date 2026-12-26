SHELL := /bin/bash
# SSH can make noninteractive Bash read startup files that assume PS1 is set.
.SHELLFLAGS := --norc -euo pipefail -c
.DEFAULT_GOAL := help
.PHONY: browser-install test-browser inspect-browser help install uninstall clean build test test-unit test-web test-comfyui test-count comfyui-path lint format tidy upgrade bump-major bump-minor bump-patch release-commit tag

# Hard boundary (AGENTS.md): never run project commands inside the live ComfyUI
# install, including a clone of this repo under its custom_nodes/.
# The default here is the single source of truth; `make comfyui-path` prints what
# it resolves to. The $(if ...) treats COMFYUI_PATH= (set but empty) as unset,
# which would otherwise leave the guard pattern matching every directory.
COMFYUI_PATH := $(if $(strip $(COMFYUI_PATH)),$(COMFYUI_PATH),$(HOME)/apps/comfyui)
COMFYUI_ABS := $(abspath $(COMFYUI_PATH))
ifneq ($(filter $(COMFYUI_ABS)/%,$(CURDIR)/),)
$(error refusing to run inside the live ComfyUI install at $(COMFYUI_ABS); see AGENTS.md)
endif

# Exported per target, not globally: tests/conftest.py puts COMFYUI_PATH on
# sys.path whenever it is set, and the unit lane must stay ComfyUI-free.
test-comfyui: export COMFYUI_PATH := $(COMFYUI_ABS)

GREEN := \033[0;32m
RED := \033[0;31m
NC := \033[0m
# Recursive (=) so $@ resolves to the target being run at each use site.
INFO = printf "$(GREEN)[$@]$(NC) %s\n"
FAIL = printf "$(RED)[$@]$(NC) %s\n"

help: ## Show this help message
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
	  awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

install: ## Create .venv with the dev group via uv; installs uv, pnpm, and node if missing (LOCKED=1 adds --locked, as CI does)
	@LOCKED="$(LOCKED)" bash scripts/install.sh

uninstall: ## Remove .venv, caches, and build outputs (keeps uv.lock)
	@bash scripts/uninstall.sh

clean: ## Remove caches and build outputs (keeps .venv)
	@bash scripts/clean.sh

build: ## Build wheel + sdist into .build/dist/
	@uv build --out-dir .build/dist

# The web lane: Node's built-in runner, no package.json or node_modules. --import needs
# the ./ prefix or the path is read as a bare specifier; the glob is quoted so Node,
# not the shell, expands it.
_NODE_TEST := node --import ./tests/web/support/hooks.mjs --test
_WEB_TESTS := 'tests/web/**/*.test.mjs'
# The selected count from pytest's summary: "N tests collected" or "N/M tests collected (K deselected)".
_SELECTED := sed -nE 's/^([0-9]+)(\/[0-9]+)? tests? collected.*/\1/p'

# ARGS belongs to the single-lane targets: pytest and Node take different flags.
test: test-unit test-web ## Run the unit lane, then the web lane; what the PR gate runs

test-unit: ## Run the unit lane (tests/unit) alone (ARGS="-k name")
	@uv run pytest $(ARGS) || ([ $$? -eq 5 ] && $(INFO) "no tests collected")

test-web: ## Run the web lane (tests/web) alone on Node's built-in runner (ARGS="--test-name-pattern=name")
	@$(_NODE_TEST) $(ARGS) $(_WEB_TESTS)

test-comfyui: ## Run the ComfyUI lane on ComfyUI's interpreter, read-only (ARGS="-v -k name")
	@bash scripts/test-comfyui.sh $(ARGS)

test-count: ## Selected cases per lane; compare with the budgets in AGENTS.md
	@printf 'unit lane:    '; uv run pytest --collect-only -q | $(_SELECTED)
	@printf 'comfyui lane: '; bash scripts/test-comfyui.sh --collect-only -q 2>/dev/null | $(_SELECTED) || $(INFO) "skipped (no ComfyUI install)"
	@printf 'web lane:     '; $(_NODE_TEST) --test-reporter=tap $(_WEB_TESTS) | awk '/^# tests/ {print $$3}'
	@if [[ -x .misc/browser/env/bin/python ]]; then printf 'browser lane: '; bash scripts/browser.sh test --collect-only -q | $(_SELECTED); else $(INFO) "browser lane not installed (make browser-install)"; fi

comfyui-path: ## Print the resolved ComfyUI install root (the AGENTS.md hard boundary)
	@printf '%s\n' '$(COMFYUI_ABS)'

lint: ## Check only: ruff check, ruff format --check, biome ci
	@uv run ruff check .
	@uv run ruff format --check .
	@bash scripts/biome.sh ci

tidy: ## Rewrite in place: ruff format, ruff check --fix, uv-sort, beautysh, mbake, biome
	@bash tidy.sh

format: tidy ## Alias for tidy

upgrade: ## Upgrade deps to latest and raise pyproject.toml minimums
	@$(INFO) "raising dependency minimums across supported Python versions..."
	@UV_FORK_STRATEGY=fewest uvx uv-bump --verbose
	@$(INFO) "upgrading all groups to the latest compatible versions for each Python..."
	@uv sync --upgrade --all-groups
	@$(INFO) "done. review the pyproject.toml / uv.lock diff, then run: make lint test"

# Stdlib-only release CLIs (scripts/release_*.py). --no-project runs them on the
# .venv interpreter (or the .python-version one) without syncing, so nothing
# re-locks or reinstalls the project between the bump and the release commit.
_PY := uv run --quiet --no-project python

bump-major: ## Bump major (X.0.0): pyproject.toml, roll CHANGELOG [Unreleased], uv lock; no git writes
	@$(_PY) scripts/release_bump.py major

bump-minor: ## Bump minor (x.Y.0): pyproject.toml, roll CHANGELOG [Unreleased], uv lock; no git writes
	@$(_PY) scripts/release_bump.py minor

bump-patch: ## Bump patch (x.y.Z): pyproject.toml, roll CHANGELOG [Unreleased], uv lock; no git writes
	@$(_PY) scripts/release_bump.py patch

release-commit: ## On a release branch: commit + push the bump as 'release arisu_nodes: X.Y.Z' (YES=1 skips the prompt)
	@$(_PY) scripts/release_commit.py $(if $(filter 1 true yes,$(YES)),--yes)

tag: ## On the latest main: annotated tag v<pyproject version> after a CAPTCHA, then push (triggers publish_node.yml)
	@$(_PY) scripts/release_tag.py

browser-install: ## Install browser tooling and refresh the latest stable ComfyUI frontend locally
	@bash scripts/browser.sh install

test-browser: ## Run local Chromium scenarios (ARGS="-k studio")
	@bash scripts/browser.sh test $(ARGS)

inspect-browser: ## Open the isolated ComfyUI frontend for interactive inspection
	@bash scripts/browser.sh inspect
.PHONY: test-workbench-docker test-workbench-live

test-workbench-docker: ## Run optional native Docker policy checks without accounts
	@$(_PY) scripts/smoke-workbench.py $(ARGS)

test-workbench-live: ## Run real provider regressions (ARGS must supply provider auth volumes)
	@$(_PY) scripts/smoke-workbench.py --live $(ARGS)
