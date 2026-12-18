# Phase 1 — Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The foundation of the supermarket system. When it is finished, a manager can log in, import a product list, set prices, and see stock, and backup and restore are proven to work.

**Architecture:**
- **API:** a FastAPI service over PostgreSQL. Each feature has its own folder: `auth`, `audit`, `catalogue`, `pricing`, `stock` and `ops`.
- **Rules:** pure business rules live in modules with no database or web imports. Services hold the SQLAlchemy work.
- **Back office:** a React single-page app that uses the API.
- **Worker:** a background process that runs backups and maintenance on a schedule.
- **Deployment:** Docker Compose wraps the whole stack, with Caddy serving it over HTTPS.

**Tech Stack:**
- **Python 3.14:** FastAPI, SQLAlchemy 2 (sync, psycopg 3), Alembic, pydantic-settings, argon2-cffi, Typer, APScheduler 3.x, pyrage, boto3.
- **Python tests:** pytest, Hypothesis and moto.
- **Database:** PostgreSQL 18 with pg_trgm.
- **Front end:** Node.js 26, TypeScript, React, Vite, react-router, TanStack Query and i18next. Unit tests use Vitest. End-to-end tests use Playwright.
- **Deployment:** Caddy and Docker Compose.

**Spec:** `docs/superpowers/specs/2026-12-18-supermarket-system-design.md`. Phase 1 is in §12. This plan cites spec sections as §n.

## Global Constraints

- Python `>=3.14` (the standard library's `uuid.uuid7()` is used); PostgreSQL `18`; Node.js `>=26`.
- PostgreSQL client tools (`pg_dump`, `pg_restore`, `pg_basebackup`) must be major version 18. This workspace only has version 16 tools natively, so in development they run from the `postgres:18` image through the wrappers in `scripts/pg18-bin/`. In the deployed image they are native (Task 14).
- **Money:** integers in the currency's minor unit, never floats. Columns and JSON fields that hold money end in `_minor`. Currency exponent is 0, 2 or 3 (§6.1, §14.3).
- **IDs:** every record's primary key is a UUIDv7 from `supermarket.core.ids.uuid7()` (§6.7).
- **Time:**
  - Timestamps are `timestamptz` and stored in UTC.
  - Code gets "now" only from the injected `Clock`. It never calls `datetime.now()` directly (§6.6).
- **Rules modules** (`core/money.py`, `catalogue/barcodes.py`, `catalogue/csv_io.py`, `pricing/rules.py`, `stock/rules.py`, `ops/retention.py`) import nothing from SQLAlchemy, FastAPI or psycopg (§5.1).
- **Permissions:** every endpoint that isn't public declares a permission through `require(...)`. No check exists only in the browser (§6.5).
- **Audit:** every sensitive action writes an audit entry through `audit.service.record` in the same transaction as the change (§6.4).
- **Database roles:**
  - The runtime database role is `sm_app`. It has `SELECT, INSERT` only on `audit_log` and `stock_movements`.
  - On `prices`, `sm_app` may update only the `cancelled_at` and `cancelled_by` columns. It never deletes.
  - Migrations and maintenance run as `sm_owner` (§6.3, §6.4, §9).
- **API conventions:**
  - The API lives under `/api`.
  - Every error body is `{"error": {"code": str, "message": str, "details": object | null}}`.
- **Cards:** no card data is stored anywhere (§2).
- **Web:**
  - Every user-facing string goes through i18next.
  - CSS uses logical properties only (`margin-inline-start`, `inset-inline-end`, `text-align: start`), never physical left or right (§11).
- **Commits:** every commit message ends with these two lines:
  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_01Fx4Chj3NPAfBjzMxpdzAiv
  ```
- **Test database:** Python tests run against a real PostgreSQL. The admin URL comes from `SUPERMARKET_TEST_ADMIN_URL`, which defaults to `postgresql+psycopg://postgres@127.0.0.1:54329/postgres` (PostgreSQL 18 in Docker, started by `scripts/dev-db.sh`).

## Review Focus

These are the inputs most likely to hurt a real shop that the spec implies but doesn't spell out. Each one has a test in the task named.

1. **A UPC-A barcode scanned as 12 digits must find a product registered under its 13-digit EAN form, and the reverse too.** Scanners and supplier files disagree on the leading zero. → Task 8 `test_lookup_upc_matches_ean_registration`.
2. **A product CSV saved by Excel must import correctly.** Excel adds a UTF-8 byte-order mark, uses `;` delimiters, CRLF line endings and decimal commas. → Task 11 `test_parses_excel_style_semicolon_bom_crlf_decimal_comma`.
3. **A barcode that appears twice in an import file, or already belongs to a different product, rejects the whole import with line numbers, and nothing is written.** → Task 11 `test_duplicate_barcode_in_file_reported` and `test_barcode_owned_by_other_product_rejected`.
4. **A user deactivated while logged in loses access on their very next request.** They don't keep access until their session expires. → Task 5 `test_deactivated_user_session_rejected`.
5. **If the worker is down long enough that rows land in a table's default partition, creating that month's partition later still succeeds and moves the rows.** → Task 3 `test_rows_in_default_partition_move_when_partition_created`.

---

## File Structure

```
supermarket/
  README.md                         dev setup, commands
  .gitignore  .env.example  docker-compose.yml
  scripts/dev-db.sh                 PostgreSQL 18 in Docker on :54329
  scripts/pg18-bin/                 pg_dump, pg_restore, pg_basebackup run from the postgres:18 image
  scripts/e2e.sh                    phase-1 acceptance run
  deploy/Caddyfile
  deploy/postgres/init/01-roles.sh
  docs/operations/install.md
  docs/operations/backup-and-restore.md
  api/
    pyproject.toml  uv.lock  alembic.ini  Dockerfile
    migrations/env.py  migrations/helpers.py  migrations/versions/000N_*.py
    src/supermarket/
      app.py            create_app()
      cli.py            Typer CLI
      core/  settings.py db.py ids.py clock.py money.py errors.py context.py partitions.py
      audit/ models.py service.py
      stores/ models.py service.py
      auth/  permissions.py models.py passwords.py service.py deps.py routes.py admin_routes.py
      pricing/ rules.py models.py tax_service.py tax_routes.py service.py routes.py
      catalogue/ barcodes.py models.py service.py routes.py csv_io.py importer.py import_routes.py
      stock/ rules.py models.py service.py routes.py ledger_check.py
      ops/ backup.py targets.py retention.py restore_check.py jobs.py worker.py routes.py
    tests/  conftest.py factories.py  test_<feature>_*.py
  web/
    package.json vite.config.ts tsconfig.json index.html Dockerfile playwright.config.ts
    src/main.tsx src/app/{App,Shell,AuthProvider}.tsx
    src/api/{client.ts,openapi.json,schema.ts}
    src/i18n/{index.ts,locales/en.json}  src/lib/format.ts  src/styles/*.css
    src/features/{auth,products,import,stock,users,ops}/...
    e2e/phase1.spec.ts  e2e/fixtures/products.csv
```

---

### Task 1: Project skeleton, settings, database access, test harness

**Files:**
- Create: `README.md`, `.gitignore`, `scripts/dev-db.sh`, `scripts/pg18-bin/{pg_dump,pg_restore,pg_basebackup}`, `api/.python-version`
- Create: `api/pyproject.toml`, `api/alembic.ini`, `api/migrations/env.py`, `api/migrations/helpers.py`
- Create: `api/src/supermarket/__init__.py`, `api/src/supermarket/app.py`, `api/src/supermarket/core/settings.py`, `api/src/supermarket/core/db.py`
- Test: `api/tests/conftest.py`, `api/tests/test_health.py`

**Interfaces:**
- Produces:
  - `Settings` (pydantic-settings, `env_prefix="SUPERMARKET_"`). Fields:
    - `database_url: str` (sm_app)
    - `owner_database_url: str` (sm_owner)
    - `session_idle_minutes: int = 60`
    - `session_absolute_hours: int = 12`
    - `login_max_failures: int = 5`
    - `login_lockout_minutes: int = 15`
    - `cookie_secure: bool = True`
    - `max_upload_mb: int = 50`
    - `backup_dir: Path = Path("/backups")`
    - `wal_archive_dir: Path = Path("/wal-archive")`
    - `backup_recipient: str | None = None` (an age X25519 public key)
    - `backup_identity_file: Path | None = None`
    - `offsite_target: str | None = None` (`file:///…` or `s3://bucket/prefix`)
    - `s3_endpoint_url: str | None = None`
    - `backup_keep_daily: int = 14`
    - `backup_keep_weekly: int = 4`
    - `pg_bin_dir: Path | None = None`
  - `core/db.py`:
    - `make_engine(url: str) -> Engine`
    - `get_session(request: Request) -> Iterator[Session]`: commits on success and rolls back on exception, using the engine stored on `app.state.engine`.
    - `libpq_url(sqlalchemy_url: str) -> str`: strips `+psycopg`.
  - `create_app(settings: Settings) -> FastAPI` exposes `GET /api/health` → `{"status": "ok", "database": "ok"}`, and 503 with `"database": "unavailable"` when `select 1` fails.
  - `migrations/helpers.py`: `grant_app(table: str, privileges: str = "SELECT, INSERT, UPDATE, DELETE") -> None`. The app role name comes from the Alembic config option `app_role`, which defaults to `sm_app`.
  - Test fixtures in `conftest.py`, which every later task uses:
    - `db_urls` (session): creates database `sm_test_<8 hex>` owned by `sm_owner`, creates roles `sm_owner` (LOGIN CREATEDB REPLICATION) and `sm_app` (LOGIN) if they're missing, runs `alembic upgrade head` as owner, yields `DbUrls(owner, app, name)`, and drops the database at the end.
    - `owner_engine`, `app_engine` (session).
    - `db` (function): an `sm_app` connection in an outer transaction, with a `Session(bind=conn, join_transaction_mode="create_savepoint")`. Rolled back after the test.
    - `settings` (function): a `Settings` built from `db_urls`, with `cookie_secure=False`.
    - `client` (function): a `TestClient(create_app(settings))` with `get_session` overridden to yield `db`.

- [ ] **Step 1: Write `scripts/dev-db.sh`**

It runs PostgreSQL 18 in Docker:
- If `docker info` fails, it starts the daemon (`dockerd` in the background) and waits up to 20 seconds.
- If container `sm-devdb` doesn't exist, it runs `docker run -d --name sm-devdb -p 127.0.0.1:54329:5432 -e POSTGRES_HOST_AUTH_METHOD=trust -v sm-devdb-data:/var/lib/postgresql postgres:18`. If it exists but is stopped, it starts it.
- It waits for `pg_isready -h 127.0.0.1 -p 54329`, prints the URL, and exits with status 0. Running it again changes nothing.

Also write the three wrappers in `scripts/pg18-bin/`. Each is `exec docker run --rm -i --network host postgres:18 <tool> "$@"`, so standard input and output pass straight through. Make them executable.

Run: `scripts/dev-db.sh && psql postgresql://postgres@127.0.0.1:54329/postgres -Atc 'show server_version' && scripts/pg18-bin/pg_dump --version`
Expected: a server version starting `18.` and `pg_dump (PostgreSQL) 18.`

- [ ] **Step 2: Create `api/pyproject.toml` and `api/.python-version`**

`.python-version` holds `3.14`, and `requires-python = ">=3.14"`. Package `supermarket` lives under `src/`. Runtime dependencies:
- `fastapi>=0.115`
- `uvicorn[standard]>=0.32`
- `sqlalchemy>=2.0.36`
- `psycopg[binary]>=3.2`
- `alembic>=1.14`
- `pydantic-settings>=2.6`
- `argon2-cffi>=23.1`
- `typer>=0.15`
- `apscheduler>=3.11,<4`
- `pyrage>=1.2`
- `boto3>=1.35`
- `python-multipart>=0.0.20`

Dev dependency group: `pytest>=8.3`, `hypothesis>=6.120`, `httpx>=0.28`, `moto[s3]>=5.0`, `ruff>=0.8`.

Console script: `supermarket = "supermarket.cli:app"`. Pytest settings: `testpaths=["tests"]`, markers `slow` and `concurrency`.

Run: `cd api && uv sync`
Expected: the environment is created and `uv.lock` is written.

- [ ] **Step 3: Write the failing tests**

```python
# api/tests/test_health.py
from sqlalchemy import text

def test_health_reports_database_ok(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "database": "ok"}

def test_tests_run_as_app_role(db):
    assert db.execute(text("select current_user")).scalar_one() == "sm_app"
```

- [ ] **Step 4: Run and confirm failure**

Run: `cd api && uv run pytest tests/test_health.py -v`
Expected: FAIL (ImportError on `supermarket.app`, or missing fixtures).

- [ ] **Step 5: Implement**

Implement `Settings`, `core/db.py`, `create_app`, `alembic.ini`, `migrations/env.py` (takes its URL from `-x url=` or `config.attributes["url"]`; there are no versions yet), `migrations/helpers.py` and `tests/conftest.py`, all as given in Interfaces.

- [ ] **Step 6: Run and confirm pass**

Run: `cd api && uv run pytest -v && uv run ruff check .`
Expected: 2 passed; ruff is clean.

- [ ] **Step 7: Write `README.md`**

It covers starting the dev database, `uv sync`, running the tests, and the `SUPERMARKET_*` variables. Then commit:

```bash
git add README.md .gitignore scripts/dev-db.sh api
git commit -m "Add API skeleton, settings, database access and test harness"
```

---

### Task 2: Core primitives — IDs, clock, money, errors

**Files:**
- Create: `api/src/supermarket/core/{ids,clock,money,errors}.py`
- Modify: `api/src/supermarket/app.py` (register the error handlers)
- Test: `api/tests/test_core_ids.py`, `test_core_money.py`, `test_core_errors.py`

**Interfaces:**
- Produces:
  - `uuid7() -> uuid.UUID`: returns the standard library's `uuid.uuid7()` (RFC 9562 version 7, monotonic within one process). It is wrapped here so the whole codebase takes IDs from one place.
  - `Clock` (Protocol) with `now() -> datetime`, which is aware and in UTC. Two implementations:
    - `SystemClock`.
    - `FixedClock(at: datetime)`, with `advance(delta: timedelta) -> None` and `set(at: datetime) -> None`.
  - `get_clock(request) -> Clock`: a FastAPI dependency that returns `app.state.clock`. `create_app(settings, *, clock: Clock | None = None)` sets it, defaulting to `SystemClock()`.
  - `InvalidAmount(ValueError)`.
  - `parse_amount(text: str, exponent: int) -> int`. The rules:
    - Every Unicode decimal digit is normalised to ASCII, so Arabic-Indic digits are accepted.
    - Exactly one decimal separator is allowed, from `.`, `,` and `٫` (U+066B).
    - Thousands separators, signs, exponent notation and inner spaces are rejected. Surrounding whitespace is stripped.
    - Fraction digits beyond `exponent` are accepted only if they are all zeros.
    - The empty string is rejected.
  - `format_amount(minor: int, exponent: int) -> str`: a plain ASCII string with `.` as the separator, for example `"12.50"`.
  - `DomainError(Exception)` with class attributes `code: str` and `status: int`, and `__init__(self, message: str, *, code: str | None = None, details: dict | None = None)`. Subclasses:

    | Class | Code | Status |
    |---|---|---|
    | `NotFound` | `"not_found"` | 404 |
    | `Conflict` | `"conflict"` | 409 |
    | `ValidationFailed` | `"validation_failed"` | 422 |
    | `PermissionDenied` | `"forbidden"` | 403 |
    | `NotAuthenticated` | `"not_authenticated"` | 401 |

  - The handler renders every error in the Global Constraints shape. FastAPI's `RequestValidationError` is rendered as 422 with code `"invalid_request"` and `details` set to the error list.

- [ ] **Step 1: Write the failing tests**

```python
# test_core_ids.py
def test_uuid7_version_and_order():
    ids = [uuid7() for _ in range(2000)]
    assert all(i.version == 7 for i in ids)
    assert ids == sorted(ids) and len(set(ids)) == 2000

# test_core_money.py
@pytest.mark.parametrize("text,exp,expected", [
    ("12.50", 2, 1250), ("12,5", 2, 1250), ("12", 2, 1200), (" 0 ", 2, 0),
    ("1500", 0, 1500), ("1500.00", 0, 1500), ("1.250", 3, 1250),
    ("١٢٫٥٠", 2, 1250),
])
def test_parse_amount_accepts(text, exp, expected):
    assert parse_amount(text, exp) == expected

@pytest.mark.parametrize("text,exp", [
    ("", 2), ("-1", 2), ("1,234.50", 2), ("12.505", 2), ("12.5", 0),
    ("abc", 2), ("1e3", 2), ("1 000", 2), ("1..2", 2),
])
def test_parse_amount_rejects(text, exp):
    with pytest.raises(InvalidAmount):
        parse_amount(text, exp)

@given(st.integers(min_value=0, max_value=10**15), st.sampled_from([0, 2, 3]))
def test_format_parse_round_trip(n, exp):
    assert parse_amount(format_amount(n, exp), exp) == n

def test_format_amount_examples():
    assert format_amount(1250, 2) == "12.50"
    assert format_amount(5, 2) == "0.05"
    assert format_amount(1500, 0) == "1500"
    assert format_amount(1, 3) == "0.001"

# test_core_errors.py — mounts a throwaway route on create_app(settings) that raises NotFound("x")
def test_domain_error_shape(client_with_raising_route):
    r = client_with_raising_route.get("/api/_raise")
    assert r.status_code == 404
    assert r.json() == {"error": {"code": "not_found", "message": "x", "details": None}}
```

- [ ] **Step 2: Run and confirm failure**

Run: `cd api && uv run pytest tests/test_core_ids.py tests/test_core_money.py tests/test_core_errors.py -v`
Expected: FAIL with ImportError.

- [ ] **Step 3: Implement the four modules and register the handlers in `create_app`**

- [ ] **Step 4: Run and confirm pass**

Run: `cd api && uv run pytest -v`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api && git commit -m "Add UUIDv7, clock, money parsing and domain errors"
```

---

### Task 3: Stores, audit log, monthly partitions

**Files:**
- Create: `api/src/supermarket/core/context.py`, `core/partitions.py`, `stores/models.py`, `stores/service.py`, `audit/models.py`, `audit/service.py`
- Create: `api/migrations/versions/0001_stores_audit.py`
- Create: `api/tests/factories.py`
- Test: `api/tests/test_audit.py`, `api/tests/test_partitions.py`

**Interfaces:**
- Consumes: `uuid7`, `Clock` (Task 2); `grant_app` (Task 1).
- Produces:
  - `Actor(user_id: UUID | None, label: str, source: str)`, a frozen dataclass. `source` is one of `"backoffice"`, `"cli"` or `"worker"`.
  - `Ctx(session: Session, clock: Clock, actor: Actor, store_id: UUID | None, permissions: frozenset[str] = frozenset())`, a frozen dataclass.
  - `Store` model, table `stores`, with these fields:
    - `id`
    - `code` (unique)
    - `name`
    - `timezone` (IANA name, validated with `zoneinfo`)
    - `business_day_cutoff` (`time`, default 04:00)
    - `currency_code` (3 letters)
    - `currency_exponent` (`smallint`, check 0–3)
    - `prices_include_tax` (bool)
    - `default_locale` (default `"en"`)
    - `created_at`
  - `stores.service.create_store(ctx: Ctx, *, code, name, timezone, currency_code, currency_exponent, prices_include_tax, default_locale="en", business_day_cutoff=time(4)) -> Store`. It audits `store.created`.
  - `stores.service.get_store(session, store_id) -> Store`.
  - `audit.service.record(ctx: Ctx, *, action: str, entity_type: str, entity_id: UUID | str, before: dict | None = None, after: dict | None = None, reason: str | None = None) -> UUID`. It converts UUID, datetime, date and time values to JSON strings. `occurred_at` comes from `ctx.clock.now()`.
  - Table `audit_log`, partitioned `BY RANGE (occurred_at)`:
    - Primary key: `(id, occurred_at)`.
    - Columns: `store_id`, `actor_user_id`, `actor_label`, `source`, `action`, `entity_type`, `entity_id` (text), `before` (jsonb), `after` (jsonb) and `reason`.
    - Indexes: `(entity_type, entity_id)`, `(actor_user_id, occurred_at)` and `(occurred_at)`.
    - A default partition named `audit_log_default`.
    - Privileges: `sm_app` has `SELECT, INSERT` only.
  - `core/partitions.py`:
    - `PARTITIONED_TABLES: tuple[str, ...]`, which is `("audit_log",)` for now. Task 10 appends `"stock_movements"`.
    - `ensure_monthly_partitions(conn: Connection, table: str, *, start: date, through: date) -> list[str]`. It creates `{table}_pYYYYMM` for each month from `start` through `through`, is idempotent, and returns the names it created.
    - If `{table}_default` holds rows in a month being created, it moves them in the same transaction. It creates the new table standalone, moves the rows out of the default partition with `DELETE … RETURNING`, then attaches the table. This must run as `sm_owner`.
  - The migration calls `ensure_monthly_partitions` for the current month through 3 months ahead.
  - `tests/factories.py`:
    - `system_ctx(db, clock, store_id=None) -> Ctx`, with actor `Actor(None, "test", "cli")`.
    - `make_store(db, clock, **overrides) -> Store`. Defaults: code `MAIN`, timezone `Asia/Baghdad`, currency `USD`, exponent 2, prices include tax.
  - Conftest adds a `clock` fixture: `FixedClock(datetime(2026, 12, 18, 10, 0, tzinfo=UTC))`, which `client` also uses.

- [ ] **Step 1: Write the failing tests**

```python
# test_audit.py
def test_record_persists_entry(db, clock):
    store = make_store(db, clock)
    ctx = system_ctx(db, clock, store.id)
    entry_id = audit.record(ctx, action="test.done", entity_type="thing", entity_id="t1",
                            before={"a": 1}, after={"a": 2}, reason="because")
    row = db.execute(select(AuditLog).where(AuditLog.id == entry_id)).scalar_one()
    assert (row.action, row.before, row.after, row.reason, row.store_id) == \
           ("test.done", {"a": 1}, {"a": 2}, "because", store.id)

def test_store_created_is_audited(db, clock):
    store = make_store(db, clock)
    assert db.scalar(select(func.count()).select_from(AuditLog)
                     .where(AuditLog.action == "store.created", AuditLog.entity_id == str(store.id))) == 1

@pytest.mark.parametrize("sql", ["update audit_log set reason = 'x'", "delete from audit_log"])
def test_app_role_cannot_modify_audit_log(db, sql):
    with pytest.raises(ProgrammingError, match="permission denied"):
        db.execute(text(sql))

def test_invalid_timezone_rejected(db, clock):
    with pytest.raises(ValidationFailed):
        make_store(db, clock, timezone="Mars/Olympus")

# test_partitions.py — uses an owner connection inside a transaction that is rolled back
def test_ensure_partitions_idempotent(owner_conn):
    first = ensure_monthly_partitions(owner_conn, "audit_log", start=date(2031, 1, 1), through=date(2031, 3, 1))
    assert first == ["audit_log_p203101", "audit_log_p203102", "audit_log_p203103"]
    assert ensure_monthly_partitions(owner_conn, "audit_log", start=date(2031, 1, 1), through=date(2031, 3, 1)) == []

def test_rows_in_default_partition_move_when_partition_created(owner_conn):
    owner_conn.execute(text("insert into audit_log (id, occurred_at, actor_label, source, action, entity_type, entity_id) "
                            "values (gen_random_uuid(), '2031-05-10T00:00Z', 't', 'cli', 'x', 'y', 'z')"))
    assert owner_conn.scalar(text("select count(*) from audit_log_default")) == 1
    ensure_monthly_partitions(owner_conn, "audit_log", start=date(2031, 5, 1), through=date(2031, 5, 1))
    assert owner_conn.scalar(text("select count(*) from audit_log_default")) == 0
    assert owner_conn.scalar(text("select count(*) from audit_log_p203105")) == 1
```

Add an `owner_conn` fixture to conftest: an owner connection whose outer transaction is rolled back. DDL is transactional in PostgreSQL, so the rollback removes the test partitions too.

- [ ] **Step 2: Run and confirm failure**

Run: `cd api && uv run pytest tests/test_audit.py tests/test_partitions.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement the models, services, partitions module and migration `0001_stores_audit`**

`stores` gets the full grant. `audit_log` gets `grant_app("audit_log", "SELECT, INSERT")`.

- [ ] **Step 4: Run and confirm pass**

Run: `cd api && uv run pytest -v`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api && git commit -m "Add stores, append-only partitioned audit log"
```

---

### Task 4: Users, roles, permissions, passwords, bootstrap

**Files:**
- Create: `api/src/supermarket/auth/{permissions,models,passwords,service}.py`, `api/src/supermarket/cli.py`
- Create: `api/migrations/versions/0002_auth.py`
- Modify: `api/tests/factories.py`
- Test: `api/tests/test_auth_users.py`

**Interfaces:**
- Consumes: `Ctx`, `record`, `create_store` (Task 3); `ValidationFailed` and `Conflict` (Task 2).
- Produces:
  - `Permission(StrEnum)` with these values:
    - `CATALOGUE_VIEW="catalogue.view"`
    - `CATALOGUE_EDIT="catalogue.edit"`
    - `CATALOGUE_IMPORT="catalogue.import"`
    - `PRICES_EDIT="prices.edit"`
    - `TAX_MANAGE="tax.manage"`
    - `STOCK_VIEW="stock.view"`
    - `STOCK_RECORD_WASTE="stock.record_waste"`
    - `STOCK_ADJUST="stock.adjust"`
    - `USERS_MANAGE="users.manage"`
    - `ROLES_MANAGE="roles.manage"`
    - `AUDIT_VIEW="audit.view"`
    - `SETTINGS_MANAGE="settings.manage"`
  - `DEFAULT_ROLE_PERMISSIONS: dict[str, frozenset[Permission]]`. This follows §7.1, restricted to phase-1 permissions:

    | Role | Permissions |
    |---|---|
    | `cashier` | catalogue.view |
    | `supervisor` | catalogue.view, stock.view |
    | `stock_clerk` | catalogue.view, stock.view, stock.record_waste |
    | `manager` | catalogue.view/edit/import, prices.edit, stock.view/record_waste/adjust, audit.view |
    | `admin` | every Permission |

  - `PROTECTED_ADMIN_PERMISSIONS = frozenset({USERS_MANAGE, ROLES_MANAGE})`.
  - Tables:
    - `roles(code pk, name)`
    - `role_permissions(role_code, permission, pk both)`
    - `users`, with columns:
      - `id`
      - `store_id`
      - `username` (stored lowercase, unique)
      - `display_name`
      - `password_hash`
      - `role_code` (foreign key to `roles`)
      - `is_active`
      - `failed_login_count`
      - `locked_until`
      - `password_changed_at`
      - `created_at`
  - Migration `0002` seeds the roles and `DEFAULT_ROLE_PERMISSIONS`.
  - `passwords.py`:
    - `hash_password(plain: str) -> str` (Argon2id with argon2-cffi defaults)
    - `verify_password(hashed: str, plain: str) -> bool`
    - `needs_rehash(hashed: str) -> bool`
    - `validate_password_policy(plain: str, *, username: str) -> None`. It raises `ValidationFailed(code="weak_password")` when the password is shorter than 10 characters, longer than 256, or equal to the username in any case.
  - `service.create_user(ctx, *, username: str, display_name: str, password: str, role_code: str) -> User`. It raises `Conflict(code="username_taken")` and `ValidationFailed(code="unknown_role")`, and audits `user.created` with `after` excluding the hash.
  - `service.permissions_for_role(session, role_code) -> frozenset[str]`.
  - `service.bootstrap(ctx, *, store: dict, admin_username, admin_display_name, admin_password) -> tuple[Store, User]`. It raises `Conflict(code="already_initialised")` if any store exists.
  - CLI `supermarket init` has the options `--store-code`, `--store-name`, `--timezone`, `--currency`, `--exponent`, `--prices-include-tax/--prices-exclude-tax`, `--locale`, `--admin-username` and `--admin-display-name`. The password comes from `SUPERMARKET_INIT_ADMIN_PASSWORD`, or from a hidden prompt. The CLI also has `supermarket migrate`, which runs `alembic upgrade head` as owner.
  - Factories: `make_user(db, clock, store, *, role_code="manager", username=None, password="correct horse battery") -> User`.

- [ ] **Step 1: Write the failing tests**

```python
def test_default_roles_seeded(db):
    assert "prices.edit" in permissions_for_role(db, "manager")
    assert "prices.edit" not in permissions_for_role(db, "cashier")
    assert permissions_for_role(db, "admin") == {p.value for p in Permission}

def test_password_hash_is_argon2id():
    h = hash_password("correct horse battery")
    assert h.startswith("$argon2id$")
    assert verify_password(h, "correct horse battery") and not verify_password(h, "wrong")

@pytest.mark.parametrize("pw", ["short", "x" * 257, "Alice12345"])
def test_password_policy_rejects(pw):
    with pytest.raises(ValidationFailed) as e:
        validate_password_policy(pw, username="alice12345")
    assert e.value.code == "weak_password"

def test_username_lowercased_and_unique(db, clock):
    store = make_store(db, clock)
    u = make_user(db, clock, store, username="Alice")
    assert u.username == "alice"
    with pytest.raises(Conflict) as e:
        make_user(db, clock, store, username="ALICE")
    assert e.value.code == "username_taken"

def test_user_created_audit_has_no_hash(db, clock):
    store = make_store(db, clock); u = make_user(db, clock, store)
    entry = db.execute(select(AuditLog).where(AuditLog.action == "user.created")).scalar_one()
    assert entry.entity_id == str(u.id) and "password_hash" not in entry.after

STORE_ARGS = dict(code="MAIN", name="Main store", timezone="Asia/Baghdad", currency_code="USD",
                  currency_exponent=2, prices_include_tax=True)

def test_bootstrap_refuses_second_run(db, clock):
    bootstrap(system_ctx(db, clock), store=STORE_ARGS, admin_username="admin",
              admin_display_name="Admin", admin_password="correct horse battery")
    with pytest.raises(Conflict) as e:
        bootstrap(system_ctx(db, clock), store=STORE_ARGS, admin_username="admin2",
                  admin_display_name="A2", admin_password="correct horse battery")
    assert e.value.code == "already_initialised"
```

- [ ] **Step 2: Run and confirm failure**

Run: `cd api && uv run pytest tests/test_auth_users.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement the permissions, models, passwords, service, migration `0002_auth` and the `init` and `migrate` CLI commands**

- [ ] **Step 4: Run and confirm pass**

Run: `cd api && uv run pytest -v`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api && git commit -m "Add users, roles, permissions and bootstrap"
```

---

### Task 5: Login, sessions, lockout, permission enforcement

**Files:**
- Create: `api/src/supermarket/auth/deps.py`, `api/src/supermarket/auth/routes.py`
- Modify: `api/src/supermarket/auth/{models,service}.py`, `app.py`
- Create: `api/migrations/versions/0003_sessions.py`
- Test: `api/tests/test_auth_login.py`

**Interfaces:**
- Consumes: `User`, `verify_password`, `permissions_for_role` (Task 4); `Ctx`, `Actor` (Task 3); `get_clock` (Task 2); `get_session` (Task 1).
- Produces:
  - Table `sessions`:
    - Columns: `id`, `token_hash` (`bytea`, unique, SHA-256 of the raw token), `user_id`, `created_at`, `last_seen_at`, `expires_at` and `revoked_at`.
  - `LoginResult(ok: bool, token: str | None, user: User | None)`.
  - `service.login(session, clock, settings, *, username, password) -> LoginResult`. It never raises for bad credentials:
    - **Failure:** increments `failed_login_count`. When the count reaches `login_max_failures`, it sets `locked_until = now + lockout` and audits `auth.account_locked`.
    - **Locked account:** fails even with the correct password.
    - **Success:** resets the count, creates a session with a 32-byte `secrets.token_urlsafe` token, and sets `expires_at = now + session_absolute_hours`.
    - **Unknown username:** runs `verify_password` against a fixed dummy hash, so the response time is the same.
  - `service.authenticate(session, clock, settings, token: str) -> User`. It raises `NotAuthenticated` if the token is unknown, revoked, past `expires_at`, idle longer than `session_idle_minutes`, or the user is inactive. It updates `last_seen_at` only when the stored value is at least 60 seconds old.
  - `service.revoke_user_sessions(session, clock, user_id) -> int`.
  - `deps.current_ctx(request, session=Depends(get_session), clock=Depends(get_clock)) -> Ctx`:
    - Reads cookie `sm_session` and authenticates.
    - Builds `Ctx` with `actor=Actor(user.id, user.username, "backoffice")`, `store_id=user.store_id`, and `permissions` from the user's role. Permissions are reloaded on every request, so role edits take effect immediately.
  - `deps.require(*perms: Permission) -> Callable[..., Ctx]`: a dependency that returns `Ctx`, or raises `PermissionDenied` if any permission in `perms` is missing.
  - Routes:
    - `POST /api/auth/login` takes `{username, password}`.
      - On success it returns 200 with the `me` body and sets the cookie `sm_session` (HttpOnly, SameSite=Strict, `Secure=settings.cookie_secure`, Path=/api).
      - On failure it returns 401 `invalid_credentials` with the message "Invalid username or password", the same for every cause. It returns a `JSONResponse` rather than raising, so the failure count is committed.
    - `POST /api/auth/logout` revokes the session and clears the cookie.
    - `GET /api/auth/me` returns `{id, username, display_name, role, permissions: [str], store: {id, code, name, currency_code, currency_exponent, default_locale, prices_include_tax, timezone}}`.
  - Conftest adds `login(client, username, password="correct horse battery") -> None` and a factory fixture `client_as(role_code) -> TestClient`, which creates a store if none exists, makes a user, and logs in.

- [ ] **Step 1: Write the failing tests**

```python
def test_login_sets_httponly_cookie_and_me(client, db, clock):
    store = make_store(db, clock); make_user(db, clock, store, username="mia", role_code="manager")
    r = client.post("/api/auth/login", json={"username": "MIA", "password": "correct horse battery"})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert "sm_session=" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie.replace("strict", "Strict")
    me = client.get("/api/auth/me").json()
    assert me["role"] == "manager" and "prices.edit" in me["permissions"] and me["store"]["currency_exponent"] == 2

def test_wrong_password_and_unknown_user_identical(client, db, clock):
    store = make_store(db, clock); make_user(db, clock, store, username="mia")
    a = client.post("/api/auth/login", json={"username": "mia", "password": "nope-nope-nope"})
    b = client.post("/api/auth/login", json={"username": "ghost", "password": "nope-nope-nope"})
    assert a.status_code == b.status_code == 401 and a.json() == b.json()

def test_account_locks_after_five_failures(client, db, clock):
    store = make_store(db, clock); make_user(db, clock, store, username="mia")
    for _ in range(5):
        client.post("/api/auth/login", json={"username": "mia", "password": "wrong-wrong-wrong"})
    assert client.post("/api/auth/login", json={"username": "mia", "password": "correct horse battery"}).status_code == 401
    clock.advance(timedelta(minutes=15))
    assert client.post("/api/auth/login", json={"username": "mia", "password": "correct horse battery"}).status_code == 200

def test_session_idle_timeout(client_as, clock):
    c = client_as("manager"); clock.advance(timedelta(minutes=61))
    assert c.get("/api/auth/me").status_code == 401

def test_session_absolute_lifetime(client_as, clock):
    c = client_as("manager")
    for _ in range(24):
        clock.advance(timedelta(minutes=30)); c.get("/api/auth/me")
    assert c.get("/api/auth/me").status_code == 401

def test_logout_revokes(client_as):
    c = client_as("manager"); c.post("/api/auth/logout")
    assert c.get("/api/auth/me").status_code == 401

def test_deactivated_user_session_rejected(client_as, db):
    c = client_as("manager")
    db.execute(update(User).values(is_active=False))
    assert c.get("/api/auth/me").status_code == 401

def test_require_denies_missing_permission(client_as):
    # Test-only route: GET /api/_needs_prices with Depends(require(Permission.PRICES_EDIT)).
    # It is mounted by the app_with_probe fixture.
    assert client_as("cashier").get("/api/_needs_prices").json()["error"]["code"] == "forbidden"
    assert client_as("manager").get("/api/_needs_prices").status_code == 200
```

- [ ] **Step 2: Run and confirm failure**

Run: `cd api && uv run pytest tests/test_auth_login.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement migration `0003_sessions`, the service functions, `deps.py`, the routes, and the conftest helpers**

- [ ] **Step 4: Run and confirm pass**

Run: `cd api && uv run pytest -v`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api && git commit -m "Add login, sessions, lockout and permission enforcement"
```

---

### Task 6: User and role administration API

**Files:**
- Create: `api/src/supermarket/auth/admin_routes.py`
- Modify: `api/src/supermarket/auth/service.py`, `cli.py`, `app.py`
- Test: `api/tests/test_auth_admin.py`

**Interfaces:**
- Consumes: `require`, `revoke_user_sessions` (Task 5); `create_user`, `PROTECTED_ADMIN_PERMISSIONS` (Task 4).
- Produces:
  - Routes that need `users.manage`:

    | Method and path | Body or response |
    |---|---|
    | `GET /api/users` | list of `{id, username, display_name, role, is_active, locked: bool}` |
    | `POST /api/users` | `{username, display_name, password, role_code}` |
    | `PATCH /api/users/{id}` | `{display_name?, role_code?, is_active?, unlock?: true}` |
    | `POST /api/users/{id}/password` | `{new_password}` |

  - Routes that need `roles.manage`:

    | Method and path | Body or response |
    |---|---|
    | `GET /api/roles` | `[{code, name, permissions}]` |
    | `PUT /api/roles/{code}/permissions` | `{permissions: [str]}` |
    | `GET /api/permissions` | `[str]` |

  - Service rules:
    - Rules that raise `ValidationFailed`:

      | Condition | Error code |
      |---|---|
      | Removing anything in `PROTECTED_ADMIN_PERMISSIONS` from `admin` | `admin_role_protected` |
      | Demoting or deactivating the last active admin | `last_admin` |
      | Users deactivating themselves | `cannot_deactivate_self` |
      | A permission string that isn't a `Permission` | `unknown_permission` |

    - Deactivation and password reset both call `revoke_user_sessions`. `unlock` clears `locked_until` and `failed_login_count`.
    - Audit actions: `user.updated` (before and after, never hashes), `user.password_reset` and `role.permissions_changed`.
  - CLI `supermarket create-user --username --display-name --role` takes its password from `SUPERMARKET_NEW_USER_PASSWORD` or a prompt. It's used by `scripts/e2e.sh`.

- [ ] **Step 1: Write the failing tests**

They cover:
- `test_manager_cannot_list_users` (403)
- `test_admin_creates_user_and_it_can_log_in`
- `test_cannot_strip_protected_permissions_from_admin` (`admin_role_protected`)
- `test_cannot_deactivate_last_admin` (`last_admin`)
- `test_cannot_deactivate_self`
- `test_unknown_permission_rejected`
- `test_permission_change_takes_effect_on_next_request`: remove `catalogue.view` from `cashier`, and the cashier's next request gets 403
- `test_password_reset_revokes_sessions`: the target user's existing client then gets 401
- `test_unlock_clears_lockout`
- `test_role_change_audited_with_before_after`

Each test asserts the status code and `error.code` exactly.

- [ ] **Step 2: Run and confirm failure**

Run: `cd api && uv run pytest tests/test_auth_admin.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement the routes, service functions and `create-user` command**

- [ ] **Step 4: Run and confirm pass**

Run: `cd api && uv run pytest -v`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api && git commit -m "Add user and role administration"
```

---

### Task 7: Tax classes and rates

**Files:**
- Create: `api/src/supermarket/pricing/rules.py`, `pricing/models.py`, `pricing/tax_service.py`, `pricing/tax_routes.py`
- Create: `api/migrations/versions/0004_tax.py`
- Modify: `api/tests/factories.py`
- Test: `api/tests/test_pricing_rules.py`, `api/tests/test_tax.py`

**Interfaces:**
- Produces:
  - `pricing/rules.py` (pure):
    - `parse_percent_bp(text: str) -> int`: percent to basis points, for example `"7.25"` → 725. It accepts 0–100 with at most 2 decimals, using `.` or `,`, and raises `InvalidAmount` otherwise.
    - `RateRow(rate_bp: int, effective_from: datetime, created_at: datetime)`.
    - `rate_at(rows: Sequence[RateRow], at: datetime) -> int | None`: the row with the greatest `effective_from <= at` wins. Ties go to the greatest `created_at`.
  - Tables:
    - `tax_classes(id, code unique, name)`
    - `tax_rates(id, tax_class_id, rate_bp int check 0..10000, effective_from, created_by, created_at)`
    - `sm_app` has `SELECT, INSERT` only on `tax_rates`: rates are scheduled, never edited (§7.9).
  - `tax_service`:
    - `create_tax_class(ctx, *, code, name, rate_percent: str) -> TaxClass`. The first rate takes effect now.
    - `schedule_rate(ctx, code, *, rate_percent: str, effective_from: datetime | None) -> TaxRate`. A `None` start means now. A start earlier than `now - 1s` raises `ValidationFailed(code="effective_in_past")`.
    - `current_rate_bp(session, tax_class_id, at) -> int | None`.
  - Audit actions: `tax_class.created` and `tax_rate.scheduled`.
  - Routes:
    - `GET /api/tax-classes` needs `catalogue.view`. It returns `[{code, name, current_rate_bp, scheduled: [{rate_bp, effective_from}]}]`.
    - `POST /api/tax-classes` and `POST /api/tax-classes/{code}/rates` need `tax.manage`.
  - Factory: `make_tax_class(db, clock, code="STD", rate="15") -> TaxClass`.

- [ ] **Step 1: Write the failing tests**

```python
def test_parse_percent_bp():
    assert parse_percent_bp("7.25") == 725 and parse_percent_bp("0") == 0 and parse_percent_bp("100") == 10000
    for bad in ["100.01", "-1", "7.255", "", "abc"]:
        with pytest.raises(InvalidAmount): parse_percent_bp(bad)

def test_rate_at_boundaries():
    t0 = datetime(2026, 1, 1, tzinfo=UTC); t1 = datetime(2026, 7, 1, tzinfo=UTC)
    rows = [RateRow(1500, t0, t0), RateRow(1000, t1, t0)]
    assert rate_at(rows, t0 - timedelta(seconds=1)) is None
    assert rate_at(rows, t1 - timedelta(microseconds=1)) == 1500
    assert rate_at(rows, t1) == 1000

def test_rate_at_tie_latest_created_wins():
    t = datetime(2026, 1, 1, tzinfo=UTC)
    assert rate_at([RateRow(500, t, t), RateRow(700, t, t + timedelta(seconds=1))], t) == 700
```

The API tests cover:
- `test_scheduled_rate_applies_when_due`, which advances the clock past `effective_from`
- `test_cannot_schedule_rate_in_past`
- `test_manager_cannot_manage_tax` (403)
- `test_rate_change_audited`

- [ ] **Step 2: Run and confirm failure**

Run: `cd api && uv run pytest tests/test_pricing_rules.py tests/test_tax.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run and confirm pass**

Run: `cd api && uv run pytest -v`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api && git commit -m "Add tax classes with scheduled rates"
```

---

### Task 8: Categories, products, barcodes

**Files:**
- Create: `api/src/supermarket/catalogue/{barcodes,models,service,routes}.py`
- Create: `api/migrations/versions/0005_catalogue.py`
- Modify: `api/tests/factories.py`
- Test: `api/tests/test_barcodes.py`, `api/tests/test_catalogue.py`

**Interfaces:**
- Consumes: `TaxClass` (Task 7); `require` and `Ctx` (Tasks 3 and 5); `record` (Task 3).
- Produces:
  - `catalogue/barcodes.py` (pure):
    - `InvalidBarcode(ValueError)` with `.reason: str`.
    - `gtin_check_digit(body: str) -> int`, using the GS1 mod-10 algorithm.
    - `normalise_barcode(raw: str) -> str`. It strips surrounding whitespace, then:
      1. All ASCII digits with length 8, 12, 13 or 14: the check digit must be valid (otherwise `InvalidBarcode("check_digit")`). The code is returned left-padded with zeros to 14 characters, as a GTIN-14.
      2. Anything else matching `^[A-Za-z0-9-]{1,32}$` is returned uppercased, as an internal code.
      3. Anything else raises `InvalidBarcode("format")`.
    - `display_barcode(code: str) -> str`: for a 14-digit numeric code, return `code[6:]` if it starts with `"000000"`, `code[1:]` if it starts with `"0"`, and `code` otherwise. Non-numeric codes come back unchanged.
  - Tables:
    - `categories(id, parent_id null, name jsonb, created_at)`, unique on `(coalesce(parent_id, nil-uuid), lower(name->>default_locale))`. The service enforces this, since the default locale is per store, and enforces a maximum depth of 6.
    - `products`, with columns:
      - `id`
      - `sku` (unique on `lower(sku)`; `^[A-Za-z0-9._-]{1,40}$`)
      - `name` (jsonb `{locale: name}`, which must include the store's `default_locale`)
      - `brand`
      - `category_id`
      - `unit_type` (`each` or `weight`)
      - `tax_class_id`
      - `status` (`active` or `discontinued`)
      - `search_text` (lowercase concatenation of the SKU, every name and the brand, with a GIN `gin_trgm_ops` index)
      - `created_at`, `updated_at`
    - `barcodes(code pk, product_id, created_at)`.
    - The migration runs `create extension if not exists pg_trgm`.
  - Inputs, as Pydantic models:
    - `ProductInput(sku, name: dict[str, str], brand: str | None, category_id: UUID | None, unit_type, tax_class_code, status="active")`.
    - `ProductPatch`, which has the same fields, all optional, except `sku`, which can't be changed.
  - Service:
    - `create_product(ctx, data: ProductInput) -> Product` and `update_product(ctx, product_id, patch: ProductPatch) -> Product`. They raise `Conflict(code="sku_taken")` and `ValidationFailed(code="missing_default_locale_name" | "unknown_tax_class" | "invalid_sku")`, and audit `product.created` or `product.updated`.
    - `add_barcode(ctx, product_id, raw) -> str`. It raises `Conflict(code="barcode_taken", details={"product_id": …})` and `ValidationFailed(code="invalid_barcode", details={"reason": …})`, and audits `barcode.added`. `remove_barcode(ctx, product_id, code)` audits `barcode.removed`.
    - `create_category(ctx, *, parent_id: UUID | None, name: dict[str, str]) -> Category` and `get_or_create_category_path(ctx, path: list[str]) -> Category`. Path matching is on the default-locale name, case-insensitively.
    - `find_by_barcode(session, raw) -> Product | None` returns `None` for an invalid barcode instead of raising.
    - `Page[T](items: list[T], next_cursor: str | None)`.
    - `search_products(session, *, search: str | None, status: str | None, after: str | None, limit: int = 50) -> Page[Product]`:
      - `limit` is at most 200.
      - Results are ordered by `(lower(sku), id)`, with the keyset cursor encoded as opaque base64.
      - If `search` normalises to a barcode that exists, that product alone is returned. Otherwise the search matches a SKU prefix or `search_text ILIKE %term%`.
  - Routes:
    - Need `catalogue.view`: `GET /api/products`, `GET /api/products/{id}`, `GET /api/barcodes/{raw}` and `GET /api/categories` (a flat list with `parent_id`).
    - Need `catalogue.edit`: `POST /api/products`, `PATCH /api/products/{id}`, `POST /api/products/{id}/barcodes {code}`, `DELETE /api/products/{id}/barcodes/{code}` and `POST /api/categories`.
    - The product JSON is `{id, sku, name, brand, category_id, unit_type, tax_class_code, status, barcodes: [display form]}`. Task 9 adds `current_price_minor`.
  - Factory: `make_product(db, clock, store, *, sku="P1", name=None, unit_type="each", barcodes=()) -> Product`.

- [ ] **Step 1: Write the failing tests**

```python
# test_barcodes.py
def test_upc_and_ean_forms_normalise_equal():
    assert normalise_barcode("036000291452") == normalise_barcode("0036000291452") == "00036000291452"

def test_ean8_and_internal_codes():
    assert normalise_barcode("96385074") == "00000096385074"
    assert normalise_barcode(" abc-12 ") == "ABC-12"
    assert normalise_barcode("123456") == "123456"

@pytest.mark.parametrize("raw,reason", [("5901234123458", "check_digit"), ("12 34", "format"), ("", "format"), ("١٢٣٤", "format")])
def test_invalid_barcodes(raw, reason):
    with pytest.raises(InvalidBarcode) as e: normalise_barcode(raw)
    assert e.value.reason == reason

@given(st.from_regex(r"\A[0-9]{12}\Z"))
def test_display_round_trips(body):
    code = body + str(gtin_check_digit(body))
    assert normalise_barcode(display_barcode(normalise_barcode(code))) == normalise_barcode(code)
```

The catalogue API tests cover:
- `test_create_product_requires_default_locale_name`
- `test_sku_unique_case_insensitive` (409 `sku_taken`)
- `test_barcode_belongs_to_one_product` (409 `barcode_taken`)
- `test_lookup_upc_matches_ean_registration`: register `"0036000291452"`, then `GET /api/barcodes/036000291452` returns that product
- `test_search_by_name_sku_and_barcode`
- `test_list_pagination_cursor`: 5 products, `limit=2`, walk the cursor, and get all 5 SKUs in order with none repeated
- `test_cashier_can_view_but_not_create` (200 and 403)
- `test_category_path_created_once`: calling `get_or_create_category_path` twice with `["Dairy", "Milk"]` gives the same id
- `test_product_changes_audited`

- [ ] **Step 2: Run and confirm failure**

Run: `cd api && uv run pytest tests/test_barcodes.py tests/test_catalogue.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run and confirm pass**

Run: `cd api && uv run pytest -v`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api && git commit -m "Add categories, products and normalised barcodes"
```

---

### Task 9: Prices

**Files:**
- Modify: `api/src/supermarket/pricing/{rules,models}.py`, `catalogue/routes.py` (add `current_price_minor`)
- Create: `api/src/supermarket/pricing/service.py`, `pricing/routes.py`, `api/migrations/versions/0006_prices.py`
- Modify: `api/tests/factories.py`
- Test: add to `api/tests/test_pricing_rules.py`; create `api/tests/test_prices.py`

**Interfaces:**
- Consumes: `parse_amount` (Task 2); `Product` (Task 8); `get_store` (Task 3).
- Produces:
  - Table `prices`:
    - Columns:
      - `id`
      - `product_id`
      - `store_id`
      - `amount_minor` (`bigint`, check ≥ 0)
      - `effective_from`
      - `effective_to` (nullable, check `> effective_from`)
      - `created_by`, `created_at`
      - `cancelled_at`, `cancelled_by`
    - Index `(product_id, store_id, effective_from)`.
    - Grants: `SELECT, INSERT` plus `UPDATE (cancelled_at, cancelled_by)` only.
  - Rules:
    - `PriceRow(id, amount_minor, effective_from, effective_to, created_at, cancelled_at)`.
    - `effective_price(rows: Sequence[PriceRow], at: datetime) -> PriceRow | None`. It considers rows that aren't cancelled and where `effective_from <= at` and (`effective_to is None` or `at < effective_to`). The winner has the greatest `(effective_from, created_at)`.
  - Service:
    - `schedule_price(ctx, product_id, *, amount: str, effective_from: datetime | None, effective_to: datetime | None) -> Price`. The amount is parsed with the store's exponent (`ValidationFailed(code="invalid_amount")`). A `None` start means now. A start before `now - 1s` raises `effective_in_past`. An end at or before the start raises `invalid_period`. Audits `price.scheduled`.
    - `cancel_price(ctx, price_id) -> Price`. It is allowed only while `effective_from > now` and the price isn't already cancelled; otherwise it raises `ValidationFailed(code="price_already_effective" | "already_cancelled")`. Audits `price.cancelled`.
    - `current_prices(session, store_id, product_ids: Sequence[UUID], at) -> dict[UUID, Price]`. This is a batch lookup, so a product page costs one query.
    - `price_history(session, store_id, product_id) -> list[Price]`, newest `created_at` first.
  - Routes, where reads need `catalogue.view` and writes need `prices.edit`:
    - `GET /api/products/{id}/prices` returns `{current: PriceOut | null, history: [PriceOut]}`. `PriceOut` is `{id, amount_minor, effective_from, effective_to, created_at, created_by_username, cancelled_at}`.
    - `POST /api/products/{id}/prices` takes `{amount: str, effective_from?, effective_to?}`.
    - `POST /api/prices/{id}/cancel`.
    - The product list and detail gain `current_price_minor: int | null`.
  - Factory: `set_price(db, clock, store, product, amount="1.00") -> Price`.

- [ ] **Step 1: Write the failing tests**

```python
T = lambda d: datetime(2026, 3, d, tzinfo=UTC)
def row(amount, f, to=None, c=None, cancelled=None):
    return PriceRow(uuid7(), amount, f, to, c or f, cancelled)

def test_latest_effective_from_wins():
    assert effective_price([row(300, T(1)), row(250, T(5))], T(6)).amount_minor == 250

def test_temporary_price_reverts_after_end():
    rows = [row(300, T(1)), row(200, T(10), to=T(17))]
    assert effective_price(rows, T(12)).amount_minor == 200
    assert effective_price(rows, T(17)).amount_minor == 300

def test_tie_latest_created_wins_and_cancelled_ignored():
    rows = [row(300, T(1), c=T(1)), row(310, T(1), c=T(2)), row(999, T(1), c=T(3), cancelled=T(3))]
    assert effective_price(rows, T(4)).amount_minor == 310
```

The API tests cover:
- `test_schedule_now_becomes_current`
- `test_future_price_current_only_when_due` (advance the clock)
- `test_cannot_schedule_in_past`
- `test_cancel_future_price` and `test_cannot_cancel_effective_price`
- `test_amount_with_too_many_decimals_rejected` (`"1.234"` with exponent 2 gives 422 `invalid_amount`)
- `test_app_role_cannot_change_price_amount`: `update prices set amount_minor = 1` raises ProgrammingError, permission denied
- `test_product_list_includes_current_price`
- `test_cashier_cannot_set_price` (403)
- `test_price_changes_audited`

- [ ] **Step 2: Run and confirm failure**

Run: `cd api && uv run pytest tests/test_pricing_rules.py tests/test_prices.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run and confirm pass**

Run: `cd api && uv run pytest -v`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api && git commit -m "Add scheduled prices with history"
```

---

### Task 10: Stock ledger, balances, adjustments, ledger check

**Files:**
- Create: `api/src/supermarket/stock/{rules,models,service,routes,ledger_check}.py`, `api/migrations/versions/0007_stock.py`
- Modify: `api/src/supermarket/core/partitions.py` (add `"stock_movements"` to `PARTITIONED_TABLES`), `cli.py` (`verify-ledger`)
- Test: `api/tests/test_stock_rules.py`, `api/tests/test_stock.py`, `api/tests/test_stock_concurrency.py`

**Interfaces:**
- Consumes: `Product` (Task 8); `ensure_monthly_partitions` (Task 3); `require` (Task 5).
- Produces:
  - `MovementType(StrEnum)` has these members, each with a sign rule:

    | Member | Sign |
    |---|---|
    | `RECEIVED` | > 0 |
    | `SOLD` | < 0 |
    | `CUSTOMER_RETURN` | > 0 |
    | `SUPPLIER_RETURN` | < 0 |
    | `DAMAGED` | < 0 |
    | `EXPIRED` | < 0 |
    | `UNKNOWN_LOSS` | < 0 |
    | `COUNT_CORRECTION` | ≠ 0 |
    | `TRANSFER_IN` | > 0 |
    | `TRANSFER_OUT` | < 0 |
    | `OPENING_BALANCE` | > 0 |

  - `stock/rules.py`:
    - `validate_delta(movement_type: MovementType, delta: int) -> None` raises `ValueError` when the sign is wrong or the delta is zero.
    - `ADJUSTMENT_PERMISSIONS: dict[MovementType, Permission]`:
      - `DAMAGED` and `EXPIRED` need `stock.record_waste`.
      - `UNKNOWN_LOSS`, `COUNT_CORRECTION` and `OPENING_BALANCE` need `stock.adjust`.
      - Other types can't be adjusted by hand.
  - Quantity is an integer in the product's base unit: pieces for `each`, grams for `weight`.
  - Table `stock_movements`, partitioned by month on `occurred_at`:
    - Primary key: `(id, occurred_at)`.
    - Columns: `store_id`, `product_id`, `movement_type`, `quantity_delta` (`bigint`, ≠ 0), `reason`, `reference_type`, `reference_id` and `created_by`.
    - Index `(store_id, product_id, occurred_at)`.
    - A default partition.
    - `sm_app` has `SELECT, INSERT` only.
  - Table `stock_balances(store_id, product_id, quantity bigint, updated_at)`, primary key `(store_id, product_id)`, with the full grant.
  - Service:
    - `record_movement(ctx, *, product_id, movement_type, quantity_delta, reason: str | None, reference: tuple[str, UUID] | None = None) -> StockMovement`. It inserts the movement and upserts the balance (`insert … on conflict do update set quantity = stock_balances.quantity + excluded.quantity`) in the caller's transaction. Later phases call this for sales and goods-in.
    - `adjust_stock(ctx, *, product_id, movement_type, quantity_delta, reason) -> StockMovement`:
      - It raises `ValidationFailed(code="not_adjustable")` for a type not in `ADJUSTMENT_PERMISSIONS`.
      - It raises `PermissionDenied` when `ctx.permissions` lacks the type's permission.
      - It raises `ValidationFailed(code="reason_required")` when the reason is blank.
      - It raises `ValidationFailed(code="invalid_delta")` when the sign is wrong.
      - It audits `stock.adjusted`.
    - `BalanceRow(product_id, sku, name, unit_type, quantity)`.
    - `list_balances(session, store_id, *, search, negative_only: bool, after, limit=50) -> Page[BalanceRow]` left-joins products, so a product never stocked shows 0.
    - `list_movements(session, store_id, product_id, *, after, limit=50) -> Page[StockMovement]`, newest first.
  - `ledger_check.LedgerMismatch(store_id, product_id, balance: int, ledger_sum: int)`.
  - `ledger_check.verify_ledger(conn: Connection, store_id: UUID | None = None) -> list[LedgerMismatch]`. It's a full outer join of balances against summed movements, and a missing side counts as 0.
  - CLI `supermarket verify-ledger` exits 1 and prints any mismatches.
  - Routes:
    - Need `stock.view`: `GET /api/stock?search&negative_only&cursor&limit` returns `{items: [{product_id, sku, name, unit_type, unit: "piece"|"g", quantity}], next_cursor}`, and `GET /api/stock/{product_id}/movements`.
    - `POST /api/stock/adjustments` takes `{product_id, movement_type, quantity_delta, reason}`. It requires authentication, and the permission check depends on the type.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("t,delta,ok", [
    (MovementType.RECEIVED, 5, True), (MovementType.RECEIVED, -5, False),
    (MovementType.DAMAGED, -1, True), (MovementType.DAMAGED, 1, False),
    (MovementType.COUNT_CORRECTION, -3, True), (MovementType.COUNT_CORRECTION, 0, False),
])
def test_validate_delta(t, delta, ok): ...
```

The API and database tests cover:
- `test_adjustment_writes_movement_balance_and_audit`
- `test_balance_can_go_negative_and_appears_in_negative_only`
- `test_stock_clerk_can_record_damage_but_not_count_correction` (200 and 403)
- `test_reason_required`
- `test_sold_type_not_adjustable_by_hand`
- `test_app_role_cannot_update_or_delete_movements`
- `test_verify_ledger_detects_tampered_balance`: as `sm_app`, run `update stock_balances set quantity = quantity + 1`, and `verify_ledger` returns one mismatch
- `test_product_without_movements_lists_zero`

`test_stock_concurrency.py` is marked `concurrency`:
1. Commit a store and product through `owner_engine`.
2. Run 8 threads on separate `sm_app` sessions, each recording 50 `RECEIVED +1` movements and committing each one.
3. Check that the balance is 400 and `verify_ledger` is empty.
4. Clean up afterwards as owner.

- [ ] **Step 2: Run and confirm failure**

Run: `cd api && uv run pytest tests/test_stock_rules.py tests/test_stock.py tests/test_stock_concurrency.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement**

The migration `0007_stock` creates the partitions with `ensure_monthly_partitions`, for the current month through 3 months ahead.

- [ ] **Step 4: Run and confirm pass**

Run: `cd api && uv run pytest -v`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api && git commit -m "Add append-only stock ledger with balances and ledger check"
```

---

### Task 11: Product CSV import (dry run + commit) and export

**Files:**
- Create: `api/src/supermarket/catalogue/{csv_io,importer,import_routes}.py`
- Test: `api/tests/test_csv_io.py`, `api/tests/test_import.py`

**Interfaces:**
- Consumes:
  - `normalise_barcode`, `display_barcode`, `get_or_create_category_path`, `create_product`, `update_product`, `add_barcode` (Task 8)
  - `schedule_price`, `current_prices` (Task 9)
  - `parse_amount`, `format_amount` (Task 2)
- Produces:
  - `csv_io.py` (pure):
    - `RowError(line: int, column: str | None, code: str, message: str)`.
    - `ProductRow(line, sku, names: dict[str, str], category_path: list[str] | None, brand, unit_type, tax_class, barcodes: list[str], price_minor: int | None, status)`. `barcodes` holds normalised codes. Any field except `line`, `sku` and `names` may be `None`, meaning "not given".
    - `ParsedFile(rows: list[ProductRow], errors: list[RowError])`.
    - `decode_csv_bytes(data: bytes) -> str`: UTF-8, with an optional byte-order mark removed. Invalid UTF-8 raises `ValidationFailed(code="encoding")`.
    - `parse_product_csv(text: str, *, default_locale: str, currency_exponent: int) -> ParsedFile`. The rules:
      - The delimiter is sniffed from the header line, among `,`, `;` and tab.
      - Header names are case-insensitive and trimmed. Allowed headers are `sku`, `name`, `name:<locale>`, `category` (path separated by `>`), `brand`, `unit_type`, `tax_class`, `barcodes` (separated by `|`), `price` and `status`.
      - An unknown header is an error on line 1. `sku` and `name` are required.
      - Blank lines are skipped. Line numbers are physical lines, with the header as line 1.
      - These are errors: a duplicate SKU in the file (on the later line), a barcode on two rows (on the later line), an invalid barcode, price or enum value, and more than 200,000 rows.
      - The error list is capped at 1000.
    - `ExportRow(sku, names, category_path, brand, unit_type, tax_class, barcodes, price_minor, status)`.
    - `write_product_csv(rows: Iterable[ExportRow], *, locales: list[str], default_locale: str, currency_exponent: int) -> str`. It writes comma-delimited UTF-8 with a header in the same columns, so an export can be imported again.
  - `importer.py`:
    - `ImportReport(valid: bool, rows: int, creates: int, updates: int, price_changes: int, errors: list[RowError])`.
    - `import_products(ctx, data: bytes, *, dry_run: bool) -> ImportReport`. It validates against the database too:
      - The tax class must exist.
      - A new product needs `unit_type` and `tax_class`.
      - A barcode owned by a different product is error `barcode_taken`.
      - Changing `unit_type` on a product with any stock movement is error `unit_type_locked`.
      - A price change without `prices.edit` in `ctx.permissions` is error `forbidden_price_change`.
    - Any error means nothing is written. Otherwise, when not a dry run, every write happens in the caller's transaction:
      - SKUs that exist are updated with the fields given.
      - Listed barcodes are added; unlisted ones are never removed.
      - A price that differs from the current one is scheduled to take effect now.
    - It audits each product, barcode and price as in Tasks 8 and 9, plus one `catalogue.imported` entry: `{"sha256": …, "rows": …, "creates": …, "updates": …, "price_changes": …}`.
  - Routes:
    - `POST /api/catalogue/import?dry_run=true|false` takes a multipart `file` and needs `catalogue.import`.
      - It returns 200 with an `ImportReport` when the file is valid, or 422 `{"error": {"code": "import_invalid", …, "details": ImportReport}}` when it isn't.
      - An upload bigger than `max_upload_mb` gets 413 `file_too_large`.
    - `GET /api/catalogue/export.csv` needs `catalogue.view` and returns `text/csv`.

- [ ] **Step 1: Write the failing tests**

```python
def test_parses_excel_style_semicolon_bom_crlf_decimal_comma():
    data = b"\xef\xbb\xbfsku;name;unit_type;tax_class;price;barcodes\r\nA1;Milk 1L;each;STD;1,25;036000291452\r\n"
    parsed = parse_product_csv(decode_csv_bytes(data), default_locale="en", currency_exponent=2)
    assert parsed.errors == []
    r = parsed.rows[0]
    assert (r.sku, r.names, r.price_minor, r.barcodes) == ("A1", {"en": "Milk 1L"}, 125, ["00036000291452"])

def test_duplicate_barcode_in_file_reported():
    text = "sku,name,barcodes\nA1,Milk,036000291452\nA2,Cream,0036000291452\n"
    errs = parse_product_csv(text, default_locale="en", currency_exponent=2).errors
    assert [(e.line, e.column, e.code) for e in errs] == [(3, "barcodes", "duplicate_barcode")]
```

The remaining pure tests cover:
- `test_unknown_column_rejected` (line 1)
- `test_duplicate_sku_reported_on_later_line`
- `test_invalid_barcode_reported_with_line_and_column`
- `test_extra_locale_columns` (a `name:ar` column fills `names["ar"]`)
- `test_non_utf8_rejected`
- `test_round_trip_export_then_parse`, which compares equal `ProductRow` fields

The database tests cover:
- `test_dry_run_writes_nothing`
- `test_commit_creates_products_barcodes_prices_and_audit`
- `test_any_error_aborts_whole_import`: one valid row and one invalid row return 422, and the product count is unchanged
- `test_barcode_owned_by_other_product_rejected`
- `test_unchanged_price_creates_no_price_row`
- `test_unit_type_change_with_movements_rejected`
- `test_price_change_requires_prices_edit`: grant a test role `catalogue.import` without `prices.edit`
- `test_upload_too_large` (413)
- `test_export_then_import_is_a_no_op`: 0 creates, N updates, 0 price changes
- `@pytest.mark.slow` `test_dry_run_20000_rows_under_20s`

- [ ] **Step 2: Run and confirm failure**

Run: `cd api && uv run pytest tests/test_csv_io.py tests/test_import.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement**

The importer loads the existing products, barcodes, tax classes and current prices for the file's SKUs and barcodes with batched `IN` queries (chunks of 5,000), never one query per row.

- [ ] **Step 4: Run and confirm pass**

Run: `cd api && uv run pytest -v -m "not slow" && uv run pytest -v -m slow`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api && git commit -m "Add product CSV import with dry run, and export"
```

---

### Task 12: Encrypted backups, offsite targets, retention, restore check

**Files:**
- Create: `api/src/supermarket/ops/{backup,targets,retention,restore_check}.py`
- Modify: `api/src/supermarket/cli.py` (`backup`, `restore-check`, `gen-backup-key`)
- Test: `api/tests/test_retention.py`, `api/tests/test_targets.py`, `api/tests/test_backup.py`

**Interfaces:**
- Consumes: `Settings` (Task 1); `verify_ledger` (Task 10); `libpq_url` (Task 1).
- Produces:
  - `retention.select_for_deletion(names: list[str], *, keep_daily: int, keep_weekly: int) -> list[str]` (pure).
    - Names look like `supermarket-YYYYMMDDTHHMMSSZ.dump.age`; anything else is ignored.
    - It keeps the newest `keep_daily` backups, and also the newest backup in each of the newest `keep_weekly` ISO weeks. Everything else is returned for deletion.
  - `targets.py`:
    - `BackupTarget` Protocol with `put(local: Path, name: str) -> None`, `list(prefix: str = "") -> list[str]`, `get(name: str, dest: Path) -> None` and `delete(name: str) -> None`.
    - Implementations: `LocalDirectoryTarget(root: Path)` and `S3Target(bucket: str, prefix: str, endpoint_url: str | None)`, which uses boto3.
    - `target_from_url(url: str, *, s3_endpoint_url: str | None) -> BackupTarget` accepts `file:///…` or `s3://bucket/prefix`.
  - `backup.py`:
    - `BackupResult(path: Path, manifest_path: Path, manifest: dict)`.
    - `create_backup(settings: Settings, *, now: datetime) -> BackupResult`:
      1. As owner, open a `REPEATABLE READ READ ONLY` transaction and run `select pg_export_snapshot()`.
      2. In that transaction, build the manifest:
         - `{"created_at", "alembic_revision"}`
         - `"row_counts": {table: n}` for every table in `public`, counting each partitioned table through its parent and skipping partition children
         - `"ledger_mismatches": len(verify_ledger(...))`
      3. Stream `pg_dump --format=custom --snapshot=<id>` through `pyrage.encrypt_io` to the recipient `settings.backup_recipient`, writing `<name>.partial` and then renaming it.
      4. Add the `sha256` of the encrypted file to the manifest and write `<name>.manifest.json` next to it.
      5. Close the transaction only after `pg_dump` exits.
      - With no recipient it raises `RuntimeError("backup_recipient not configured")`. A non-zero `pg_dump` exit removes the partial file and raises.
    - `run_backup(settings, *, now) -> BackupResult` runs `create_backup`, puts the dump and manifest on the offsite target if one is configured, then applies `select_for_deletion` locally and offsite.
  - `restore_check.py`:
    - `RestoreCheckResult(ok: bool, backup: str, problems: list[str])`.
    - `run_restore_check(settings: Settings, dump_path: Path, manifest: dict) -> RestoreCheckResult`:
      1. Check the sha256.
      2. Create database `sm_restore_check_<ts>` owned by `sm_owner`, with `CREATE DATABASE` over the owner connection.
      3. Decrypt with `settings.backup_identity_file`, streaming the plaintext straight into the standard input of `pg_restore --no-owner --role=sm_owner -d <scratch url>`. The decrypted backup never touches the disk.
      4. Compare the alembic revision, every row count and the ledger mismatches with the manifest.
      5. Always drop the scratch database.
      - Each difference is one entry in `problems`. Any exception becomes a problem; it is never raised.
    - `latest_backup(settings) -> tuple[Path, dict]`.
  - CLI:
    - `supermarket backup` exits non-zero on failure.
    - `supermarket restore-check [--file PATH]` uses the latest backup by default, prints the problems, and exits 1 if not ok.
    - `supermarket gen-backup-key OUT` writes an age identity to `OUT` with mode 0600 and prints the public recipient.

- [ ] **Step 1: Write the failing tests**

```python
def test_retention_keeps_dailies_and_weeklies():
    names = [f"supermarket-202612{d:02d}T023000Z.dump.age" for d in range(1, 32)]
    doomed = select_for_deletion(names + ["notes.txt"], keep_daily=7, keep_weekly=4)
    kept = set(names) - set(doomed)
    assert {f"supermarket-202612{d:02d}T023000Z.dump.age" for d in range(25, 32)} <= kept
    assert len(kept) == 7 + 3 and "notes.txt" not in doomed  # 3 extra weekly keepers from earlier ISO weeks
```

The targets tests are `test_local_target_put_list_get_delete` and `test_s3_target_with_moto`, which runs the same sequence under `mock_aws`.

The backup tests use a `scratch_database` fixture: a fresh migrated database seeded as owner with one store, one product, a +5 movement and its balance, all committed, and dropped at the end. Its settings hold a recipient and identity from `pyrage.x25519.Identity.generate()`, with `backup_dir` set to `tmp_path`. The tests are:
- `test_backup_is_encrypted`: the file doesn't contain the seeded product's name bytes, and `pyrage.decrypt` with the identity succeeds
- `test_restore_check_passes_on_fresh_backup`
- `test_restore_check_detects_count_mismatch`: edit `manifest["row_counts"]["products"] += 1`, and `ok` is false with one problem naming `products`
- `test_restore_check_reports_missing_identity`
- `test_backup_without_recipient_fails`
- `test_scratch_restore_database_is_dropped`

- [ ] **Step 2: Run and confirm failure**

Run: `cd api && uv run pytest tests/test_retention.py tests/test_targets.py tests/test_backup.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement**

PostgreSQL binaries resolve from `settings.pg_bin_dir`, then from `PATH`. The conftest `settings` fixture sets `pg_bin_dir` to the repository's `scripts/pg18-bin`, unless `SUPERMARKET_TEST_PG_BIN_DIR` is set.

- [ ] **Step 4: Run and confirm pass**

Run: `cd api && uv run pytest -v`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api && git commit -m "Add encrypted backups, offsite targets, retention and restore check"
```

---

### Task 13: Worker, scheduled jobs, ops status

**Files:**
- Create: `api/src/supermarket/ops/{jobs,worker,routes}.py`, `api/migrations/versions/0008_ops.py`
- Modify: `api/src/supermarket/cli.py` (`worker`, `ensure-partitions`), `app.py`
- Test: `api/tests/test_ops_jobs.py`

**Interfaces:**
- Consumes: `run_backup`, `run_restore_check`, `latest_backup`, `target_from_url` (Task 12); `ensure_monthly_partitions`, `PARTITIONED_TABLES` (Tasks 3 and 10); `verify_ledger` (Task 10).
- Produces:
  - Table `ops_job_runs(id, job, started_at, finished_at, ok bool, detail jsonb)` with the full grant.
  - `jobs.run_job(engine, clock, name: str, fn: Callable[[], dict]) -> bool`. It records a row and catches every exception, storing `{"error": repr(e)}` as the detail. It never raises.
  - Job functions, each returning a detail dict:
    - `job_backup(settings, clock)`
    - `job_restore_check(settings)`
    - `job_partitions(owner_engine, clock)`: ensures every table in `PARTITIONED_TABLES` has partitions through 3 months ahead
    - `job_verify_ledger(engine)`: fails when there's any mismatch
    - `job_base_backup(settings, clock)`: `pg_basebackup -D - -Ft -X none -z`, encrypted with the same recipient, stored as `base-YYYYMMDDTHHMMSSZ.tar.gz.age`, and pushed offsite. It keeps 4, then runs `pg_archivecleanup` on `wal_archive_dir` up to the oldest kept base backup's start WAL file, read from its `backup_label`.
    - `job_wal_offsite_sync(settings)`: encrypts and uploads each file in `wal_archive_dir` that isn't yet on the target under `wal/`
  - `JOB_SCHEDULE`, in store-local time (or UTC if there's no store):

    | Job | When | Stale after |
    |---|---|---|
    | `partitions` | daily 01:00 | 48 h |
    | `backup` | daily 02:30 | 36 h |
    | `base_backup` | Sunday 03:00 | 8 d |
    | `restore_check` | Sunday 04:30 | 8 d |
    | `verify_ledger` | daily 05:00 | 36 h |
    | `wal_offsite_sync` | every 5 min | 30 min |

  - `worker.build_scheduler(settings, clock) -> BlockingScheduler` registers `JOB_SCHEDULE` with `max_instances=1` and `coalesce=True`. CLI `supermarket worker` runs it.
  - CLI `supermarket ensure-partitions` runs `job_partitions` once.
  - `GET /api/ops/status` needs `settings.manage`. It returns `{jobs: [{name, last_run_at, last_ok_at, last_ok: bool | null, stale: bool, detail}]}`. A job that has never run is `stale: true`.

- [ ] **Step 1: Write the failing tests**

The tests cover:
- `test_run_job_records_success_and_failure`: the failing function doesn't raise, and its row has `ok=false` and an error detail
- `test_scheduler_registers_expected_jobs`: job ids equal the `JOB_SCHEDULE` keys, and `backup` triggers at 02:30
- `test_ops_status_marks_stale_and_failed`: insert runs and advance the clock 37 hours, and `backup` is stale
- `test_ops_status_requires_settings_manage`: a manager gets 403
- `test_wal_sync_uploads_only_new_files`: a `LocalDirectoryTarget`, 2 files then 1 more, uploads 2 and then 1
- `test_job_partitions_creates_future_months`

`job_base_backup` is checked in the Task 14 drill, not by pytest, because it needs a running server with replication.

- [ ] **Step 2: Run and confirm failure**

Run: `cd api && uv run pytest tests/test_ops_jobs.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run and confirm pass**

Run: `cd api && uv run pytest -v`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api && git commit -m "Add worker with scheduled backups and maintenance, and ops status"
```

---

### Task 14: Docker deployment, HTTPS, WAL archiving, operations docs

**Files:**
- Create: `api/Dockerfile`, `web/Dockerfile` (until Task 15 it serves a placeholder `index.html`), `docker-compose.yml`, `.env.example`
- Create: `deploy/Caddyfile`, `deploy/postgres/init/01-roles.sh`
- Create: `docs/operations/install.md`, `docs/operations/backup-and-restore.md`, `scripts/check-deploy.sh`

**Interfaces:**
- Consumes: the CLI commands `migrate`, `init`, `worker`, `backup` and `restore-check`.
- Produces:
  - `api/Dockerfile`, used for both `api` and `worker`:
    - Base image `postgres:18`, so the client tools match the server exactly. The database server in this image is never started.
    - uv 0.14.0 comes from its GitHub release with `ADD --checksum=sha256:5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9 https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-unknown-linux-gnu.tar.gz`.
    - `uv python install 3.14` into `/opt/python`, then `uv sync --frozen --no-dev`.
    - Steps that download use `RUN --mount=type=secret,id=extra_ca,required=false` and set `SSL_CERT_FILE=/run/secrets/extra_ca` when that file exists. This lets a build behind a TLS-inspecting proxy work without baking the proxy's certificate into the image.
    - Runs as a non-root user.
  - Compose services:
    - `db`:
      - Image `postgres:18`, with health check `pg_isready`. Volume `pgdata` mounts at `/var/lib/postgresql`: the PostgreSQL 18 image keeps its data there, not under `/var/lib/postgresql/data` as earlier versions did.
      - Command flags: `-c wal_level=replica -c archive_mode=on -c archive_command='test ! -f /wal-archive/%f && cp %p /wal-archive/%f' -c archive_timeout=300 -c max_wal_senders=3`.
      - The init script creates `sm_owner` (LOGIN CREATEDB REPLICATION) and `sm_app` with passwords from the environment, and creates database `supermarket` owned by `sm_owner`. It adds a `pg_hba` replication entry for `sm_owner`.
    - `migrate`: a one-shot `supermarket migrate`.
    - `api`: `uvicorn supermarket.app:asgi --host 0.0.0.0 --port 8000 --workers ${API_WORKERS:-4}`. Add `asgi = create_app(Settings())` to `app.py`.
    - `worker`: `supermarket worker`, with the `backups` and `wal-archive` volumes.
    - `web`: Caddy serving the built front end.
  - Volumes: `pgdata`, `wal-archive`, `backups`, `caddy-data` and `backup-identity`, mounted read-only on the worker.
  - `Caddyfile`:
    - `{$SITE_ADDRESS:supermarket.local}` with `tls internal` and `encode zstd gzip`.
    - `handle /api/*` passes to `reverse_proxy api:8000`. Everything else falls back to the SPA (`try_files {path} /index.html`).
    - Headers:
      - `Content-Security-Policy "default-src 'self'; frame-ancestors 'none'"`
      - `X-Content-Type-Options nosniff`
      - `Referrer-Policy same-origin`
  - `install.md` covers:
    - First run: `docker compose up -d`, then `docker compose run --rm api supermarket init …`.
    - Installing Caddy's local root certificate on each till or back-office PC.
    - Setting `SITE_ADDRESS`.
    - Connecting a UPS (§7.10).
  - `backup-and-restore.md` covers:
    - Generating the key pair, and keeping a printed copy of the identity offline.
    - Configuring offsite storage.
    - Restoring the nightly dump.
    - A point-in-time recovery drill: restore a base backup, then replay the archived WAL to a target time with `recovery_target_time`.
    - What the weekly automatic restore check proves and what it doesn't.

- [ ] **Step 1: Write the files above**

- [ ] **Step 2: Validate the compose file**

Run: `docker compose config -q`
Expected: exit 0 and no output.

- [ ] **Step 3: Run the live drill with `scripts/check-deploy.sh`**

The script does the following:
1. Builds the images with `docker build`. When `HTTPS_PROXY` is set it adds `--network host`, the proxy as a build argument, and `--secret id=extra_ca,src=$SSL_CERT_FILE`. Then `docker compose up -d --no-build`.
2. Waits for `curl -fsk https://localhost/api/health` to return `{"status":"ok","database":"ok"}`.
3. Runs `supermarket init` with test values.
4. `docker compose exec worker supermarket backup && … restore-check`.
5. Runs one `job_base_backup` through `docker compose exec worker python -c …`.
6. Checks that `wal-archive` isn't empty.

If the Docker daemon isn't running, start it with `dockerd` in the background first, as `scripts/dev-db.sh` does.
Expected: the script prints `DEPLOY CHECK OK`. If Docker can't run in this environment, record "live drill not run here" in the task's report; don't mark the step passed.

- [ ] **Step 4: Commit**

```bash
git add docker-compose.yml .env.example deploy api/Dockerfile web/Dockerfile docs/operations scripts/check-deploy.sh api/src/supermarket/app.py
git commit -m "Add Docker deployment with HTTPS, WAL archiving and operations docs"
```

---

### Task 15: Web scaffold — API client, i18n and RTL, auth, app shell

**Files:**
- Create: `web/package.json`, `vite.config.ts`, `tsconfig.json`, `index.html`, `src/main.tsx`, `src/app/{App,Shell,AuthProvider}.tsx`
- Create: `web/src/api/client.ts`, `web/src/i18n/index.ts`, `web/src/i18n/locales/en.json`, `web/src/lib/format.ts`, `web/src/styles/base.css`, `web/src/features/auth/LoginPage.tsx`
- Modify: `api/src/supermarket/cli.py` (`openapi` command)
- Modify: `web/Dockerfile` (multi-stage: a `node:26` build, then `caddy:2` with `/srv`)
- Test: `web/src/**/*.test.ts(x)`

**Interfaces:**
- Consumes: `/api/auth/login`, `/api/auth/logout` and `/api/auth/me` (Task 5); the error shape (Task 2).
- Produces:
  - CLI `supermarket openapi` prints `create_app(...).openapi()` as JSON, without connecting to a database.
  - `npm run gen:api` runs `uv --directory ../api run supermarket openapi > src/api/openapi.json && openapi-typescript src/api/openapi.json -o src/api/schema.ts`. Both files are committed.
  - `client.ts`:
    - `class ApiError extends Error { status: number; code: string; details: unknown }`.
    - `apiFetch<T>(path: string, init?: RequestInit & { json?: unknown }) => Promise<T>`. It uses `credentials: "same-origin"`, sends a JSON body when `json` is given, and turns a non-2xx response into an `ApiError` from the error body.
  - `i18n/index.ts`:
    - `RTL_LANGUAGES = ["ar","ckb","dv","fa","he","ps","sd","ug","ur","yi"]`.
    - `isRtl(locale: string) => boolean`, which takes the language subtag.
    - `applyDocumentDirection(locale: string) => void`, which sets `<html lang dir>`.
    - `initI18n(locale: string) => Promise<void>`, with `en` as the fallback.
    - Error messages use the key `errors.<code>`, falling back to the server's message.
  - `format.ts`:
    - `formatMoney(minor: number, exponent: number, currency: string, locale: string) => string`. It uses `Intl.NumberFormat` with `style: "currency"` and minimum and maximum fraction digits equal to the exponent.
    - `formatQuantity(q: number, unitType: "each"|"weight", locale: string) => string`. Weight is shown in kg with 3 decimals.
  - `AuthProvider` and `useAuth() => { me: Me | null, loading: boolean, can(p: string): boolean, login(u, p): Promise<void>, logout(): Promise<void> }`. A 401 from `/me` shows the login page.
  - `Shell` has a nav filtered by `can()`. Its routes:

    | Route | Permission |
    |---|---|
    | `/products` | catalogue.view |
    | `/import` | catalogue.import |
    | `/stock` | stock.view |
    | `/users` | users.manage |
    | `/roles` | roles.manage |

    After login, `applyDocumentDirection(me.store.default_locale)` and `initI18n` run.
  - The Vite dev and preview proxy sends `/api` to `http://127.0.0.1:8000`.
  - `package.json` declares `"engines": {"node": ">=26"}`.
  - `@playwright/test` is pinned to exactly `1.63.0`, the version whose browser is preinstalled in this workspace (the newest release, 1.66.1, cannot find it). `playwright.config.ts` passes `launchOptions.executablePath` from `PW_CHROMIUM_PATH` when it is set.

- [ ] **Step 1: Write the failing tests (Vitest, jsdom)**

The tests cover:
- `isRtl("ar") && isRtl("ckb-IQ") && !isRtl("en-GB")`
- `applyDocumentDirection("ar")` sets `document.documentElement.dir === "rtl"`
- `formatMoney(1250, 2, "USD", "en-US") === "$12.50"`
- `formatMoney(1500, 0, "IQD", "en")` contains `"1,500"` and no `"."`
- `apiFetch` with a mocked 409 `{error: {code: "sku_taken", …}}` rejects with an `ApiError` whose code is `"sku_taken"`
- `Shell` rendered with a manager's permissions shows Products, Import and Stock but not Users
- A logical-CSS lint test: read every `src/**/*.css` file and assert there's no match for `/(margin|padding)-(left|right)|(?<![-\w])(left|right)\s*:|text-align:\s*(left|right)|float:\s*(left|right)/`

- [ ] **Step 2: Run and confirm failure**

Run: `cd web && npm install && npx vitest run`
Expected: FAIL.

- [ ] **Step 3: Implement the scaffold, the `openapi` command and `gen:api`**

Run `npm run gen:api`.

- [ ] **Step 4: Run and confirm pass**

Run: `cd web && npx vitest run && npx tsc --noEmit && npm run build`
Expected: all pass, and the build succeeds.

- [ ] **Step 5: Commit**

```bash
git add web api/src/supermarket/cli.py && git commit -m "Add web scaffold with i18n, RTL, auth and app shell"
```

---

### Task 16: Web — products, barcodes, prices

**Files:**
- Create: `web/src/features/products/{ProductListPage,ProductDetailPage,PricePanel,BarcodeEditor}.tsx`
- Modify: `web/src/i18n/locales/en.json`
- Test: `web/src/features/products/*.test.tsx`

**Interfaces:**
- Consumes: the product, barcode, category and tax-class endpoints (Tasks 7 and 8); the price endpoints (Task 9); `apiFetch`, `formatMoney`, `useAuth` (Task 15).
- Produces:
  - `/products` has a search box (debounced 250 ms), a status filter, and a table of SKU, name in the store locale, primary barcode, unit and current price. "Load more" follows `next_cursor`. Users with `catalogue.edit` also see a "New product" button.
  - `/products/:id` has:
    - an edit form for the names in each locale (the default locale is required), category, brand, unit type, tax class and status
    - the barcode editor
    - the price panel, showing the current price, the history with cancelled entries struck through, and a schedule form with `amount` (sent as the typed string), an optional `effective_from` and an optional `effective_to`. The `datetime-local` values are converted to ISO with the browser's offset. Users with `prices.edit` get a "Cancel" button on future prices.
  - API errors appear inline through `t("errors." + code)`.

- [ ] **Step 1: Write the failing tests (mocked `apiFetch`)**

The tests cover:
- the list renders `formatMoney(current_price_minor…)` for each row and "—" when the price is null
- the schedule form posts `{amount: "12.50", effective_from: null, effective_to: null}`
- a 422 `invalid_amount` shows the translated message
- the "Cancel" button appears only on future, uncancelled prices, and only with `prices.edit`
- without `catalogue.edit` the form is read-only

- [ ] **Step 2: Run and confirm failure**

Run: `cd web && npx vitest run src/features/products`
Expected: FAIL.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run and confirm pass**

Run: `cd web && npx vitest run && npx tsc --noEmit`
Expected: pass.

- [ ] **Step 5: Commit**

```bash
git add web && git commit -m "Add product, barcode and price screens"
```

---

### Task 17: Web — import and stock

**Files:**
- Create: `web/src/features/import/ImportPage.tsx`, `web/src/features/stock/{StockPage,MovementsDrawer,AdjustmentForm}.tsx`
- Modify: `web/src/i18n/locales/en.json`
- Test: `web/src/features/import/*.test.tsx`, `web/src/features/stock/*.test.tsx`

**Interfaces:**
- Consumes: the import and export endpoints (Task 11); the stock endpoints (Task 10).
- Produces:
  - `/import`:
    1. The user picks a file, and the page uploads it with `dry_run=true`.
    2. It shows the counts (rows, creates, updates, price changes) and an error table (line, column, message).
    3. "Import" is enabled only when `valid`, and it uploads again with `dry_run=false`.
    4. It shows the result summary.
    - There's also an "Export products" link to `/api/catalogue/export.csv`.
  - `/stock` has a search box, a "Negative only" toggle, and a table of SKU, name and quantity formatted with `formatQuantity`. Negative quantities are highlighted.
    - A row opens `MovementsDrawer`, which lists type, delta, reason, user and time.
    - `AdjustmentForm` offers only the movement types the user may use, according to the type-to-permission mapping in Task 10, mirrored as a constant in `stock/permissions.ts`. Reason is required. For weight products the quantity is entered in kg and sent in grams.

- [ ] **Step 1: Write the failing tests**

The tests cover:
- an invalid dry run renders the error rows and disables "Import"
- a valid dry run enables it, and clicking it posts with `dry_run=false`
- a stock clerk sees only `damaged` and `expired` in the adjustment types
- a weight product given 1.25 kg posts `quantity_delta: -1250` for `damaged`
- "Negative only" adds `negative_only=true` to the request

- [ ] **Step 2: Run and confirm failure**

Run: `cd web && npx vitest run src/features/import src/features/stock`
Expected: FAIL.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run and confirm pass**

Run: `cd web && npx vitest run && npx tsc --noEmit`
Expected: pass.

- [ ] **Step 5: Commit**

```bash
git add web && git commit -m "Add import and stock screens"
```

---

### Task 18: Web — users, roles, ops status banner

**Files:**
- Create: `web/src/features/users/{UsersPage,RolesPage}.tsx`, `web/src/features/ops/OpsBanner.tsx`
- Modify: `web/src/app/Shell.tsx` (mount `OpsBanner`), `web/src/i18n/locales/en.json`
- Test: `web/src/features/users/*.test.tsx`, `web/src/features/ops/*.test.tsx`

**Interfaces:**
- Consumes: the user and role endpoints (Task 6); `GET /api/ops/status` (Task 13).
- Produces:
  - `/users` lists users and lets an admin create one, edit their role, display name and active state, unlock them, or reset their password. Locked users show a badge.
  - `/roles` is a permission matrix: one row per role and one column per permission. Checkboxes for `users.manage` and `roles.manage` on `admin` are disabled. "Save" sends a `PUT` for each changed role.
  - `OpsBanner` is shown only with `settings.manage`. It polls the status every 5 minutes and shows a warning that lists each job that's stale or failed. It names backups specifically ("Last backup failed …" or "No backup in 36 hours …").

- [ ] **Step 1: Write the failing tests**

The tests cover:
- the admin `roles.manage` checkbox is disabled
- toggling a cashier permission and clicking "Save" sends one `PUT` with the new list
- the banner shows "backup" when that job is `stale: true`
- the banner is hidden when every job is ok
- the banner is hidden for a manager

- [ ] **Step 2: Run and confirm failure**

Run: `cd web && npx vitest run src/features/users src/features/ops`
Expected: FAIL.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run and confirm pass**

Run: `cd web && npx vitest run && npx tsc --noEmit`
Expected: pass.

- [ ] **Step 5: Commit**

```bash
git add web && git commit -m "Add user, role and ops status screens"
```

---

### Task 19: Phase 1 acceptance

**Files:**
- Create: `scripts/e2e.sh`, `web/e2e/phase1.spec.ts`, `web/e2e/fixtures/products.csv` (20 realistic products across 3 categories, including one weight product, one Excel-style row with a decimal comma, and a `name:ar` column)
- Modify: `README.md` (how to run the acceptance check)

**Interfaces:**
- Consumes: everything above.
- Produces: `scripts/e2e.sh`, which does the following:
  1. Starts the dev database.
  2. Recreates database `sm_e2e` owned by `sm_owner`, and runs `supermarket migrate`.
  3. Runs `supermarket init` with admin `admin` and the tax class `STD` at 15%, then `supermarket create-user` for `manager` (role manager) and `clerk` (role stock_clerk).
  4. Generates a throwaway backup key.
  5. Starts uvicorn on port 8000 with `SUPERMARKET_COOKIE_SECURE=false`, and `npm run build && npx vite preview --port 4173`.
  6. Runs `npx playwright test`.
  7. Runs `supermarket backup` and then `supermarket restore-check`.
  8. Stops everything it started.
  9. Prints `PHASE 1 ACCEPTANCE OK` only if every step passed.

- [ ] **Step 1: Write `web/e2e/phase1.spec.ts`**

These are the phase 1 "done when" criteria from §12, as tests:
- `admin creates a manager from the Users screen and the manager can log in`
- `manager imports products: dry run shows 20 rows valid, commit succeeds, list shows them with prices`
- `manager schedules a new price now: list shows the new price, history shows both`
- `manager records opening balance +24 then damaged -2: stock shows 22`
- `stock clerk does not see Import and cannot open /import`
- `unknown barcode search finds nothing; UPC form of an imported EAN finds the product`

- [ ] **Step 2: Run the acceptance script**

Run: `scripts/e2e.sh`
Expected: every Playwright test passes, the restore check is ok, and the final line is `PHASE 1 ACCEPTANCE OK`.

- [ ] **Step 3: Run the full suites**

Run: `cd api && uv run pytest -v && uv run ruff check . && cd ../web && npx vitest run && npx tsc --noEmit`
Expected: all green.

- [ ] **Step 4: Commit**

```bash
git add scripts/e2e.sh web/e2e README.md && git commit -m "Add phase 1 acceptance run"
```
