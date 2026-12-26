"""python-oracledb driver in its Thin mode (the only importer of ``oracledb``), ADR-0024.

Behaves like Django's Oracle backend: its parameter code, its number conversion, its session settings.
"""

from asyncopation.drivers.oracle.driver import OracleDriver

__all__ = ["OracleDriver"]
