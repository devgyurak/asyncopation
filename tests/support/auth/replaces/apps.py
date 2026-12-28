from __future__ import annotations

import functools
from typing import Any

from django.apps import AppConfig


class Replaces(AppConfig):
    name = "tests.support.auth.replaces"

    def ready(self) -> None:
        from django.contrib.auth.models import update_last_login
        from django.contrib.auth.signals import user_logged_in

        @functools.wraps(update_last_login)
        def own(sender: Any, **kwargs: Any) -> None:
            """It has the name and the module of Django's."""

        signal: Any = user_logged_in
        signal.disconnect(dispatch_uid="update_last_login")
        signal.connect(own, weak=False, dispatch_uid="update_last_login")
