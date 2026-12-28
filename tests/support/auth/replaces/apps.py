from __future__ import annotations

from typing import Any

from django.apps import AppConfig


def own_last_login(sender: Any, **kwargs: Any) -> None:
    pass


class Replaces(AppConfig):
    name = "tests.support.auth.replaces"

    def ready(self) -> None:
        from django.contrib.auth.signals import user_logged_in

        signal: Any = user_logged_in
        signal.disconnect(dispatch_uid="update_last_login")
        signal.connect(own_last_login, dispatch_uid="update_last_login")
