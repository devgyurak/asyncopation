"""Statements that read no table. Oracle needs `FROM DUAL` for them before version 23."""

from harness.settings import VENDOR

FROM_NO_TABLE = " FROM DUAL" if VENDOR == "oracle" else ""
SELECT_1 = f"SELECT 1{FROM_NO_TABLE}"
SELECT_2 = f"SELECT 2{FROM_NO_TABLE}"
SELECT_3 = f"SELECT 3{FROM_NO_TABLE}"
