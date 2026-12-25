"""The settings of the example with the database of the tests (`ASYNCOPATION_DB`)."""

from library.settings import *  # noqa: F403

from harness import settings as harness

DEBUG = False
DATABASES = {
    "default": {
        **harness.DATABASES["default"],
        # Not the harness's test database: the example has contrib.auth, whose content types would stay there.
        "TEST": {**harness.DATABASES["default"]["TEST"], "NAME": "test_asyncopation_examples"},
    }
}
