"""An app that disconnects Django's receiver of ``user_logged_in``, as its documentation shows."""

from __future__ import annotations

from typing import Any

from django.apps import AppConfig


class Disconnects(AppConfig):
    name = "tests.support.auth.disconnects"

    def ready(self) -> None:
        from django.contrib.auth.signals import user_logged_in

        signal: Any = user_logged_in
        signal.disconnect(dispatch_uid="update_last_login")
