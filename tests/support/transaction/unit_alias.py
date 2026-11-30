"""``lifecycle.require_alias`` against ``ensure_driver`` (ADR-0011 Decision 10: ``on_commit`` checks the
alias without opening it)."""

from __future__ import annotations

from typing import Any

from tests.support.transaction.unit_script import raised_by


def require_alias_error(alias: str) -> BaseException | None:
    """What ``require_alias(alias)`` raised, ``None`` when it passed."""
    from asyncopation.connection import lifecycle

    try:
        lifecycle.require_alias(alias)
    except NotImplementedError:
        raise
    except BaseException as exc:
        return exc
    return None


def described(error: BaseException | None) -> tuple[Any, str] | None:
    return None if error is None else (type(error), str(error))


async def both_errors(alias: str) -> tuple[Any, Any]:
    """``(require_alias, ensure_driver)`` errors of ``alias`` as ``(type, message)`` pairs;
    ``require_alias`` runs first so that it cannot benefit from an open driver."""
    from asyncopation.connection.lifecycle import ensure_driver

    required = described(require_alias_error(alias))
    ensured = described(await raised_by(ensure_driver(alias)))
    return required, ensured
