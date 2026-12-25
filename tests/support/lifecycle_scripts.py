"""Isolated-interpreter checks (`python -I -c`): what an import or a first open pulls in."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DRIVER_PACKAGES = "{'psycopg', 'psycopg_pool', 'psycopg_binary', 'asyncmy'}"

_REPORT = f"print(sorted(m for m in sys.modules if m.split('.')[0] in {DRIVER_PACKAGES}))"
_HEAD = f"import sys\nsys.path[:0] = [{str(ROOT)!r}, {str(ROOT / 'src')!r}]\n"

MYSQL_FAKE_OPEN = (
    _HEAD
    + """
import asyncio
from django.conf import settings
settings.configure(
    DATABASES={"default": {"ENGINE": "django.db.backends.mysql", "NAME": "x"}},
    USE_TZ=True, TIME_ZONE="UTC", INSTALLED_APPS=[],
)
import django
django.setup()
from asyncopation.connection import configure, engines, setup
from tests.support.lifecycle.fakes import Recorder, Script, make_engine
engine = make_engine(Recorder(), Script())
engines.FACTORIES["django.db.backends.mysql"] = lambda: engine
configure()
asyncio.run(setup())
"""
    + _REPORT
)

PSYCOPG_MISSING = (
    _HEAD
    + """
sys.modules["psycopg"] = None
sys.modules["psycopg_pool"] = None
from django.conf import settings
settings.configure(
    DATABASES={"default": {"ENGINE": "django.db.backends.postgresql", "NAME": "x"}},
    USE_TZ=True, TIME_ZONE="UTC", INSTALLED_APPS=[],
)
import django
django.setup()
from asyncopation.apps import AsyncopationConfig
import asyncopation
AsyncopationConfig("asyncopation", asyncopation).ready()
print("configured")
"""
)


@dataclass(frozen=True)
class Ran:
    returncode: int
    stdout: str
    stderr: str


def import_script(statement: str) -> str:
    return _HEAD + statement + "\n" + _REPORT


def run_isolated(script: str) -> Ran:
    """Run `script` in a clean interpreter (`-I`)."""
    done = subprocess.run(
        [sys.executable, "-I", "-c", script], capture_output=True, text=True, timeout=60
    )
    return Ran(done.returncode, done.stdout.strip(), done.stderr.strip())


PSYCOPG_MISSING_OPEN = PSYCOPG_MISSING.replace(
    'print("configured")',
    """import asyncio
from asyncopation.connection.lifecycle import ensure_driver
from django.core.exceptions import ImproperlyConfigured
try:
    asyncio.run(ensure_driver("default"))
except ImproperlyConfigured as exc:
    print("raised ImproperlyConfigured")
else:
    print("opened")""",
)


_LIGHT_REPORT = (
    "print(sorted(m for m in sys.modules "
    "if m.split('.')[0] in {'django', 'psycopg', 'psycopg_pool', 'psycopg_binary', 'asyncmy'}))"
)
_ASYNCOPATION_REPORT = "print(sorted(m for m in sys.modules if m.split('.')[0] == 'asyncopation'))"


def light_import_script(statement: str) -> str:
    """Run `statement`; report the django and driver modules it loaded (none for a light import)."""
    return _HEAD + statement + "\n" + _LIGHT_REPORT


def asyncopation_modules_script(statement: str) -> str:
    """Run `statement`; report the `asyncopation` modules it loaded."""
    return _HEAD + statement + "\n" + _ASYNCOPATION_REPORT


def module_loaded_script(statement: str, module: str) -> str:
    """Run `statement`; report whether `module` ended up in `sys.modules`."""
    return _HEAD + statement + "\n" + f"print({module!r} in sys.modules)"


# `aprime_content_types()` in a project without `django.contrib.contenttypes`: importing the
# package and the helper must work; only the call refuses.
CONTENTTYPES_MISSING_PRIME = (
    _HEAD
    + """
import asyncio
from django.conf import settings
settings.configure(
    DATABASES={"default": {"ENGINE": "django.db.backends.postgresql", "NAME": "x"}},
    USE_TZ=True, TIME_ZONE="UTC", INSTALLED_APPS=[],
)
import django
django.setup()
import asyncopation
helper = asyncopation.aprime_content_types
from django.core.exceptions import ImproperlyConfigured
try:
    asyncio.run(helper())
except ImproperlyConfigured:
    print("raised ImproperlyConfigured", "django.contrib.contenttypes.models" in sys.modules)
else:
    print("primed")
"""
)
