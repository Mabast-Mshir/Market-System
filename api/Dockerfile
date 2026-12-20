# syntax=docker/dockerfile:1
#
# One image for the `api`, `worker`, `migrate` and `keytool` services. The base is
# postgres:18 only so that pg_dump / pg_restore / pg_basebackup match the server's major
# version exactly; the database server in this image is never started.
#
# Behind a TLS-inspecting proxy, build with:
#   docker build --network host --build-arg HTTPS_PROXY=... --secret id=extra_ca,src=/path/ca.crt
# The CA is only mounted during the download steps; it never lands in a layer.
FROM postgres:18

ARG UV_VERSION=0.14.0
# x86_64 only (the checksum below is for this archive).
ADD --checksum=sha256:5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9 \
    https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-unknown-linux-gnu.tar.gz \
    /tmp/uv.tar.gz
RUN tar -xzf /tmp/uv.tar.gz -C /usr/local/bin --strip-components=1 \
        uv-x86_64-unknown-linux-gnu/uv uv-x86_64-unknown-linux-gnu/uvx \
    && rm /tmp/uv.tar.gz

ENV UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1

RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export SSL_CERT_FILE=/run/secrets/extra_ca; fi; \
    uv python install --no-bin 3.14

WORKDIR /app
COPY pyproject.toml uv.lock .python-version alembic.ini ./
COPY src ./src
COPY migrations ./migrations
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export SSL_CERT_FILE=/run/secrets/extra_ca; fi; \
    UV_PYTHON_DOWNLOADS=never uv sync --frozen --no-dev

# The application runs as the image's existing non-root `postgres` user (uid/gid 999), the
# same uid the database server uses. That is deliberate: the WAL archive is written by the
# server's archive_command and read/pruned by the worker, and the same uid needs no shared
# group or chmod games on the volume. The mount points are created owned by that user here
# because Docker copies a mount point's ownership onto an empty named volume. Code under /app stays root-owned and read-only to it.
# The base image's pg_wrapper picks the PostgreSQL 18 client tools from PATH.
RUN mkdir -p /backups /wal-archive /identity \
    && chown postgres:postgres /backups /wal-archive /identity \
    && chmod 700 /identity
ENV PATH=/app/.venv/bin:$PATH \
    SUPERMARKET_PG_BIN_DIR=/usr/lib/postgresql/18/bin \
    UV_PYTHON_DOWNLOADS=never
USER postgres
# The base image's entrypoint starts a database server; this image never does.
ENTRYPOINT []
STOPSIGNAL SIGTERM
CMD ["supermarket", "--help"]
