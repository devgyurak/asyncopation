"""The example project (`examples/api_frameworks`) on a database of its own, with the API of `app.py`."""

from library.settings import DATABASES as EXAMPLE
from library.settings import DEFAULT_AUTO_FIELD, SECRET_KEY, USE_TZ

__all__ = ["DEFAULT_AUTO_FIELD", "SECRET_KEY", "USE_TZ"]

DEBUG = False
ALLOWED_HOSTS = ["*"]
ROOT_URLCONF = "bench.free_threading.urls"
INSTALLED_APPS = [
    "asyncopation",
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django_bolt",
    "library",
]
BOLT_API = ["bench.free_threading.app:api"]
DATABASES = {
    "default": {
        **EXAMPLE["default"],
        "HOST": "postgres",
        "PORT": 5432,
        "NAME": "asyncopation_free_threading",
        "OPTIONS": {
            "pool": {"min_size": 10, "max_size": 10}
        },  # opened before the first timed request
    }
}
LOGGING = {
    "version": 1,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"level": "ERROR", "handlers": ["console"]},
}
