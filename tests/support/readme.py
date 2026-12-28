"""Run or compile the python snippets of the README and the user guide, and follow their links
(documentation that cannot rot)."""

from __future__ import annotations

import ast
import asyncio
import importlib
import inspect
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncopation
from tools.guards.langlint import config, translation_of

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "README.md"
GUIDE = ROOT / "docs" / "guide"
PAGES = sorted([*ROOT.glob("README*.md"), *GUIDE.glob("*.md")])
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


def _is_public(name: str) -> bool:
    return name in asyncopation.__all__


def unknown_imports(snippets: list[str]) -> list[str]:
    """The names the snippets import from ``asyncopation`` or a module of it, or read as ``asyncopation.<name>``,
    that are not public there."""
    unknown = []
    for snippet in snippets:
        for node in ast.walk(ast.parse(snippet)):
            match node:
                case ast.Attribute(value=ast.Name(id="asyncopation"), attr=name):
                    unknown += [] if _is_public(name) else [f"asyncopation.{name}"]
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            if node.module.split(".")[0] != "asyncopation":
                continue
            module = importlib.import_module(node.module)
            public = getattr(module, "__all__", dir(module))
            unknown += [f"{node.module}.{a.name}" for a in node.names if a.name not in public]
    return unknown


_COMMENT = re.compile(r"[ \t]*(?<!\S)#[ \t].*$", re.MULTILINE)


def code_without_comments(name: str) -> list[str]:
    """Every fenced block of a page with its language: a translation may change the comments only."""
    text = (ROOT / name).read_text(encoding="utf-8")
    return [_COMMENT.sub("", block) for block in re.findall(r"```(.*?)```", text, re.DOTALL)]


_LANGUAGES, _REQUIRED = config()
# (translation, English source) of every translated page, in the languages of docs/i18n.toml
TRANSLATED_PAGES = [
    (name, found[1]) for name in PAGE_NAMES if (found := translation_of(name, _LANGUAGES))
]


def with_translations(source: str) -> list[str]:
    """An English page and its translations."""
    return [source, *(name for name, english in TRANSLATED_PAGES if english == source)]


def missing_translations() -> list[str]:
    """The pages without a translation in a language of docs/i18n.toml, or whose entry in its ``[required]``
    names other languages (the guard L203 only knows the pages listed there)."""
    translations = {name for name, _ in TRANSLATED_PAGES}
    missing = []
    for page in PAGE_NAMES:
        if page in translations:
            continue
        if set(_REQUIRED.get(page, [])) != _LANGUAGES:
            missing.append(f"{page}: [required]")
        files = [page.replace(".md", f"-{language}.md") for language in sorted(_LANGUAGES)]
        missing += [file for file in files if file not in translations]
    return missing


def structure(name: str) -> dict[str, Any]:
    """What a translation keeps besides the code: the levels of the headings and the number of table rows,
    list items and links."""
    text = re.sub(r"```.*?```", "", (ROOT / name).read_text(encoding="utf-8"), flags=re.DOTALL)
    return {
        "headings": re.findall(r"^#+(?= )", text, re.MULTILINE),
        "table rows": len(re.findall(r"^\|", text, re.MULTILINE)),
        "list items": len(re.findall(r"^ *(?:[-*]|\d+\.) ", text, re.MULTILINE)),
        "links": len(_LINK.findall(text)),
    }


def compile_errors(snippets: list[str]) -> list[str]:
    """The syntax errors of the snippets (top-level ``await`` allowed)."""
    errors: list[str] = []
    for snippet in snippets:
        try:
            compile(snippet, "<readme>", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        except SyntaxError as exc:
            errors.append(str(exc))
    return errors


_LINK = re.compile(r"\]\(\s*([^)\s]+)")
_SCHEME = re.compile(r"[a-z]+:")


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
        if _SCHEME.match(link):
            continue
        path, _, anchor = link.partition("#")
        target = (page.parent / path).resolve() if path else page
        if not target.exists() or (anchor and anchor not in _anchors(target)):
            broken.append(link)
    return broken


def relative_links(text: str) -> list[str]:
    """The link targets that lead nowhere without the repository around the page."""
    return [
        link for link in _LINK.findall(text) if not link.startswith("#") and not _SCHEME.match(link)
    ]


def names_missing_from_the_reference(module: Any, name: str) -> list[str]:
    """The public names of ``module`` that no table of the API reference has as code."""
    rows = re.findall(r"^\|.*$", (ROOT / name).read_text(encoding="utf-8"), re.MULTILINE)
    code = " ".join(span for row in rows for span in re.findall(r"`[^`]+`", row))
    return [public for public in module.__all__ if not re.search(rf"\b{public}\b", code)]


EXAMPLE = ROOT / "examples" / "api_frameworks" / "library"


def snippets_not_in_the_example(name: str) -> list[str]:
    """The ```python blocks of a page that are in no file of the example project as they stand."""
    files = [path.read_text(encoding="utf-8") for path in EXAMPLE.glob("*.py")]
    return [block for block in page_snippets(name) if not any(block in file for file in files)]
