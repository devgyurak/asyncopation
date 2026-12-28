"""What happens when Django starts with an auth app, each in a process of its own (ADR-0026 Decisions 4 and 5)."""

from __future__ import annotations

import ast
from typing import Any

from tests.support.lifecycle_scripts import _HEAD, run_isolated

OURS = "asyncopation.auth.backends.ModelBackend"
DJANGO_S = "django.contrib.auth.backends.ModelBackend"
AUTH = "django.contrib.auth"
TYPES = "django.contrib.contenttypes"
USERS = "tests.support.auth.users"

_SETUP = """
from django.conf import settings
settings.configure(
    DATABASES={{"default": {{"ENGINE": "django.db.backends.postgresql", "NAME": "x"}}}},
    USE_TZ=True, DEFAULT_AUTO_FIELD="django.db.models.BigAutoField", **{options!r}
)
import django
django.setup()
"""

_RECEIVER = """
from django.contrib.auth.signals import user_logged_in
found = [receiver() for (uid, _), receiver, *_ in user_logged_in.receivers]
print([f"{f.__module__}.{f.__name__}" for f in found])
"""

_CHECKS = """
from django.core.checks import run_checks
wanted = ("auth.E003", "auth.W004", "asyncopation.W003")
print([(m.id, m.obj.__name__, m.level) for m in run_checks(app_configs={configs}) if m.id in wanted])
"""

_MODELS = """
import asyncopation.auth
print([name for name in ("django.contrib.auth.models", "asyncopation.auth.backends") if name in sys.modules])
"""


def _printed(script: str, **options: Any) -> Any:
    ran = run_isolated(_HEAD + _SETUP.format(options=options) + script)
    assert ran.returncode == 0, ran.stderr
    return ast.literal_eval(ran.stdout)


def receivers(*apps: str, user: str = "auth.User") -> list[str]:
    """The receivers of ``user_logged_in`` after the start."""
    return _printed(_RECEIVER, INSTALLED_APPS=list(apps), AUTH_USER_MODEL=user)


def messages(user: str, *backends: str, configs: str = "None") -> list[tuple[str, str, int]]:
    """What the system checks say about the user model of ``tests.support.auth.users``."""
    return _printed(
        _CHECKS.format(configs=configs),
        INSTALLED_APPS=[TYPES, AUTH, "asyncopation", USERS],
        AUTH_USER_MODEL=f"users.{user}",
        AUTHENTICATION_BACKENDS=list(backends),
    )


def models_of_the_import() -> list[str]:
    return _printed(_MODELS, INSTALLED_APPS=[])
