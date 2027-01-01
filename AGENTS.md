# AGENTS.md

Instructions for every coding agent working in this repository (Claude Code, Codex, Pi).
Claude Code loads this file through `CLAUDE.md`.

## Project
Asyncopation (`django-asyncopation`, import `asyncopation`) gives the Django ORM a truly
asynchronous execution path: Django's compiler still generates SQL (sync, no I/O), and we
execute it on native async drivers (psycopg3, asyncmy, python-oracledb) with contextvars-based connection
ownership. Python 3.12+, Django 6.1 (pinned minor), ASGI only. Status: alpha.

Read before non-trivial work: `docs/design/plan.md` (plan and roadmap), `docs/architecture.md`
(layers and invariants), `docs/adr/` (decisions).

## Commands
| Task | Command |
|---|---|
| Install | `uv sync --group mysql-sync` (`make check` imports Django's real MySQL backend (the driver settings tests and the drift suite compare ported code with it), which needs mysqlclient: `brew install mysql-client pkg-config` / `apt install libmysqlclient-dev`; a plain `uv sync` removes it) |
| Databases | `make db-up` / `make db-down` (docker compose: postgres 25432, mysql 23306, mariadb 23307) |
| Oracle | `make oracle-up` (21530; 7 GB of disk, 2 GB of memory, so not part of `make db-up`) and `make test-oracle` (the integration suite, about 40 minutes) |
| Fast gate | `make check` (ruff format check, ruff lint, ty with the `examples` group, import-linter, guards, agents-check, unit tests) |
| Format | `make fmt` (ruff format + ruff check --fix) |
| Integration | `make test-int` (`ASYNCOPATION_DB=postgresql\|mysql\|mariadb`) |
| Workers | `make test-unit` and `make test-int` run in several processes (pytest-xdist; `PYTEST_WORKERS`, default `auto`, at most 8; `PYTEST_WORKERS=0` for one process); those of `make test-int` have a test database each. A plain `uv run pytest` runs in one. `ASYNCOPATION_TEST_DB_NAME` names the test database, for example for a second checkout |
| Pure-Python psycopg | `make test-compose-python` (PostgreSQL; `compose_sql` live and compile differential tests with `PSYCOPG_IMPL=python`; needs libpq and `make db-up`; checks that the pure-Python implementation is the one loaded) |
| Proxies | `make proxy-up` / `make test-proxy` (PgBouncer session + transaction mode in front of PostgreSQL, ports 25433/25434, `ASYNCOPATION_DB_PROXY=pgbouncer-session\|pgbouncer-transaction`) and `make proxysql-up` / `make test-proxysql` (ProxySQL in front of MySQL and MariaDB, ports 23316/23317, `ASYNCOPATION_DB_PROXY=proxysql`): measurements in `tests/integration/proxy` plus a suite subset; results in `docs/proxy-measurements.md` |
| E2E | `make test-e2e` (installs the `examples` group for the API framework examples; `ASYNCOPATION_DB` as above; on MySQL/MariaDB the lifespan tests create a per-server user `ASYNCOPATION_DB_USER` through the root account, see the `test-db` skill) |
| Everything | `make check-all` |
| Benchmarks | `make bench-micro`, `make bench`, `make bench-external-wait` (PostgreSQL: connections while requests wait for another service), `make bench-free-threading` (PostgreSQL, in a container: threads against processes on Python 3.14t; results in `docs/free-threading.md`) |
| Website | `make website` (builds `website/` from `docs/guide`, the README and the CHANGELOG and checks the links; needs node), `make website-dev` |
| Security scan | `make trivy` (needs docker; known vulnerabilities in `uv.lock` and `website/package-lock.json`, Dockerfile mistakes, secrets; settings in `trivy.yaml`) |
| Agent config | `make agents-sync` after editing `.agents/` |

Always use `uv run ...` for Python tools; never `pip install`. Never add dependencies without
saying why (prefer the stack in the plan; otherwise justify in the PR).

## Non-negotiables
1. **No thread hops in `src/`.** No `sync_to_async`/`async_to_sync`, threads, executors, or
   Django's sync connection/transaction machinery (sole exceptions: the synchronous `compile_scope`
   swap and the read-only `configured_databases()` in `_django.connections`, ADR-0008; and
   `from django.db.transaction import TransactionManagementError` in `_django/transaction.py`,
   ADR-0007 D5, ADR-0001 6c; and `_django/threads.py`, through which the ASGI handler and its middlewares send
   what may block to the request's thread with Django's `adapt_method_mode`, ADR-0018 D4, allowed by the
   maintainer on 2026-12-24; and `_django/passwords.py`, which hashes passwords in a thread, ADR-0026 D3, allowed on 2026-12-28). The list above is closed: no further exceptions, and guards A101/A102 are never narrowed for one (maintainer decision, 2026-11-25).
   SQL generation stays sync; I/O is async.
2. **Layering** is enforced (`make guard`). Drivers are the only importers of psycopg/asyncmy/oracledb.
3. **Tests:** Given/When/Then markers and **zero control flow** (`for/while/if/try/match/
   comprehensions/ternaries`) in test modules. Logic goes to `tests/support/`.
4. **Differential correctness:** read APIs must match the sync ORM (values, types, order,
   exceptions) on PostgreSQL, MySQL, MariaDB and Oracle.
5. **Django internals** used or ported are recorded in `docs/django-api-ledger.toml`.
6. **English** for comments, docstrings, docs, commits. Selected human docs have `-XX`
   translations (`README-KO.md`) that must stay in sync (`docs/i18n.toml`).
7. **Fix code, not guards.** There are no suppression comments for project guards.
8. **Generated agent files** (`.claude/agents|rules|skills`, `.codex/agents`, `.pi/agents`) are
   never edited directly - edit `.agents/` and run `make agents-sync`.
9. **Docs move with the code.** Every change updates the documents that describe it in the same
   change (README, architecture, ADRs, ledger, plan checklist, skills/rules, translations) - see
   the `docs-sync` rule for the full "if you change X, update Y" table.

## Workflow
Every change follows the `feature-loop` skill: frame -> research -> design check -> red tests
-> implement -> refactor -> `review-change` (parallel sub-agent review) -> perf (hot paths) ->
close (plan checklist, docs, ledger, translations). Details: `docs/workflow.md`.

Definition of done: `make check-all` green, review has no open BLOCKER/MAJOR, every document
listed by the `docs-sync` rule updated, plan checklist ticked, the GitHub issue closed by the PR.

Tracking: every roadmap item is a GitHub issue in a `Phase N` milestone, labelled by type
(`feature`, `perf`, `test`, `ci`, `documentation`, ...), layer (`area:*`) and backend
(`backend:*`). `needs-decision` marks issues waiting on a human/ADR. Pick work from the current
phase milestone and reference the issue in the PR (`Closes #N`).

Commits and branches: one prefix per change - `ADD:` `FIX:` `REF:` `DEL:` `DOCS:` `UPT:` - with an
English summary and a body explaining why (`ADD: alist() on aobjects for PostgreSQL`). Work
branches `<prefix>/<kebab-summary>` are cut from `develop` and PR'd into `develop`; `main` only
receives release merges from `develop`. Details: the `commit` skill. Do not commit or push unless
asked.

Git rules (GitHub enforces them, except that a PR with another target only gets a failed check):
1. Issues are open to everyone, pull requests only to collaborators (`CONTRIBUTING.md`).
2. Every PR targets `develop`, also one that builds on another; only the release PR (`develop` -> `main`) targets `main`.
3. Nobody pushes to `develop` or `main` directly. Only the maintainer (@devgyurak) merges.
4. Only the maintainer creates, moves or deletes tags. Releases are `vX.Y.Z` tags on `main` (tag push ->
   `release.yml`, `docs/workflow.md` section 8).

Agents never push to `main`/`develop`, approve, merge or tag. With the maintainer's account GitHub does not
stop them from merging or tagging; this rule does.

## Agent-specific notes
- **Claude Code**: rules auto-load from `.claude/rules/` by path; sub-agents in `.claude/agents/`;
  hooks in `.claude/settings.json` run the guards after each edit.
- **Codex**: skills load from `.agents/skills/`; agent roles from `.codex/agents/*.toml`;
  hooks in `.codex/hooks.json`. Read the matching rule file below before editing.
- **Pi**: skills load from `.agents/skills/`; `.pi/extensions/` provides the edit guard and the
  `subagent` tool (`agentScope: "project"`) over `.pi/agents/`. Read the matching rule file below
  before editing.

## Index
<!-- agentsync:begin -->
<!-- Generated by tools/agentsync.py. Edit .agents/ and run `make agents-sync`. -->

### Rules (read the matching rule before editing files under its paths)

| Rule | Applies to | Summary |
|---|---|---|
| [`architecture`](.agents/rules/architecture.md) | `src/**` | Layering, the sync-SQL/async-I/O split and what may live where in src/ |
| [`async-correctness`](.agents/rules/async-correctness.md) | `src/**` | Event-loop safety, connection ownership, cancellation and concurrency rules |
| [`django-porting`](.agents/rules/django-porting.md) | `src/**`, `docs/django-api-ledger.toml`, `THIRD_PARTY_NOTICES.md` | How to depend on and port Django internals and code adapted from other projects without silent drift |
| [`docs-and-adr`](.agents/rules/docs-and-adr.md) | `docs/**` | Design documents, ADRs and when a decision needs one |
| [`docs-sync`](.agents/rules/docs-sync.md) | `**/*` | Every change must update the documents that describe it, in the same change |
| [`harness-and-bench`](.agents/rules/harness-and-bench.md) | `harness/**`, `bench/**`, `tests/e2e/**` | Shared harness (models, seed, site), e2e and benchmark conventions |
| [`language-and-i18n`](.agents/rules/language-and-i18n.md) | `**/*.py`, `**/*.md`, `**/*.toml`, `**/*.yml` | English-only code comments and docs; -XX suffixed translations for selected docs |
| [`testing`](.agents/rules/testing.md) | `tests/**` | Given/When/Then, zero control flow, fixtures, DB isolation and differential testing |

### Sub-agents

| Agent | Access | Use it for |
|---|---|---|
| [`arch-guardian`](.agents/agents/arch-guardian.md) | review | Architecture review of a diff - layering, hidden sync I/O, thread hops, driver confinement, Django internal coupling and ADR compliance. Use in every review-change pass. |
| [`architect`](.agents/agents/architect.md) | read-only | Reviews a design, plan or ADR draft against the architecture and the product plan before any code is written. Use before starting a roadmap item or when a change crosses layers. |
| [`code-reviewer`](.agents/agents/code-reviewer.md) | review | Correctness review of a diff with an async/database lens - race conditions, cancellation, transaction semantics, type conversion and Django-compatibility bugs. Use in every review-change pass. |
| [`django-researcher`](.agents/agents/django-researcher.md) | read-only | Reads the installed Django source to answer "how does Django do X" - finds hidden sync I/O, internal APIs, fetch-mode/prefetch/compiler internals and version differences. Use before porting or reusing Django internals. |
| [`perf-analyst`](.agents/agents/perf-analyst.md) | review | Runs the benchmark harness (micro and k6 load) and interprets results against the baseline and the other execution models. Use for hot-path changes and before releases. |
| [`test-reviewer`](.agents/agents/test-reviewer.md) | review | Reviews tests in a diff for rule compliance (GWT, no control flow) and adequacy (behaviours, backends, differential coverage, flakiness). Use in every review-change pass that touches tests or behaviour. |
| [`test-writer`](.agents/agents/test-writer.md) | write | Writes the failing tests for a feature first (TDD red phase) - differential, unit, e2e - strictly following the GWT / no-control-flow rules. Use at the start of every feature-loop iteration. |
| [`translator`](.agents/agents/translator.md) | write | Updates -XX translations (e.g. README-KO.md) after their English source changed, then re-stamps the i18n header. Use when the guard reports L202/L203. |

### Skills

| Skill | When |
|---|---|
| [`architecture-guard`](.agents/skills/architecture-guard/SKILL.md) | Run, interpret and extend the mechanical architecture/test/language guards (import-linter contracts, tools/guards A1xx/A2xx/T/L codes). Use when a guard fails, when adding a layer/module, or when a new invariant should be enforced. |
| [`commit`](.agents/skills/commit/SKILL.md) | Commit message, PR title and branch name conventions (ADD/FIX/REF/DEL/DOCS/UPT prefixes) and the main/develop branch flow. Use right before committing or opening a PR, or when asked "commit this", "open a PR", "which prefix?". |
| [`differential-testing`](.agents/skills/differential-testing/SKILL.md) | Sync-vs-async differential testing harness - snapshots, the differential fixture, Hypothesis QuerySet strategies and how to extend them for new QuerySet features. Use when adding read APIs or debugging result mismatches. |
| [`e2e-harness`](.agents/skills/e2e-harness/SKILL.md) | End-to-end tests against a real uvicorn process serving the harness Django site on the test DB. Use when adding a user-visible scenario, testing ASGI integration, or reproducing a production-like bug. |
| [`feature-loop`](.agents/skills/feature-loop/SKILL.md) | End-to-end loop for implementing one roadmap item (spec -> design check -> failing tests -> implementation -> guards -> multi-agent review -> perf -> docs). Use whenever starting work on a feature, phase checklist item or bug fix in src/. |
| [`perf-bench`](.agents/skills/perf-bench/SKILL.md) | Benchmark harness - in-process micro-benchmarks and k6 load tests comparing WSGI+sync, ASGI+core async and ASGI+Asyncopation, with DB connection and memory sampling and baseline comparison. Use for hot-path changes, performance questions and releases. |
| [`port-django-internals`](.agents/skills/port-django-internals/SKILL.md) | Procedure for porting or reusing Django internals (ModelIterable, prefetch_one_level, Collector, fetch modes, get_or_create...) into async code with attribution, ledger entries and drift protection. Use before copying or importing any non-public Django code. |
| [`review-change`](.agents/skills/review-change/SKILL.md) | Multi-agent code review workflow for the current change - mechanical gates, then arch-guardian, code-reviewer and test-reviewer in parallel, consolidated into one verdict. Use before every commit/PR on src/ or tests/, and when asked to review. |
| [`test-db`](.agents/skills/test-db/SKILL.md) | Start, stop, reset and troubleshoot the docker-compose test databases (PostgreSQL 17, MySQL 8.4, MariaDB 11.8, Oracle 23) and the PgBouncer and ProxySQL proxy services, and select the backend or proxy for tests. Use when tests cannot connect or a backend- or proxy-specific run is needed. |
| [`translate-docs`](.agents/skills/translate-docs/SKILL.md) | Keep -XX translations (README, docs/guide and website/texts/site.md in Spanish -ES, Korean -KO and Portuguese -PT; docs/workflow.md and docs/design/plan.md in Korean) in sync with their English sources and stamp the i18n header. Use when guards report L201/L202/L203 or after editing a translated English document. |
| [`write-adr`](.agents/skills/write-adr/SKILL.md) | Write an Architecture Decision Record for an expensive-to-reverse decision (connection strategy, public API, supported versions, driver behaviour). Use when architect says an ADR is needed or a change deviates from the plan. |
| [`write-tests`](.agents/skills/write-tests/SKILL.md) | How to write tests in this repo - Given/When/Then markers, zero control flow, fixtures (readonly_db, writable_db, differential), parametrize/Hypothesis instead of loops. Use whenever creating or editing files under tests/. |
<!-- agentsync:end -->
