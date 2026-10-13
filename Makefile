COMPOSE = docker compose --project-directory .
BASE = $(COMPOSE) -f docker/compose.yaml
DEV = $(BASE) -f docker/compose.dev.yaml
TEST = $(BASE) -f docker/compose.test.yaml --profile test
FEDERATION = $(COMPOSE) -f docker/compose.federation.yaml
CORE_COVERAGE = */envoy/journal/*,*/envoy/crypto/*,*/envoy/engine/*,*/envoy/protocol/*,*/envoy/privacy/*,*/envoy/execution/*,*/envoy/payments/*

.PHONY: up app down migrate test test-federation lint check coverage compose-check dist

up:
	$(DEV) up -d --build --wait app

app: up

down:
	$(TEST) -f docker/compose.dev.yaml down

migrate:
	$(DEV) run --rm --build migrate

test:
	$(TEST) run --rm --build tests

test-federation:
	trap '$(FEDERATION) down' EXIT; $(FEDERATION) run --rm --build federation

lint:
	$(TEST) run --rm --no-deps tests make check

check:
	poetry run black --check .
	poetry run ruff check
	poetry run mypy
	poetry run lint-imports

coverage:
	poetry run coverage report --include='$(CORE_COVERAGE)' --fail-under=90
	poetry run coverage json -o .coverage.json
	poetry run python scripts/check_coverage.py .coverage.json

compose-check:
	$(BASE) config --quiet
	$(DEV) config --quiet
	$(TEST) config --quiet
	$(FEDERATION) config --quiet

dist:
	npm --prefix miniapp run build -- --outDir ../src/envoy/_miniapp
	poetry build
