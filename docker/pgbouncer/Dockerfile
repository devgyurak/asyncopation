# PgBouncer for the proxy test services (issue #89), built from the release tarball so the version
# is pinned by this file (version + checksum), not by a community image tag.
#   docker compose --profile proxy build
FROM alpine:3.22 AS build
ARG PGBOUNCER_VERSION=1.26.1
ARG PGBOUNCER_SHA256=00886a2994b4844cd37110970df777772cfc42a74c400522c82fba509a3f42d9
RUN apk add --no-cache build-base pkgconf libevent-dev openssl-dev c-ares-dev curl
RUN curl -fsSLo /tmp/pgbouncer.tar.gz \
        "https://www.pgbouncer.org/downloads/files/${PGBOUNCER_VERSION}/pgbouncer-${PGBOUNCER_VERSION}.tar.gz" \
    && echo "${PGBOUNCER_SHA256}  /tmp/pgbouncer.tar.gz" | sha256sum -c - \
    && mkdir /src && tar -xzf /tmp/pgbouncer.tar.gz -C /src --strip-components=1 \
    && cd /src && ./configure --prefix=/usr/local --with-cares \
    && make -j"$(nproc)" pgbouncer && install -m 0755 pgbouncer /usr/local/bin/pgbouncer

FROM alpine:3.22
RUN apk add --no-cache libevent openssl c-ares \
    && adduser -D -H -s /sbin/nologin pgbouncer
COPY --from=build /usr/local/bin/pgbouncer /usr/local/bin/pgbouncer
USER pgbouncer
EXPOSE 6432
ENTRYPOINT ["/usr/local/bin/pgbouncer"]
