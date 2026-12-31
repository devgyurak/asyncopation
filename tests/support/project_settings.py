"""Settings of the harness with a project backend in ENGINE and a password function (ADR-0027)."""

from __future__ import annotations

import copy
import importlib
import os

from tests.support.engine_backends import canonical_engine, project_engine
from tests.support.passwords import project_password

_base = importlib.import_module(
    os.environ.get("ASYNCOPATION_PROJECT_BASE_SETTINGS", "harness.settings")
)
for _name in dir(_base):
    if _name.isupper():
        globals()[_name] = getattr(_base, _name)

DATABASES = copy.deepcopy(_base.DATABASES)
_db = DATABASES["default"]
_db["ENGINE"] = project_engine()
_db["PASSWORD"] = "wrong-settings-password"
_asyn = dict(_db.get("ASYNCOPATION") or {})
_asyn["engine"] = canonical_engine()
_asyn["password"] = project_password
_db["ASYNCOPATION"] = _asyn
