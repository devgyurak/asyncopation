# Python 3.14 with and without the GIL. psycopg has no wheel for the free-threaded build, so both build its C
# implementation from source. The versions are those of the last run in docs/free-threading.md.
FROM ghcr.io/astral-sh/uv:bookworm-slim
RUN apt-get update -qq && apt-get install -y -qq gcc libc6-dev libpq-dev wrk curl >/dev/null
RUN for python in 3.14 3.14t; do \
      uv venv -q --python $python /venv/$python && uv pip install -q --python /venv/$python/bin/python \
        "django==6.1.4" "asgiref==3.13.0" "psycopg==3.3.11" "psycopg-c==3.3.11" "psycopg-pool==3.3.4" "django-bolt==0.14.0" \
      || exit 1; \
    done
ENV PYTHONPATH=/repo:/repo/src:/repo/examples/api_frameworks PYTHONDONTWRITEBYTECODE=1 \
    DJANGO_SETTINGS_MODULE=bench.free_threading.settings
WORKDIR /repo
