"""`settings.py` for the django-bolt server, with the API of `bolt.py`."""

from library import bolt_settings

from tests.support.api_frameworks.settings import *  # noqa: F403

INSTALLED_APPS = bolt_settings.INSTALLED_APPS
BOLT_API = [*bolt_settings.BOLT_API, "tests.support.api_frameworks.bolt:api"]
