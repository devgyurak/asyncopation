# Python 3.14 with and without the GIL. psycopg has no wheel for the free-threaded build, so both build its C
# implementation from source. The versions are those of the results in docs/free-threading.md, not
# of uv.lock: Django 6.1.3 has known vulnerabilities and must not serve anything but this benchmark.
FROM ghcr.io/astral-sh/uv:bookworm-slim
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends gcc libc6-dev libpq-dev wrk curl >/dev/null
ENV UV_PYTHON_INSTALL_DIR=/opt/python
RUN for python in 3.14.3 3.14.3t; do \
      venv=/venv/$(echo $python | sed 's/[.]3//') && uv venv -q --python $python $venv && uv pip install -q --python $venv/bin/python \
        "django==6.1.3" "asgiref==3.13.0" "psycopg==3.3.9" "psycopg-c==3.3.9" "psycopg-pool==3.3.3" "django-bolt==0.14.0" "asyncmy==0.2.18" \
      || exit 1; \
    done
ENV PYTHONPATH=/repo:/repo/src:/repo/examples/api_frameworks PYTHONDONTWRITEBYTECODE=1 \
    DJANGO_SETTINGS_MODULE=bench.free_threading.settings
WORKDIR /repo
USER nobody
