"""`python -m tests.support.api_frameworks.database`: creates the example's database unless an earlier run
left it (as `--reuse-db` does), migrates it, and makes sure of one user with an API key. A process of its
own, because the test process runs with the harness's settings."""

from __future__ import annotations

from hashlib import sha256

import django
from django.db import connection

API_KEY = "a-key-for-the-tests"


def prepare() -> None:
    connection.creation.create_test_db(verbosity=0, serialize=False, keepdb=True)
    from django.contrib.auth.models import User
    from library.models import ApiKey

    user, _ = User.objects.get_or_create(username="ada")
    digest = sha256(API_KEY.encode()).hexdigest()
    ApiKey.objects.get_or_create(digest=digest, defaults={"user": user})


if __name__ == "__main__":
    django.setup()
    prepare()
