---
description: Every change must update the documents that describe it, in the same change
paths:
  - "**/*"
---
# Docs sync rules

A change is **not done** until every document that describes the changed thing is true again.
Update them **in the same commit/PR** as the change - never "docs later", never a TODO.

## Before you finish (and in every review)
1. List the files you changed (`git status --short`).
2. Walk the table below for each of them and update every target that applies.
3. When unsure whether something else mentions it, search:
   `grep -rn "<identifier, command, port, path>" README*.md AGENTS.md CLAUDE.md docs .agents .github`
4. If an English document you touched has translations, update them too (language rule).

## What to update

| If you change | Also update |
|---|---|
| Public API in `src/asyncopation` (`aobjects`, `aq`, `afetch`, `async_atomic`, `asyncopation.testing`) | the page in `docs/guide/` and `docs/guide/reference.md` (the README only has the quick start and the index), `docs/architecture.md`, `CHANGELOG.md` (Unreleased); ADR if the shape changes |
| A package/layer in `src/` (new, moved, renamed) | `docs/architecture.md` layer table, `[tool.importlinter]` in `pyproject.toml`, `.agents/rules/architecture.md` |
| Use or port of a Django internal | `docs/django-api-ledger.toml` (+ attribution header in code) |
| Code adapted from a non-Django project | `THIRD_PARTY_NOTICES.md` entry, `license-files` in `pyproject.toml`, `# Adapted from` header in code (`django-porting` rule 8) |
| A design decision or a deviation from the plan | `docs/adr/` (new or superseding ADR), `docs/design/plan.md` |
| Progress on a roadmap item | checklist in `docs/design/plan.md` (and `plan-KO.md`); PR body `Closes #N`; the GitHub milestone |
| Guard codes in `tools/guards` | the module docstring, the matching `.agents/rules/*.md`, `architecture-guard` skill, `docs/workflow.md` enforcement table |
| Hooks (`tools/hooks`, `.claude/settings.json`, `.codex/hooks.json`, `.pi/extensions/`) | `docs/workflow.md` section 1, `CLAUDE.md`, agent notes in `AGENTS.md` |
| `.agents/` rules, skills or sub-agents | `make agents-sync`; the tables in `docs/workflow.md` when one is added, removed or renamed |
| Code in `examples/api_frameworks`, or the versions of the `examples` group | the code blocks and versions of `docs/guide/api-frameworks.md` and its translations |
| A setting in `DATABASES`, a known limitation, a difference from Django | `docs/guide/reference.md`, `docs/guide/migration.md`, the topic's page |
| A page of `docs/guide` (new, renamed, other subject) | `website/texts/site.md` and its translations (`search.<page>`), `MENU` in `website/astro.config.mjs` |
| The form of the README's introduction, highlights, guide table or benchmarks | `website/scripts/content.mjs`, which makes the landing page from them |
| `Makefile` targets or day-to-day commands | `AGENTS.md` commands table, `README.md` development section, skills that quote the command |
| `docker-compose.yml` services/ports, env vars in `harness/settings.py` | `test-db` skill, `AGENTS.md`, `README.md`, `bench/run.py` |
| `harness/catalog` models or `harness/seed.py` sizes | `EXPECTED_COUNTS`, a new migration (`makemigrations catalog`), strategies in `tests/support/strategies.py` |
| Scenarios in `harness/site` or `bench/k6` | all three variants (`/sync`, `/core`, `/aopt`), `perf-bench` and `e2e-harness` skills |
| `bench/baseline/*.json` | the tables and the summary of `docs/benchmarks.md`, the table in `README.md` and its translations |
| `bench/report/*.json` | the handler and pool-size tables of `docs/benchmarks.md` |
| Dependencies, Python or Django versions | the requirements in `README.md` and `docs/guide/setup.md`, `pyproject.toml` `Framework :: Django :: X.Y` classifiers (the drift test checks them against the `django` pin), CI matrix, ledger `verified_against` |
| `.github/workflows/` or the branch flow | `docs/workflow.md`, `commit` skill |
| An English document that has `-XX` translations | the translation + `uv run python -m tools.guards i18n-stamp <file>` |

## Reviewers
`arch-guardian` reports missing doc updates as **MAJOR** findings (docs drift), with the
document and the stale statement.
