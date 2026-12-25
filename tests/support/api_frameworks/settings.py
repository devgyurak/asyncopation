"""The settings of the example with the database of the tests (`ASYNCOPATION_DB`)."""

from library.settings import *  # noqa: F403

from harness import settings as harness
from tests.support.api_frameworks import DATABASE

DEBUG = False
ROOT_URLCONF = "tests.support.api_frameworks.urls"
BOLT_API = ["library.bolt_api:api", "tests.support.api_frameworks.bolt:api"]
DATABASES = {
    "default": {
        **harness.DATABASES["default"],
        "TEST": {**harness.DATABASES["default"]["TEST"], "NAME": DATABASE},
    }
}
