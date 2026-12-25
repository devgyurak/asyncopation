"""Creates the database on the `postgres` service unless it is there, migrates it and seeds 200 books."""

from __future__ import annotations

import django
import psycopg
from django.conf import settings
from django.core.management import call_command
from psycopg import sql


def main() -> None:
    config = settings.DATABASES["default"]
    with psycopg.connect(
        host=config["HOST"],
        user=config["USER"],
        password=config["PASSWORD"],
        dbname="postgres",
        autocommit=True,
    ) as connection:
        found = connection.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", [config["NAME"]]
        ).fetchone()
        if found is None:
            connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(config["NAME"])))
    django.setup()
    call_command("migrate", verbosity=0)
    from django.contrib.auth.models import User
    from library.models import Author, Book

    user, _ = User.objects.get_or_create(username="ada")
    author, _ = Author.objects.get_or_create(name="Ada Lovelace")
    Book.objects.all().delete()
    Book.objects.bulk_create(
        Book(title=f"Book {number}", author=author, added_by=user) for number in range(200)
    )


if __name__ == "__main__":
    main()
