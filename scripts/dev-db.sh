#!/usr/bin/env bash
# Start (or reuse) the PostgreSQL 18 development database in Docker.
set -euo pipefail

NAME=sm-devdb
PORT=54329

if ! docker info >/dev/null 2>&1; then
  echo "Starting docker daemon..."
  (dockerd >/tmp/dockerd.log 2>&1 &)
  for _ in $(seq 1 20); do
    docker info >/dev/null 2>&1 && break
    sleep 1
  done
  docker info >/dev/null 2>&1 || { echo "docker daemon did not start" >&2; exit 1; }
fi

if ! docker container inspect "$NAME" >/dev/null 2>&1; then
  docker run -d --name "$NAME" -p 127.0.0.1:$PORT:5432 \
    -e POSTGRES_HOST_AUTH_METHOD=trust \
    -v sm-devdb-data:/var/lib/postgresql postgres:18 >/dev/null
elif [ "$(docker inspect -f '{{.State.Running}}' "$NAME")" != "true" ]; then
  docker start "$NAME" >/dev/null
fi

for _ in $(seq 1 60); do
  pg_isready -h 127.0.0.1 -p $PORT >/dev/null 2>&1 && break
  sleep 1
done
pg_isready -h 127.0.0.1 -p $PORT >/dev/null || { echo "database not ready" >&2; exit 1; }

echo "postgresql+psycopg://postgres@127.0.0.1:$PORT/postgres"
