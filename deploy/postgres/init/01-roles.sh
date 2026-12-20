#!/bin/bash
# Runs once, when the data directory is first created (docker-entrypoint-initdb.d).
# Passwords come from the container environment; they are read inside psql with \getenv, so
# they never appear on a command line, are never echoed, and are quoted by psql (:'var').
set -euo pipefail

for v in SM_OWNER_PASSWORD SM_APP_PASSWORD; do
  value="${!v:-}"
  if [ -z "$value" ] || [[ "$value" == CHANGE_ME* ]]; then
    echo "01-roles.sh: $v is unset or still the placeholder; refusing to create roles" >&2
    exit 1
  fi
done

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<'SQL'
\getenv owner_pw SM_OWNER_PASSWORD
\getenv app_pw SM_APP_PASSWORD
SET password_encryption = 'scram-sha-256';
CREATE ROLE sm_owner LOGIN CREATEDB REPLICATION PASSWORD :'owner_pw';
CREATE ROLE sm_app LOGIN PASSWORD :'app_pw';
CREATE DATABASE supermarket OWNER sm_owner;
REVOKE ALL ON DATABASE supermarket FROM PUBLIC;
GRANT CONNECT ON DATABASE supermarket TO sm_app;
SQL

# Authentication. Local (unix socket, inside this container only) is trusted so
# `docker compose exec db psql -U postgres` works. Everything that arrives over the network
# needs scram-sha-256, and only from the compose network ("samenet" = the subnet this
# server is attached to). No remote superuser login. sm_owner may reach any database (the
# restore check creates scratch ones) and use replication (base backups); sm_app only the
# application database.
cat > "$PGDATA/pg_hba.conf" <<'HBA'
local   all             all                                     trust
host    all             all             127.0.0.1/32            scram-sha-256
host    all             all             ::1/128                 scram-sha-256
host    replication     sm_owner        samenet                 scram-sha-256
host    all             sm_owner        samenet                 scram-sha-256
host    supermarket     sm_app          samenet                 scram-sha-256
HBA
