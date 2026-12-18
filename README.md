# Supermarket

Supermarket management system: FastAPI + PostgreSQL 18 back end (`api/`), React front end (later).

## Development database

```bash
scripts/dev-db.sh
```

Starts PostgreSQL 18 in Docker (container `sm-devdb`, `127.0.0.1:54329`, trust auth; starts the Docker daemon if needed). Safe to re-run. Prints the admin URL.

PostgreSQL client tools must be major version 18. In development use the wrappers in `scripts/pg18-bin/` (`pg_dump`, `pg_restore`, `pg_basebackup`), which run from the `postgres:18` image.

## API

```bash
cd api
uv sync
uv run pytest
uv run ruff check .
```

Tests run against a real PostgreSQL. The admin URL comes from `SUPERMARKET_TEST_ADMIN_URL` (default `postgresql+psycopg://postgres@127.0.0.1:54329/postgres`). Each test session creates and drops a throwaway database, and creates the `sm_owner` / `sm_app` roles if missing (they are never dropped).

## Configuration

Environment variables, prefix `SUPERMARKET_`:

| Variable | Default |
| --- | --- |
| `DATABASE_URL` (sm_app, required) | |
| `OWNER_DATABASE_URL` (sm_owner, required) | |
| `SESSION_IDLE_MINUTES` | 60 |
| `SESSION_ABSOLUTE_HOURS` | 12 |
| `LOGIN_MAX_FAILURES` | 5 |
| `LOGIN_LOCKOUT_MINUTES` | 15 |
| `COOKIE_SECURE` | true |
| `MAX_UPLOAD_MB` | 50 |
| `BACKUP_DIR` | /backups |
| `WAL_ARCHIVE_DIR` | /wal-archive |
| `BACKUP_RECIPIENT` (age X25519 public key) | unset |
| `BACKUP_IDENTITY_FILE` | unset |
| `OFFSITE_TARGET` (`file:///...` or `s3://bucket/prefix`) | unset |
| `S3_ENDPOINT_URL` | unset |
| `BACKUP_KEEP_DAILY` | 14 |
| `BACKUP_KEEP_WEEKLY` | 4 |
| `PG_BIN_DIR` | unset |
