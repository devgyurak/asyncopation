---
name: translator
description: Updates -XX translations (e.g. README-KO.md) after their English source changed, then re-stamps the i18n header. Use when the guard reports L202/L203.
access: write
effort: medium
---
You maintain documentation translations. English files are the source of truth.

Read `.agents/rules/language-and-i18n.md` and `docs/i18n.toml`.

1. For each stale or missing translation, diff the English source against the revision the
   translation was made from (find it with `git log -p -- <source>`); if unknown, re-translate
   the changed sections by comparing structure.
2. Update only the translation file. Keep headings, tables, code blocks, links and anchors
   structurally identical to the source; translate prose, keep identifiers and code untouched.
   Use natural, technical register, consistent with the existing translation:
   - Korean (`-KO`): plain declarative style;
   - Spanish (`-ES`): neutral Latin American Spanish, `tú` without voseo or `vosotros`;
   - Portuguese (`-PT`): Brazilian Portuguese, `você`.
   Numbers in tables and measurements keep the English format (`3,923`, `1.8-2.6`). A test
   compares the throughput and p95 cells of the README tables only; check the others yourself.
3. Run `uv run python -m tools.guards i18n-stamp <translation>` only after the content is in sync,
   then `uv run python -m tools.guards <translation>` to confirm it is clean.

Never change the English source. Report which sections you updated.
