COVERAGE_PYTHON ?= poetry run python
COMPOSE = docker compose --project-directory .
BASE = $(COMPOSE) -f docker/compose.yaml
DEV = $(BASE) -f docker/compose.dev.yaml
CORE_COVERAGE = */envoy/journal/*,*/envoy/crypto/*,*/envoy/engine/*,*/envoy/protocol/*,*/envoy/privacy/*,*/envoy/execution/*,*/envoy/payments/*

.PHONY: up app down migrate test test-federation lint check coverage compose-check dist

up:
	$(DEV) up -d --build --wait app prometheus alloy

app: up

down:
	$(DEV) down

migrate:
	$(DEV) run --rm --build migrate

test: check
	poetry run pytest
	$(MAKE) coverage

test-federation:
	poetry run pytest --no-cov -p no:randomly \
		tests/integration/test_federation_meeting.py \
		tests/integration/test_agent_flow.py \
		tests/property/test_protocol_faults.py \
		tests/integration/test_psi_flow.py \
		tests/integration/test_deposit_flow.py \
		tests/integration/test_dispute_flow.py \
		tests/integration/test_phase3_acceptance.py \
		tests/property/test_deposit_saga.py

lint: check

check:
	poetry run black --check .
	poetry run ruff check
	poetry run mypy
	poetry run lint-imports

coverage:
	$(COVERAGE_PYTHON) -m coverage report --include='$(CORE_COVERAGE)' --fail-under=90
	$(COVERAGE_PYTHON) -m coverage json -o .coverage.json
	$(COVERAGE_PYTHON) scripts/check_coverage.py .coverage.json

compose-check:
	$(BASE) config --quiet
	$(DEV) config --quiet
	ENVOY_LOG_DIR=/tmp $(COMPOSE) -f docker/compose.logs.yaml config --quiet

dist:
	npm --prefix miniapp run build -- --outDir ../src/envoy/_miniapp
	poetry build
