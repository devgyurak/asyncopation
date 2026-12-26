"""Which Django is installed, for the ports that have to hold on two of its versions."""

from __future__ import annotations

import re

import django

__all__ = ["AFTER_6_1", "release"]


def release(version: str) -> tuple[int, int, int]:
    """``(major, minor, micro)`` of a Django version string (``"6.1.3"``; ``"6.2.dev20261129"`` and
    ``"2028.1"`` have micro 0). Read from ``django.__version__``: Django main deprecates comparing
    ``django.VERSION`` with three or more components (calendar versions from 2028)."""
    found = re.match(r"(\d+)\.(\d+)(?:\.(\d+))?", version)
    if found is None:
        raise ValueError(f"not a Django version: {version!r}")
    major, minor, micro = found.groups()
    return int(major), int(minor), int(micro or 0)


# Django main (the CI canary installs it; pyproject admits 6.1 only). The next Django minor raises the
# floor, and with it goes every branch for 6.1.
AFTER_6_1 = release(django.__version__) >= (6, 2, 0)
