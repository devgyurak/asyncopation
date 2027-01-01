.DEFAULT_GOAL := help
SHELL := /bin/bash

ASYNCOPATION_DB ?= postgresql
SERVICES ?= postgres mysql mariadb
BENCH_ARGS ?=
PYTEST_ARGS ?=
# Processes of `make test-unit` and `make test-int` (pytest-xdist): `auto` is one per core, at most 8; 0 is no worker.
PYTEST_WORKERS ?= auto
# One process on Oracle (the tests use the tables of one user) and behind a proxy (the run holds a lock on it).
PARALLEL = $(if $(filter oracle,$(ASYNCOPATION_DB))$(ASYNCOPATION_DB_PROXY),,-n $(PYTEST_WORKERS) --maxprocesses 8 --dist worksteal)
PROXY_MODES ?= pgbouncer-session pgbouncer-transaction
# What `make test-proxy` runs through each proxy (issue #89): the measurements plus the read
# differentials, driver transactions/streams/cancellation, executors/pins, hook counts and `async_atomic`. Tests
# that cannot hold behind a proxy are excluded by markers in tests/support/backends.py. Every mode
# runs even when an earlier one failed; one run at a time per machine (the measurements take a lock).
PROXY_TESTS ?= tests/integration/proxy \
	tests/integration/test_read_api_differential.py tests/integration/test_alist_differential.py \
	tests/integration/test_values_differential.py tests/integration/test_select_related_differential.py \
	tests/integration/test_cores_differential.py tests/integration/test_prefetch_level_differential.py \
	tests/integration/test_afetch_differential.py tests/integration/test_fetch_cores_differential.py \
	tests/integration/drivers/test_postgresql_transactions.py tests/integration/drivers/test_postgresql_stream.py \
	tests/integration/drivers/test_postgresql_cancellation.py tests/integration/drivers/test_postgresql_cancel_contract.py \
	tests/integration/drivers/test_postgresql_return_contract.py \
	tests/integration/connection/test_executor_live.py tests/integration/connection/test_hooks_live.py \
	tests/integration/connection/test_hooks_intercept_live.py \
	tests/integration/connection/test_hooks_live_alist.py \
	tests/integration/test_alist_lifecycle.py tests/integration/test_prefetch_related_differential.py \
	tests/integration/transaction/test_atomic_differential.py tests/integration/transaction/test_cancellation.py \
	tests/integration/transaction/test_hooks.py tests/integration/transaction/test_streams.py \
	tests/integration/transaction/test_tasks.py
# The same for ProxySQL in front of MySQL and MariaDB (`make test-proxysql`).
PROXYSQL_DBS ?= mysql mariadb
PROXYSQL_TESTS ?= tests/integration/proxy \
	tests/integration/test_read_api_differential.py tests/integration/test_alist_differential.py \
	tests/integration/test_alist_lifecycle.py \
	tests/integration/test_values_differential.py tests/integration/test_select_related_differential.py \
	tests/integration/test_cores_differential.py tests/integration/test_prefetch_level_differential.py \
	tests/integration/test_prefetch_related_differential.py \
	tests/integration/test_afetch_differential.py tests/integration/test_fetch_cores_differential.py \
	tests/integration/mysql/test_transactions.py tests/integration/mysql/test_server_ended_transactions.py \
	tests/integration/mysql/test_stream.py tests/integration/mysql/test_cancellation.py \
	tests/integration/connection/test_executor_live.py tests/integration/connection/test_hooks_live.py \
	tests/integration/connection/test_hooks_intercept_live.py \
	tests/integration/connection/test_hooks_live_alist.py \
	tests/integration/transaction/test_atomic_differential.py tests/integration/transaction/test_cancellation.py \
	tests/integration/transaction/test_hooks.py tests/integration/transaction/test_streams.py \
	tests/integration/transaction/test_tasks.py
export ASYNCOPATION_DB

.PHONY: help
help: ## Show this help
	@awk 'BEGIN {FS = ":.*##"} /^[a-zA-Z0-9_-]+:.*##/ {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ------------------------------------------------------------------ setup
.PHONY: sync
sync: ## Install dependencies (dev + e2e groups + mysqlclient: unit tests import Django's MySQL backend)
	uv sync --group mysql-sync

.PHONY: hooks-install
hooks-install: ## Install git pre-commit hooks
	uvx pre-commit install

# ------------------------------------------------------------------ databases
.PHONY: db-up db-down db-reset db-psql db-mysql proxy-up proxysql-up oracle-up
db-up: ## Start test databases (SERVICES="postgres mysql mariadb")
	docker compose up -d --wait $(SERVICES)

proxy-up: ## Start postgres + PgBouncer in session (25433) and transaction (25434) mode
	docker compose --profile proxy up -d --wait --build postgres pgbouncer-session pgbouncer-transaction

proxysql-up: ## Start mysql and mariadb with ProxySQL in front of each (23316, 23317)
	docker compose --profile proxy up -d --wait mysql mariadb proxysql-mysql proxysql-mariadb

oracle-up: ## Start Oracle Database Free (21530; needs 7 GB of disk and 2 GB of memory)
	docker compose --profile oracle up -d --wait oracle

db-down: ## Stop test databases and proxies (data is on tmpfs and is discarded)
	docker compose --profile proxy --profile oracle down

db-reset: db-down db-up ## Recreate test databases

db-psql: ## psql shell on the postgres container
	docker compose exec postgres psql -U asyncopation asyncopation

db-mysql: ## mysql shell on the mysql container
	docker compose exec mysql mysql -uasyncopation -pasyncopation asyncopation

# ------------------------------------------------------------------ quality
.PHONY: fmt lint typecheck guard agents-sync agents-check
fmt: ## Format and autofix (ruff)
	uv run ruff format .
	uv run ruff check --fix .

lint: ## ruff format --check + ruff check
	uv run ruff format --check .
	uv run ruff check .

typecheck: ## ty (with the frameworks that the example tests import)
	uv run --group examples ty check

guard: ## Architecture/test/language guards (import-linter + tools/guards)
	uv run lint-imports
	uv run python -m tools.guards

agents-sync: ## Regenerate .claude/.codex/.pi agent files from .agents/
	uv run python -m tools.agentsync

agents-check: ## Fail if generated agent files drifted from .agents/
	uv run python -m tools.agentsync --check

# ------------------------------------------------------------------ tests
.PHONY: test-unit test-int test-int-all test-compose-python test-proxy test-proxysql test-e2e test
test-unit: ## Unit tests (no DB)
	uv run pytest tests/unit $(PARALLEL) $(PYTEST_ARGS)

test-int: ## Integration tests on $ASYNCOPATION_DB (needs db-up)
	uv run pytest tests/integration $(PARALLEL) $(PYTEST_ARGS)

# CI gives the two halves to two jobs: ORACLE_WRITES, and ORACLE_REST for everything else.
ORACLE_WRITES = tests/integration/deletion tests/integration/engine tests/integration/writes
ORACLE_REST = tests/integration $(addprefix --ignore=,$(ORACLE_WRITES))
ORACLE_TESTS = tests/integration
test-oracle: ## Integration tests on Oracle (needs oracle-up; about 40 minutes)
	ASYNCOPATION_DB=oracle uv run pytest $(ORACLE_TESTS) $(PYTEST_ARGS)

test-int-all: ## Integration tests on postgresql, mysql and mariadb
	$(MAKE) test-int ASYNCOPATION_DB=postgresql
	$(MAKE) test-int ASYNCOPATION_DB=mysql
	$(MAKE) test-int ASYNCOPATION_DB=mariadb

test-compose-python: ## compose_sql / compile differential against the pure-Python psycopg (PostgreSQL, needs libpq + db-up; checks the loaded implementation)
	PSYCOPG_IMPL=python ASYNCOPATION_EXPECT_PSYCOPG_IMPL=python ASYNCOPATION_DB=postgresql uv run pytest \
		tests/integration/test_compose_sql_live.py tests/integration/test_compile_scope_differential.py \
		tests/integration/test_psycopg_implementation.py $(PYTEST_ARGS)

test-proxy: ## Proxy measurements + suite subset through PgBouncer, both modes (needs proxy-up)
	@status=0; for mode in $(PROXY_MODES); do \
		echo "== ASYNCOPATION_DB_PROXY=$$mode"; \
		ASYNCOPATION_DB=postgresql ASYNCOPATION_DB_PROXY=$$mode uv run pytest $(PROXY_TESTS) $(PYTEST_ARGS) || status=1; \
	done; exit $$status

test-proxysql: ## Proxy measurements + suite subset through ProxySQL, MySQL and MariaDB (needs proxysql-up)
	@status=0; for db in $(PROXYSQL_DBS); do \
		echo "== ASYNCOPATION_DB=$$db ASYNCOPATION_DB_PROXY=proxysql"; \
		ASYNCOPATION_DB=$$db ASYNCOPATION_DB_PROXY=proxysql uv run pytest $(PROXYSQL_TESTS) $(PYTEST_ARGS) || status=1; \
	done; exit $$status

test-e2e: ## End-to-end tests against uvicorn (needs db-up)
	uv run --group examples pytest tests/e2e $(PYTEST_ARGS)

test: test-unit test-int test-e2e ## Unit + integration + e2e on $ASYNCOPATION_DB

# ------------------------------------------------------------------ gates
.PHONY: check check-all
check: lint typecheck guard agents-check test-unit ## Fast gate (no DB)

check-all: check test-int test-e2e ## Full gate (needs db-up)

.PHONY: trivy
# By digest, so that a tag somebody moves changes nothing here. Update the tag and the digest together.
TRIVY_IMAGE ?= aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36
trivy: ## Known vulnerabilities, Dockerfile mistakes and secrets (needs docker; settings in trivy.yaml)
	docker run --rm -v "$(CURDIR)":/src:ro -v asyncopation-trivy-cache:/root/.cache/trivy -w /src \
	  $(TRIVY_IMAGE) fs --no-progress .

# ------------------------------------------------------------------ website
.PHONY: website website-dev
website: ## Build the website in website/dist and check its links (needs node 22.23.4 or later)
	cd website && npm ci --ignore-scripts && npm run build

website-dev: ## The website on http://localhost:4321 (after `make website`; run it again for changed documents)
	cd website && npm run dev

# ------------------------------------------------------------------ benchmarks
.PHONY: bench-micro bench bench-external-wait bench-free-threading bench-compare
bench-micro: ## In-process micro-benchmarks (needs db-up)
	uv run python -m bench.micro $(BENCH_ARGS)

bench-free-threading: ## Threads against processes without the GIL, in a container (needs db-up; docs/free-threading.md)
	docker build -q -t asyncopation-free-threading bench/free_threading
	docker run --rm --network asyncopation_default -v "$(CURDIR)":/repo:ro asyncopation-free-threading sh -ec '\
	  /venv/3.14/bin/python -m bench.free_threading.prepare; \
	  for python in 3.14 3.14t; do /venv/$$python/bin/python -m bench.free_threading.correctness; done; \
	  for python in 3.14 3.14t; do /venv/$$python/bin/python -m bench.free_threading.stages; done; \
	  /venv/3.14/bin/python -m bench.free_threading.throughput'

bench: ## k6 load benchmark: WSGI vs ASGI core vs Asyncopation (needs db-up + docker)
	uv run python -m bench.run $(BENCH_ARGS)

bench-external-wait: ## DB connections while requests wait for another service (PostgreSQL, needs db-up, 1 min)
	uv run python -m bench.external_wait $(BENCH_ARGS)

bench-compare: ## Compare BASE=<json> HEAD=<json>
	uv run python -m bench.compare $(BASE) $(HEAD)
