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
| `OWNER_DATABASE_URL` (sm_owner; needed by migrate, backups, worker, ensure-partitions; not given to the api service) | unset |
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

## Phase 1 acceptance check

```bash
bash scripts/e2e.sh
```

Proves Phase 1 end to end against the real stack. The script starts the development database, recreates `sm_e2e`, migrates it, creates the store, an administrator, a manager and a stock clerk, starts the API (port 8000) and the built web client (port 4173), runs every Playwright spec (including `web/e2e/phase1.spec.ts`, which uses no mocks and imports `web/e2e/fixtures/products.csv`), then takes an encrypted backup and runs `restore-check` on it. It prints `PHASE 1 ACCEPTANCE OK` only if every step passed.

Passwords and the backup key are generated fresh on each run, passed only through environment variables, and removed with the temporary directory on exit; the script stops only the processes it started. It needs Docker, `openssl`, `curl`, Node, npm and uv, and free ports 8000 and 4173. `phase1.spec.ts` is skipped by a plain `npx playwright test` because it needs this stack (it runs only when `E2E_ADMIN_PASSWORD` is set).

## Operations guides

- [Setting up a till](docs/operations/till-setup.md): registering the browser, kiosk printing, drawer, scanner, scale, PINs and the daily routine.
- [Selling on paper when the system is down](docs/operations/manual-sale-procedure.md): the paper slips, typed in later on the Manual sales page.
- [Prices, promotions, members, gift cards and store credit](docs/operations/pricing-and-loyalty.md): promotions, price lists, labels, stickers, points and refunds to store credit.
- [Stock, suppliers and deliveries](docs/operations/stock-and-suppliers.md): suppliers, ordering, receiving on a phone, expiry dates, waste, stock counts and average costs.
- [Installing the server](docs/operations/install.md) and [backup and restore](docs/operations/backup-and-restore.md).
