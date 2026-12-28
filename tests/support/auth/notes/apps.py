from __future__ import annotations

from typing import Any

from django.apps import AppConfig


def note(sender: Any, **kwargs: Any) -> None:
    pass


class Notes(AppConfig):
    name = "tests.support.auth.notes"

    def ready(self) -> None:
        from django.contrib.auth.signals import user_logged_in

        signal: Any = user_logged_in
        signal.connect(note)
