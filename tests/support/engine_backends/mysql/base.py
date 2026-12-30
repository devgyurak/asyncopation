"""A project backend for MySQL/MariaDB that takes its password from the environment."""

from __future__ import annotations

import os
from typing import Any

from django.db.backends.mysql.base import DatabaseWrapper as BaseDatabaseWrapper


class DatabaseWrapper(BaseDatabaseWrapper):
    def get_connection_params(self) -> dict[str, Any]:  # ty: ignore[incompatible-method-override]
        params = super().get_connection_params()
        params["password"] = os.environ["ASYNCOPATION_PROJECT_PASSWORD"]
        return params
