---
name: translate-docs
description: Keep -XX translations (README, docs/guide and website/texts/site.md in Spanish -ES, Korean -KO and Portuguese -PT; docs/workflow.md and docs/design/plan.md in Korean) in sync with their English sources and stamp the i18n header. Use when guards report L201/L202/L203 or after editing a translated English document.
---
# Translate docs

1. Find work: `uv run python -m tools.guards` -> L202 (stale) / L203 (missing).
2. For each: delegate to **translator**, or do it yourself:
   - diff the English source since the last translated revision (`git log -p -- <source>`);
   - mirror the change in the translation, keeping structure (headings, tables, code, links)
     identical; translate prose only;
   - `uv run python -m tools.guards i18n-stamp <translation>`;
   - `uv run python -m tools.guards <translation>` must be clean.
3. Adding a language: add the code to `languages` in `docs/i18n.toml`, list it under the
   documents in `[required]`, create the files, stamp them, link the new README from the language
   line of every `README*.md`, and add its register to the **translator** agent.
4. Adding a translated document: add it to `[required]`, create `<stem>-<LANG>.md`, stamp it.
