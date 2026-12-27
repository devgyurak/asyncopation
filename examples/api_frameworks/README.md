# The same API with django-modern-rest, django-ninja, django-bolt and adrf

The project behind [docs/guide/api-frameworks.md](../../docs/guide/api-frameworks.md), which explains the code. Uvicorn serves the API
three times: `/modern/books`, `/ninja/books` (documentation at `/ninja/docs`) and `/adrf/books`.

From the root of the repository, with its PostgreSQL (`make db-up`) or your own (`library/settings.py`):

```bash
uv sync --group examples
cd examples/api_frameworks
uv run python -m django migrate --settings library.settings
uv run uvicorn library.asgi:application --reload
```

django-bolt has its own server, with `/bolt/books`:
`uv run python -m django runbolt --settings library.bolt_settings --host 127.0.0.1 --port 8001`.

Add a user and an API key in `uv run python -m django shell --settings library.settings`:

```python
from hashlib import sha256
from secrets import token_urlsafe

from django.contrib.auth.models import User
from library.models import ApiKey

key = token_urlsafe()
ApiKey.objects.create(
    digest=sha256(key.encode()).hexdigest(), user=User.objects.create(username="ada")
)
print(key)  # shown once: only its digest is stored
```

```bash
KEY=<the printed key>
curl -X POST localhost:8000/ninja/books -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"title": "Notes", "author": "Ada Lovelace"}'
curl localhost:8000/adrf/books
```

`tests/e2e/test_api_frameworks.py` and `test_django_bolt.py` run the project on PostgreSQL, MySQL, MariaDB and Oracle (`make test-e2e`).
