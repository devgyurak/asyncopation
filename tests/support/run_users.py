"""Names of the database users a test run creates on the shared MySQL/MariaDB servers.

A name is `<prefix><epoch seconds>_<hex>`: its age can be read from it, so a later run can drop
the users a killed run left behind without touching those of a run still going in another
checkout. MySQL allows 32 characters in a user name.
"""

from __future__ import annotations

import uuid

STALE_SECONDS = 3600  # older than this, a user was left by a run that died before dropping it
MAX_LENGTH = 32


def run_user_name(prefix: str, now: float, *, suffix_length: int = 6) -> str:
    """A new `<prefix><epoch>_<hex>` user name."""
    name = f"{prefix}{int(now)}_{uuid.uuid4().hex[:suffix_length]}"
    if len(name) > MAX_LENGTH:
        raise ValueError(f"{name!r} is longer than MySQL's {MAX_LENGTH} characters")
    return name


def stale_run_users(users: list[str], prefix: str, now: float) -> list[str]:
    """The `<prefix><epoch>_<hex>` users older than `STALE_SECONDS` (any other name is left alone)."""
    return [user for user in users if now - _created_at(user, prefix) > STALE_SECONDS]


def _created_at(user: str, prefix: str) -> float:
    """The epoch a `<prefix><epoch>_<hex>` name carries; +inf (never stale) for any other name."""
    epoch, _, suffix = user.removeprefix(prefix).partition("_")
    if user.startswith(prefix) and epoch.isdigit() and suffix and "_" not in suffix:
        return int(epoch)
    return float("inf")
