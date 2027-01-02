# Agentic development workflow

Translations: [Korean](workflow-KO.md)

This repository is built to be developed by coding agents (Claude Code, Codex and Pi, all
supported equally) with a human maintainer approving decisions. This document explains how the
pieces fit together.

## 1. One source, three agents

```
.agents/                      canonical, tool-neutral (edit here)
├── rules/*.md                path-scoped rules
├── agents/*.md               sub-agent definitions
└── skills/*/SKILL.md         workflows (Agent Skills standard)
        │
        │  make agents-sync  (tools/agentsync.py; CI fails on drift)
        ▼
.claude/rules, .claude/agents, .claude/skills      Claude Code
.codex/agents/*.toml                               Codex   (skills read from .agents/skills)
.pi/agents/*.md                                    Pi      (skills read from .agents/skills)
AGENTS.md index block                              Codex, Pi (and Claude via CLAUDE.md)
```

| Capability | Claude Code | Codex | Pi |
|---|---|---|---|
| Project instructions | `CLAUDE.md` -> `@AGENTS.md` | `AGENTS.md` | `AGENTS.md` |
| Rules | `.claude/rules/` (auto, path-scoped) | rules index in `AGENTS.md` | rules index in `AGENTS.md` |
| Skills | `.claude/skills/` | `.agents/skills/` | `.agents/skills/` |
| Sub-agents | `.claude/agents/` (Agent tool) | `.codex/agents/*.toml` (agent roles) | `.pi/agents/` via `.pi/extensions/subagent` (`agentScope: "project"`) |
| Edit hook | `.claude/settings.json` | `.codex/hooks.json` | `.pi/extensions/asyncopation-guard.ts` |

All three edit hooks call the same script, `tools/hooks/agent_hook.py`:
- **pre**: blocks edits to generated files (edit `.agents/` instead);
- **post**: runs `tools/guards` and `ruff check` on the edited files and feeds violations back
  to the agent immediately.

## 2. The feature loop

Every change follows the `feature-loop` skill:

```
 frame ──► research ──► design check ──► red tests ──► implement ──► refactor
 (plan      (django-     (architect;      (test-writer)  (hook feedback
  item)      researcher)  ADR if needed)                  on every edit)
                                                                 │
   close ◄── perf (hot paths) ◄── review-change ◄────────────────┘
 (plan ticks,  (perf-analyst)    (arch-guardian + code-reviewer
  docs, ledger,                   + test-reviewer, in parallel)
  translations)
```

Gates: guards clean -> tests red for the right reason -> `make check` + `make test-int` green
-> no open BLOCKER/MAJOR review findings -> no unexplained regression > 10% -> `make check-all`.

Docs move with the code: the `docs-sync` rule maps every kind of change to the documents that
must be updated in the same change, and `arch-guardian` reports misses as MAJOR findings.

Work is tracked on GitHub: one milestone per phase, one issue per roadmap item, labels for type
(`feature`, `perf`, `test`, `ci`, ...), layer (`area:*`), backend (`backend:*`) and process
(`needs-decision`, `blocked`). PRs close their issue with `Closes #N`.

Humans decide: accepting ADRs, changing guards/rules, updating benchmark baselines, releases.

Branches: work happens on `<prefix>/<kebab-summary>` branches cut from `develop` and is PR'd
into `develop`. GitHub settings and rulesets enforce the rules, except that a PR into another
branch only gets a failed check (`pr-target.yml`):
- Issues are open to everyone, pull requests only to collaborators ([CONTRIBUTING](../CONTRIBUTING.md)).
- Every PR targets `develop`, also one that builds on another; only the release PR (`develop` -> `main`) targets `main`.
- Nobody can push to `develop` or `main` directly, and only the maintainer (@devgyurak) can merge into them.
- Only the maintainer can create, move or delete tags. Releases are `vX.Y.Z` tags on `main`; pushing one
  publishes it (section 8).

CI (`ci.yml`) runs on every pull
request and on pushes to `develop` and `main`, so back-merges and bypass merges are checked too. Its `proxy` job
(measurements and part of the suite behind PgBouncer and ProxySQL, ADR-0015) runs on those pushes and on
pull requests labelled `proxy`: label one that touches `drivers/`, `connection/` or the proxy services. Its `oracle` job
runs the integration suite on Oracle Database Free 23, in two halves (ADR-0024). Commit/PR titles use one prefix:
`ADD:` `FIX:` `REF:` `DEL:` `DOCS:` `UPT:` (the `commit` skill).

## 3. Sub-agents

| Agent | Access | Role in the loop |
|---|---|---|
| `architect` | read-only | design check, ADR review |
| `django-researcher` | read-only | Django call chains, hidden I/O, internals to port |
| `test-writer` | write | red phase: failing tests from the spec |
| `arch-guardian` | review | architecture review of the diff |
| `code-reviewer` | review | correctness review (async, transactions, drivers) |
| `test-reviewer` | review | test rules and adequacy |
| `perf-analyst` | review | benchmarks and interpretation |
| `translator` | write | keeps `-XX` translations in sync |

`review` agents may run commands (tests, benchmarks) but never edit files.

## 4. Mechanical enforcement

| Layer | Tool | When |
|---|---|---|
| Format, lint | ruff | edit hook, `make lint`, pre-commit, CI |
| Types | ty | `make typecheck`, CI |
| Layers | import-linter | `make guard`, pre-commit, CI |
| Architecture rules (A1xx/A2xx, incl. A102: `django.db.connections` only via the `swapped` swap in `_django/connections.py`, imported only by `compile/scope.py`, and the read-only `configured_databases()` there, imported only by `connection/lifecycle.py`; A103: dynamic imports and introspection attributes; A101: the Django modules that import `MySQLdb` (`mysql.base`, `mysql.introspection`) and `django.utils.module_loading` are banned, in the `import M`, `from M import n` and `from P import M` forms; A104: the drivers (psycopg, asyncmy, oracledb) and the names Django modules re-export from one only in `drivers/` (table in `tools/guards/reexports.py`; adapter helpers via `_django/postgresql_adapters.py`, importable only by `drivers/postgresql`; Django's `mogrify` nowhere); A106: `adapt_method_mode` only in the ASGI handler; A107: functions that hash a password only in `_django/passwords.py`; A203: private Django imports only in `asyncopation._django`; the ledger's `[[dependency]]` rows, e.g. asgiref, are validated for shape by the guard and pinned by the drift test, not by A202) | `tools/guards` | edit hook, `make guard`, pre-commit, CI |
| Test rules: GWT, zero control flow (T1xx-T3xx) | `tools/guards` | same |
| Language: English + translations (L1xx/L2xx) | `tools/guards` | same |
| Agent config drift | `tools/agentsync.py --check` | `make agents-check`, pre-commit, CI |
| Correctness | pytest differential tests on 4 backends (Oracle: `make test-oracle`; 23 for every PR in `ci.yml`, 21 every night in `oracle.yml`, on Python 3.15); `compose_sql` also against the pure-Python psycopg; the drift suite (`tests/unit/django_drift`) and the MySQL wrapper unit tests (`tests/unit/compile`, which include the "no `MySQLdb` loaded" subprocess checks) also in the integration job, where mysqlclient is installed and `ASYNCOPATION_REQUIRE_MYSQLDB=1` turns the skipped MySQL wrapper drift test into a failure; the unit tests (`tests/unit`) also on Python 3.12, 3.14 and 3.15, in the integration job's PostgreSQL legs (the `check` job runs them on the default Python) | `make test-int`, `make test-compose-python`, `make test-unit`, CI matrix |
| Upstream drift | `tests/unit/django_drift` (ledger, asgiref pin) | `make test-unit`, CI; the `django-main` canary job runs it (minus `django_pin` tests) together with `tests/unit/compile` (mysqlclient installed, `ASYNCOPATION_REQUIRE_MYSQLDB=1`; the steps `django-drift` / `integration-drift` in `ci.yml` are found by id and compared whole, except `name`, by `test_pin_marker.py`), the rest of `tests/unit` and `tests/integration` against Django main |
| End to end | uvicorn + httpx | `make test-e2e`, CI (PostgreSQL, MySQL, MariaDB and Oracle 23, each on Python 3.13 and 3.15; Oracle 21 every night) |
| Security | Trivy: known vulnerabilities in `uv.lock` and `website/package-lock.json`, Dockerfile mistakes, secrets (HIGH and CRITICAL fail; `trivy.yaml`) | `make trivy`, CI (`trivy.yml`: every PR and push, and `develop` weekly) |
| Website | builds with every page, text and link, for changes to `website/`, `docs/`, `branding/`, `examples/api_frameworks/README.md`, the READMEs, the CHANGELOG or `website.yml` | `make website`, CI (`website.yml`, section 9) |
| Performance | micro + k6 harness | `make bench-micro` / `make bench`, CI (manual / nightly) |
| Branch flow | GitHub settings and rulesets + `branch-policy.yml` + `pr-target.yml` + `CODEOWNERS` | every push, PR and tag |

Guards have no inline suppressions. Fix code, not guards; changing a guard needs the human.

## 5. Test rules in one paragraph

Every test has `# given` / `# when` / `# then` markers and contains no `for`, `while`, `if`,
`try`, `match`, comprehensions or conditional expressions. Variation comes from
`pytest.mark.parametrize` or Hypothesis, and helper logic lives in `tests/support/`.
Read paths are verified differentially against the sync ORM, on committed seed data
(`readonly_db` / `writable_db`), because async connections cannot see pytest-django's
per-test transaction.

## 6. Languages

English is the source language for code, comments, docs and agent files. Human-facing documents
listed in `docs/i18n.toml` ship translations named `<stem>-<LANG>.md` (e.g. `README-KO.md`).
Each translation pins the English revision it came from, so the guard flags it as stale when the
English text changes.

## 7. Day-to-day commands

```bash
make db-up && make check          # start of a session
make test-int ASYNCOPATION_DB=mysql   # several processes; PYTEST_WORKERS=0 for one
make agents-sync                  # after editing .agents/
uv run python -m tools.guards --changed
make bench-micro                  # hot-path change
```

## 8. Releases

**Versions.** [Semantic Versioning](https://semver.org/). While the version is `0.y.z`, a minor release
may break the public API; its CHANGELOG entry says so under **Breaking**. The public API is what
`asyncopation` and `asyncopation.testing` export and the documented settings; `asyncopation._django`
and the other packages are internal. Every version supports exactly the Django minor it pins, so support
for the next Django minor is a minor release. Alpha, beta and release candidates are `X.Y.ZaN`,
`X.Y.ZbN` and `X.Y.ZrcN`.

**CHANGELOG.** A pull request that changes what users see adds its entry under `## [Unreleased]`. The
release pull request turns that heading into `## [X.Y.Z] - <date>` and adds a new empty
`## [Unreleased]` above it. The section of 0.1.0 is written as release notes instead; its entries are in
[development-log-0.1.0.md](development-log-0.1.0.md).

**Steps** (the maintainer; agents never tag):
1. A pull request into `develop` dates the CHANGELOG section. It must stay below 100,000 characters (a
   GitHub release takes 125,000). Merged pull requests without a label end up under "Other changes" of the
   release: label them first. `gh workflow run release.yml --ref develop -f tag=vX.Y.Z` tries the build and
   publishes nothing.
2. A pull request `develop` -> `main`, merged with a merge commit; wait for CI on `main`.
3. `git tag vX.Y.Z <merge commit> && git push origin vX.Y.Z`.

The tag starts `.github/workflows/release.yml`. It stops unless the tag is a version, its commit is on
`main` and passed CI there, and the CHANGELOG has a section for it (`tools/release.py`). It then sets the
version from the tag (`pyproject.toml` keeps `0.0.0`), points the README's relative links at the files of the tag (PyPI shows it
without the repository), builds, installs the wheel once with all three drivers, publishes to
PyPI, and creates the GitHub release: the CHANGELOG section, then the merged pull requests by label
(`.github/release.yml`). After the upload to PyPI it also starts the update of the website (section 9).

**Once, before the first release** (done on 2026-12-26), in this order:
1. On GitHub, create the environment `pypi`, require the maintainer's review and allow only tags `v*`. GitHub
   creates a missing environment by itself, without any protection.
2. On PyPI, add a trusted publisher for `django-asyncopation` (this repository, workflow `release.yml`,
   environment `pypi`).

A pushed tag then waits for the review; check that the run's commit is the release merge on `main` before
approving it.

The tag ruleset (section 2) has been in place since 2026-12-26. The checks above run from the tagged commit's own
copy of the workflow, so without the ruleset whoever can push a tag could tag a commit that lacks them.

## 9. Website

[asyncopation.devgyurak.com](https://asyncopation.devgyurak.com/) is built with [Astro](https://astro.build) and
[Starlight](https://starlight.astro.build) in `website/` and published as static files on Cloudflare Workers.

**Sources.** `docs/guide`, `CHANGELOG.md`, the READMEs and `branding/` stay the only sources.
`website/scripts/content.mjs` makes the pages from them when the site is built, and git ignores what it writes. The few
texts that are in none of them, such as the descriptions for search engines, are in `website/texts/site.md` and its
translations. The build fails on a link or an anchor that leads nowhere, on inline code that is not shown exactly as it is written, on a README whose form the landing page cannot
read, on a new guide that has no description there or no place in the menu (`website/astro.config.mjs`), on a CHANGELOG
section whose heading is not `## [X.Y.Z] - YYYY-MM-DD`, and on a tag that has no section. The sections of pre-releases
and `## [Unreleased]` are allowed and not shown.

**Pictures of shared links.** `website/assets/share.html` is the source of `share.png` and `share-es.png`, `-ko` and `-pt`; its first lines say how to
make them again. The build fails when a page does not have the one of its language. GitHub's social preview of the repository is set by hand
in its settings; `share.png` is large enough for it (GitHub recommends 1280 x 640).

**Look at it.** `make website`, then `make website-dev` for http://localhost:4321. Search works only in the built site:
`cd website && npm run preview`.

**Publishing.** `.github/workflows/website.yml` publishes the documents of a release, not those of `develop`. A release
starts it for its tag, except an alpha, beta or release candidate. It is a run of its own: when it fails, the release stays
as it is. To repeat it, or to publish a change of `website/` between two releases:
`gh workflow run website.yml --ref develop -f tag=vX.Y.Z`, with the tag of the last release. Only the latest release on PyPI can be published, so a late or repeated run cannot bring back old documents.

**Access to Cloudflare.** The workflow reads two secrets of the repository: `CLOUDFLARE_API_TOKEN` and
`CLOUDFLARE_ACCOUNT_ID`. Make the token from the template "Edit Cloudflare Workers", limited to the account and the zone
`devgyurak.com`. To replace it: `gh secret set CLOUDFLARE_API_TOKEN`. GitHub made the environment `website` in the first
run; it has no limits and no secrets of its own. So a workflow on any branch of this repository can use the token; a pull
request from a fork cannot. To limit it further, allow only the branch `develop` and tags `v*` in the environment, add
both secrets to it, and then delete the two of the repository. The workflow needs no change for that. From then on
replace the token with `gh secret set CLOUDFLARE_API_TOKEN --env website`: without `--env` it becomes a secret of the
repository again, and the site keeps using the old one.

**Packages.** Trivy checks `website/package-lock.json`. Update with `npm update` in `website/`; `overrides` in
`package.json` holds fixed versions of packages that Astro and wrangler still ask for in a vulnerable one. Remove an entry
when they no longer do.
