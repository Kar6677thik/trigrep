# Trigrep task runner. `make help` lists every target.
SHELL := /bin/bash
UV ?= uv
CORPUS ?= cpython
BACKEND ?= trigram
WORKERS ?= 3
EXP ?=

.PHONY: help setup check lint typecheck test cov gate corpora index verify pilot import-time bench report reproduce

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*## "}{printf "  %-12s %s\n", $$1, $$2}'

setup: ## Install the environment, git hooks and the pinned ripgrep
	$(UV) sync --locked
	git config core.hooksPath scripts/hooks
	$(UV) run python scripts/fetch_ripgrep.py

lint: ## ruff lint and format check
	$(UV) run ruff check .
	$(UV) run ruff format --check .

typecheck: ## mypy --strict
	$(UV) run mypy

test: ## Full test suite
	$(UV) run pytest

cov: ## Tests with the 85% coverage gate on domain/ and application/
	$(UV) run pytest --cov=trigrep.domain --cov=trigrep.application --cov-report=term --cov-fail-under=85

check: lint typecheck cov ## lint + types + tests with the coverage gate
	@! grep -rnE 'xfail|pytest\.skip|mark\.skip' tests/differential || (echo "skip/xfail is not allowed in tests/differential" && false)

gate: ## Differential gate against the pinned ripgrep (corpus-mini in M1)
	$(UV) run pytest tests/differential -q

corpora: ## Fetch both pinned corpora into corpora/ (git-ignored)
	$(UV) run python scripts/fetch_corpus.py --all

index: ## Build CORPUS with BACKEND into indexes/ and write its seal record
	$(UV) run trigrep index --repo corpora/$(CORPUS).git --commit $$($(UV) run python scripts/fetch_corpus.py --print-commit $(CORPUS)) \
	  --out indexes/$(CORPUS) --backend $(BACKEND) --workers $(WORKERS) --seal-out results/seals/$(CORPUS)-$(BACKEND).json

verify: ## Trusted verification of CORPUS/BACKEND against its committed seal record
	$(UV) run trigrep verify --index indexes/$(CORPUS) --backend $(BACKEND) --expect results/seals/$(CORPUS)-$(BACKEND).json

pilot: ## Capacity pilot on CORPUS (results/capacity_pilot/)
	$(UV) run python scripts/pilot_capacity.py --corpus $(CORPUS)

import-time: ## Import-time comparison backing ADR-0003 (results/import_time/)
	$(UV) run python scripts/import_time.py

bench: ## Run experiments/$(EXP).toml (from M3)
	@test -n "$(EXP)" || (echo "usage: make bench EXP=<name>" && false)
	$(UV) run python -m bench.run experiments/$(EXP).toml

report: ## Rebuild tables and plots from results/ (from M4)
	$(UV) run python -m analysis.report

reproduce: report ## Rebuild every headline table from committed raw data
