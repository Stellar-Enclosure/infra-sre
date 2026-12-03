.DEFAULT_GOAL := help
SHELL := /bin/sh
ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
PYTHON ?= $(shell command -v python3.15 || command -v python3.14 || command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v /opt/homebrew/bin/python3 || command -v python3)
UV ?= $(shell command -v uv || command -v /opt/homebrew/bin/uv || printf uv)
UV_CACHE_DIR ?= /tmp/stellar-phase0-uv-cache
STAGE ?= 12

.PHONY: help test lint check-links pg-tunnel-status retire-baseline-dry-run harbor-plan runbook

help: ## [OFFLINE] Show Day-2 entry points; default target never connects
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "%-28s %s\n", $$1, $$2}' "$(ROOT)/Makefile"

test: ## [OFFLINE] Run unit tests and four original suites (Python >=3.11, PyYAML)
	@cd "$(ROOT)" && \
	if "$(PYTHON)" -B -c 'import sys, yaml; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then \
		"$(PYTHON)" -B tests/run_offline.py; \
	elif command -v "$(UV)" >/dev/null 2>&1 && [ -d "$(UV_CACHE_DIR)" ]; then \
		"$(UV)" run --no-project --offline --no-python-downloads --cache-dir "$(UV_CACHE_DIR)" --python '>=3.11' --with pyyaml==6.0.4 python -B tests/run_offline.py; \
	else \
		printf '%s\n' 'Use PYTHON=/path/to/python3 (>=3.11 with PyYAML installed), or set UV_CACHE_DIR to a populated offline uv cache for PyYAML 6.0.4.' >&2; exit 1; \
	fi

lint: ## [OFFLINE] Compile Python and check shell syntax across lib, ops, modules and drills
	@cd "$(ROOT)" && "$(PYTHON)" -B tests/lint_sources.py

check-links: ## [OFFLINE] Verify local file and heading links across the reorganized documentation
	@cd "$(ROOT)" && "$(PYTHON)" -B -m lib.check_links ../README.md *.md lib ops modules drills bootstrap records docs

pg-tunnel-status: ## [READ-ONLY / MAC LOCAL] Inspect local tunnel state, without SSH/VPN
	@cd "$(ROOT)" && PYTHONDONTWRITEBYTECODE=1 $(PYTHON) -B ops/pg-tunnel.py status

retire-baseline-dry-run: ## [OFFLINE PLAN] Preview scope only; no cluster or SSH
	@cd "$(ROOT)" && PYTHONDONTWRITEBYTECODE=1 $(PYTHON) -B ops/retire-baseline.py --dry-run

harbor-plan: ## [OFFLINE PLAN] Harbor projects/robot permissions; STAGE=11|12|13
	@case "$(STAGE)" in 11|12|13) ;; *) printf '%s\n' 'STAGE must be 11, 12 or 13'; exit 2 ;; esac
	@cd "$(ROOT)" && PYTHONDONTWRITEBYTECODE=1 $(PYTHON) -B ops/harbor-project.py --stage "$(STAGE)" --dry-run

runbook: ## [OFFLINE] Print operator guide and live-change gate hints
	@printf '%s\n' 'RUNBOOK.md — Day-2 operations' 'UPGRADE.md — upgrade/rollback SOP' 'bootstrap/README.md — cold rebuild order' 'ops/README.md — environment, inputs and safety gates' 'Live changes: [MUTATING / RUN ON ADMIN or STORAGE], explicit CLI confirmation required; no mutating Make target.'
