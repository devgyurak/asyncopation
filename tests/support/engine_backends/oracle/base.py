"""A project backend for Oracle that takes its password from the environment."""

from __future__ import annotations

import os
from typing import Any

from django.db.backends.oracle.base import (
    Database,  # ty: ignore[missing-module-member]
    dsn,  # ty: ignore[missing-module-member]
)
from django.db.backends.oracle.base import DatabaseWrapper as BaseDatabaseWrapper


class DatabaseWrapper(BaseDatabaseWrapper):
    def get_new_connection(self, conn_params: dict[str, Any]) -> Any:
        return Database.connect(
            user=self.settings_dict["USER"],
            password=os.environ["ASYNCOPATION_PROJECT_PASSWORD"],
            dsn=dsn(self.settings_dict),
            **conn_params,
        )
