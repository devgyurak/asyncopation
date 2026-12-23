"""Run or compile the python snippets of the README and the user guide, and follow their links
(documentation that cannot rot)."""

from __future__ import annotations

import ast
import asyncio
import inspect
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "README.md"
GUIDE = ROOT / "docs" / "guide"
PAGES = sorted([README, ROOT / "README-KO.md", *GUIDE.glob("*.md")])
PAGE_NAMES = [str(page.relative_to(ROOT)) for page in PAGES]
_FENCE = re.compile(r"```python\n(.*?)```", re.DOTALL)


def page_snippets(name: str) -> list[str]:
    """The ```python blocks of a page."""
    return _FENCE.findall((ROOT / name).read_text(encoding="utf-8"))


def section_snippets(heading: str, readme: Path = README) -> list[str]:
    """The ```python blocks between `## <heading>` and the next `## ` heading."""
    text = readme.read_text(encoding="utf-8")
    start = re.search(rf"^## {re.escape(heading)}\s*$", text, re.MULTILINE)
    if start is None:
        return []
    rest = text[start.end() :]
    end = re.search(r"^## ", rest, re.MULTILINE)
    body = rest[: end.start()] if end else rest
    return _FENCE.findall(body)


@dataclass(frozen=True)
class SnippetRun:
    error: BaseException | None


def run_snippets(snippets: list[str]) -> SnippetRun:
    """Execute each snippet (top-level `await` allowed) with `asyncio.run`; stop at the first error."""
    for snippet in snippets:
        code = compile(snippet, "<readme>", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        try:
            result: Any = eval(code, {"__name__": "__readme__"})
            if inspect.isawaitable(result):
                asyncio.run(result)
        except Exception as exc:
            return SnippetRun(exc)
    return SnippetRun(None)


def names_imported_from(snippets: list[str], module: str) -> list[str]:
    """The names the snippets import with ``from <module> import ...``."""
    return [
        alias.name
        for snippet in snippets
        for node in ast.walk(ast.parse(snippet))
        if isinstance(node, ast.ImportFrom) and node.module == module
        for alias in node.names
    ]


def compile_errors(snippets: list[str]) -> list[str]:
    """The syntax errors of the snippets (top-level ``await`` allowed)."""
    errors: list[str] = []
    for snippet in snippets:
        try:
            compile(snippet, "<readme>", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        except SyntaxError as exc:
            errors.append(str(exc))
    return errors


_LINK = re.compile(r"\]\(([^)\s]+)\)")


def _anchors(page: Path) -> set[str]:
    """The heading anchors of a page as GitHub makes them (no page repeats a heading)."""
    text = re.sub(r"```.*?```", "", page.read_text(encoding="utf-8"), flags=re.DOTALL)
    headings = re.findall(r"^#+ (.*)$", text, re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", h.strip().lower()).replace(" ", "-") for h in headings}


def broken_links(name: str) -> list[str]:
    """The relative links of a page that lead to no file or to no heading."""
    page = ROOT / name
    broken = []
    for link in _LINK.findall(page.read_text(encoding="utf-8")):
        if link.startswith(("http://", "https://")):
            continue
        path, _, anchor = link.partition("#")
        target = (page.parent / path).resolve() if path else page
        if not target.exists() or (anchor and anchor not in _anchors(target)):
            broken.append(link)
    return broken


def names_missing_from_the_reference(
    module: Any, name: str = "docs/guide/reference.md"
) -> list[str]:
    """The public names of ``module`` the API reference does not mention."""
    text = (ROOT / name).read_text(encoding="utf-8")
    return [public for public in module.__all__ if not re.search(rf"\b{public}\b", text)]
