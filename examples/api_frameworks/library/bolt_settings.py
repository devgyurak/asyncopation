"""For `runbolt`. Apart from `settings.py`, because django-bolt replaces the thread that asgiref uses."""

from library.settings import *  # noqa: F403
from library.settings import INSTALLED_APPS as SHARED_APPS

INSTALLED_APPS = [*SHARED_APPS, "django_bolt"]
BOLT_API = ["library.bolt_api:api"]
