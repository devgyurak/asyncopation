"""AST pin of the ported `RelatedPopulator.populate` (`asyncopation._django.query._populate`,
ADR-0010 Decision 9, ADR-0006 Decision 4): its body equals Django's once the one change of the
port, `and obj is not None` on the peers guard, is taken out. Both sources are parsed, never
executed, so the pin runs in the `django-main` canary too: a Django change to `populate` fails it,
and the port is re-read against the diff."""

from __future__ import annotations

import ast
from pathlib import Path

import django

import asyncopation._django.query as ported

_QUERY = Path(django.__file__).resolve().parent / "db" / "models" / "query.py"


def _function(module: ast.Module, *path: str) -> ast.FunctionDef:
    node: ast.AST = module
    for name in path:
        node = next(
            child
            for child in ast.iter_child_nodes(node)
            if isinstance(child, ast.FunctionDef | ast.ClassDef) and child.name == name
        )
    assert isinstance(node, ast.FunctionDef)
    return node


class _DropNoneGuard(ast.NodeTransformer):
    """`<test> and obj is not None` -> `<test>`; counts how many it removed."""

    def __init__(self) -> None:
        self.removed = 0

    def visit_BoolOp(self, node: ast.BoolOp) -> ast.AST:
        last = node.values[-1]
        if (
            isinstance(node.op, ast.And)
            and len(node.values) == 2
            and isinstance(last, ast.Compare)
            and ast.unparse(last) == "obj is not None"
        ):
            self.removed += 1
            return node.values[0]
        return self.generic_visit(node)


def _body(function: ast.FunctionDef) -> str:
    statements = function.body
    if (
        statements
        and isinstance(statements[0], ast.Expr)
        and isinstance(statements[0].value, ast.Constant)
    ):
        statements = statements[1:]  # the docstring
    return ast.dump(ast.Module(body=statements, type_ignores=[]), include_attributes=False)


def django_populate_body() -> str:
    return _body(
        _function(ast.parse(_QUERY.read_text(encoding="utf-8")), "RelatedPopulator", "populate")
    )


def ported_populate_body() -> tuple[str, int]:
    """The port's body with its change taken out, and how many guards were removed (one)."""
    function = _function(ast.parse(Path(ported.__file__).read_text(encoding="utf-8")), "_populate")
    dropper = _DropNoneGuard()
    changed = dropper.visit(function)
    assert isinstance(changed, ast.FunctionDef)
    return _body(changed), dropper.removed


def django_populate_parameters() -> list[str]:
    function = _function(
        ast.parse(_QUERY.read_text(encoding="utf-8")), "RelatedPopulator", "populate"
    )
    return [argument.arg for argument in function.args.args]


def ported_populate_parameters() -> list[str]:
    function = _function(ast.parse(Path(ported.__file__).read_text(encoding="utf-8")), "_populate")
    return [argument.arg for argument in function.args.args]
