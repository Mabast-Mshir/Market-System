#!/usr/bin/env bash
# Phase 1, 2, 3 and 4 acceptance runs: real database, real API, built web client, real browser.
#
#   bash scripts/e2e.sh
#
# Prints PHASE 1 ACCEPTANCE OK, then the same for phases 2, 3 and 4, each only if every step of
# that phase passed. Phases 2, 3 and 4 each run on their own fresh database (phase 2's store uses
# currency exponent 0, which is fixed when a store is created); the smaller specs of phase 4,
# goods-in, expiry and count, run on phase 3's after it. Passwords
# and PINs are generated here, held in shell variables, and handed over through environment
# variables only; the output of the browser run is filtered so they cannot appear in it. The
# backup key and backup directory live in a temporary directory that is removed on every exit
# path, and only the processes this script started are stopped.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DB_NAME=sm_e2e
DB_HOST=127.0.0.1
DB_PORT=54329
API_PORT=8000
WEB_PORT=4173
API_URL="http://127.0.0.1:${API_PORT}"
WEB_URL="http://127.0.0.1:${WEB_PORT}"

STEP="starting"
PHASE=1
WORK=""
API_PID=""
WEB_PID=""
SECRETS=()

# Replace every generated password in the lines it reads with ***.
redact() {
  local line s
  while IFS= read -r line || [[ -n "$line" ]]; do
    for s in "${SECRETS[@]}"; do line=${line//"$s"/***}; done
    printf '%s\n' "$line"
  done
}

stop_pid() {
  local pid="$1" _
  [[ -n "$pid" ]] || return 0
  kill "$pid" 2>/dev/null || return 0
  for _ in $(seq 1 50); do
    kill -0 "$pid" 2>/dev/null || { wait "$pid" 2>/dev/null || true; return 0; }
    sleep 0.1
  done
  kill -9 "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
}

cleanup() {
  local status=$?
  trap - EXIT
  set +e
  if [[ $status -ne 0 ]]; then
    if [[ -n "$WORK" && -s "$WORK/api.log" ]]; then
      echo "--- last API log lines ---" >&2
      tail -n 20 "$WORK/api.log" | redact >&2
    fi
    echo "PHASE ${PHASE} ACCEPTANCE FAILED during step: ${STEP}" >&2
  fi
  stop_pid "$WEB_PID"
  stop_pid "$API_PID"
  [[ -n "$WORK" && -d "$WORK" ]] && rm -rf "$WORK"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

step() { STEP="$1"; echo "==> $1"; }

# Poll a URL until it answers 2xx, at most $2 seconds; fail if the process $3 dies meanwhile.
wait_for_url() {
  local url="$1" seconds="$2" pid="$3" i
  for ((i = 0; i < seconds * 2; i++)); do
    if curl -fsS -o /dev/null --max-time 2 "$url" 2>/dev/null; then return 0; fi
    kill -0 "$pid" 2>/dev/null || { echo "process for $url exited early" >&2; return 1; }
    sleep 0.5
  done
  echo "timed out waiting for $url" >&2
  return 1
}

port_free() {
  ! curl -s -o /dev/null --max-time 2 "$1" 2>/dev/null
}

# ---------------------------------------------------------------------------------------
step "check tools"
for tool in docker openssl curl node npm npx uv; do
  command -v "$tool" >/dev/null || { echo "missing required tool: $tool" >&2; exit 1; }
done
port_free "$API_URL/api/health" || { echo "port $API_PORT is already in use" >&2; exit 1; }
port_free "$WEB_URL/" || { echo "port $WEB_PORT is already in use" >&2; exit 1; }
unset CI  # let Playwright reuse the preview server started below

WORK="$(mktemp -d)"
chmod 700 "$WORK"
ADMIN_PW="$(openssl rand -hex 16)"
MANAGER_PW="$(openssl rand -hex 16)"
CLERK_PW="$(openssl rand -hex 16)"
UI_MANAGER_PW="$(openssl rand -hex 16)"
SECRETS=("$ADMIN_PW" "$MANAGER_PW" "$CLERK_PW" "$UI_MANAGER_PW")

step "start the development database"
bash "$ROOT/scripts/dev-db.sh" >/dev/null

step "recreate database ${DB_NAME}"
# The development database trusts local connections, so its roles carry no passwords.
docker exec -i sm-devdb psql -v ON_ERROR_STOP=1 -q -U postgres -d postgres >/dev/null <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sm_owner') THEN
    CREATE ROLE sm_owner LOGIN CREATEDB REPLICATION;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sm_app') THEN
    CREATE ROLE sm_app LOGIN;
  END IF;
END \$\$;
DROP DATABASE IF EXISTS ${DB_NAME} WITH (FORCE);
CREATE DATABASE ${DB_NAME} OWNER sm_owner;
SQL

step "generate a throwaway backup key"
KEY_FILE="$WORK/backup.key"
KEY_OUT="$(cd "$ROOT/api" && uv run supermarket gen-backup-key "$KEY_FILE")"
RECIPIENT="$(printf '%s\n' "$KEY_OUT" | sed -n 's/^Public recipient.*: \(age1[a-z0-9]*\)$/\1/p')"
[[ -n "$RECIPIENT" ]] || { echo "could not read the backup public key" >&2; exit 1; }

export SUPERMARKET_DATABASE_URL="postgresql+psycopg://sm_app@${DB_HOST}:${DB_PORT}/${DB_NAME}"
export SUPERMARKET_OWNER_DATABASE_URL="postgresql+psycopg://sm_owner@${DB_HOST}:${DB_PORT}/${DB_NAME}"
export SUPERMARKET_COOKIE_SECURE=false
export SUPERMARKET_BACKUP_DIR="$WORK/backups"
export SUPERMARKET_BACKUP_RECIPIENT="$RECIPIENT"
export SUPERMARKET_BACKUP_IDENTITY_FILE="$KEY_FILE"
export SUPERMARKET_PG_BIN_DIR="$ROOT/scripts/pg18-bin"
cli() { (cd "$ROOT/api" && uv run supermarket "$@"); }

step "migrate"
cli migrate

step "init the store and administrator"
SUPERMARKET_INIT_ADMIN_PASSWORD="$ADMIN_PW" cli init \
  --store-code MAIN --store-name "Main Store" --timezone UTC \
  --currency USD --exponent 2 --prices-include-tax --locale en \
  --admin-username admin --admin-display-name "Administrator"

step "create the manager and the stock clerk"
SUPERMARKET_NEW_USER_PASSWORD="$MANAGER_PW" cli create-user \
  --username manager --display-name "Morgan Manager" --role manager
SUPERMARKET_NEW_USER_PASSWORD="$CLERK_PW" cli create-user \
  --username clerk --display-name "Casey Clerk" --role stock_clerk

step "create the STD tax class at 15%"
cli create-tax-class --code STD --name Standard --rate 15

step "start the API on port ${API_PORT}"
(cd "$ROOT/api" && exec .venv/bin/uvicorn supermarket.asgi:asgi \
  --host 127.0.0.1 --port "$API_PORT" --log-level warning) >"$WORK/api.log" 2>&1 &
API_PID=$!
wait_for_url "$API_URL/api/health" 60 "$API_PID"

step "build the web client and start the preview on port ${WEB_PORT}"
(cd "$ROOT/web" && npm run build >"$WORK/build.log" 2>&1) || { cat "$WORK/build.log" >&2; exit 1; }
(cd "$ROOT/web" && exec ./node_modules/.bin/vite preview \
  --host 127.0.0.1 --port "$WEB_PORT" --strictPort) >"$WORK/web.log" 2>&1 &
WEB_PID=$!
wait_for_url "$WEB_URL/" 60 "$WEB_PID"
wait_for_url "$WEB_URL/api/health" 30 "$WEB_PID"  # the preview proxies /api to the API

step "run the phase 1 acceptance spec (real API)"
# Its own run, so a filter or config change that skips it cannot pass unnoticed: Playwright
# exits non-zero on "No tests found", and the summary must say exactly 6 passed, nothing else.
(
  cd "$ROOT/web"
  export E2E_ADMIN_PASSWORD="$ADMIN_PW" E2E_MANAGER_PASSWORD="$MANAGER_PW"
  export E2E_CLERK_PASSWORD="$CLERK_PW" E2E_UI_MANAGER_PASSWORD="$UI_MANAGER_PW"
  npx playwright test e2e/phase1.spec.ts --trace off 2>&1 | redact | tee "$WORK/phase1.log"
  exit "${PIPESTATUS[0]}"
)
grep -Eq '^[[:space:]]+6 passed' "$WORK/phase1.log" \
  || { echo "phase 1 spec: expected 6 passed" >&2; exit 1; }
if grep -Eq '^[[:space:]]+[0-9]+ (skipped|flaky|failed|did not run|interrupted)' "$WORK/phase1.log"; then
  echo "phase 1 spec: some tests were skipped, flaky or did not run" >&2
  exit 1
fi

step "run the other browser tests"
# Without the E2E_* passwords the config ignores phase1.spec.ts, so it does not run twice.
(
  cd "$ROOT/web"
  npx playwright test --trace off 2>&1 | redact
  exit "${PIPESTATUS[0]}"
)

step "back up the database"
cli backup

step "check the backup restores"
cli restore-check

step "stop the servers"
stop_pid "$WEB_PID"; WEB_PID=""
stop_pid "$API_PID"; API_PID=""

echo "PHASE 1 ACCEPTANCE OK"

# =======================================================================================
# Phase 2: a full trading day on two tills, reconciled; then the scan and sale latency check.
PHASE=2
DB2_NAME=sm_e2e_p2
P2_ADMIN_PW="$(openssl rand -hex 16)"
P2_USER_PW="$(openssl rand -hex 16)"  # the cashiers, supervisor and latency user (never used)
pin() { printf '%08d' "$(( $(od -An -N4 -tu4 /dev/urandom) % 100000000 ))"; }
PIN_A="$(pin)"; PIN_B="$(pin)"; PIN_SUP="$(pin)"; PIN_LAT="$(pin)"
SECRETS+=("$P2_ADMIN_PW" "$P2_USER_PW" "$PIN_A" "$PIN_B" "$PIN_SUP" "$PIN_LAT")

step "recreate database ${DB2_NAME}"
docker exec -i sm-devdb psql -v ON_ERROR_STOP=1 -q -U postgres -d postgres >/dev/null <<SQL
DROP DATABASE IF EXISTS ${DB2_NAME} WITH (FORCE);
CREATE DATABASE ${DB2_NAME} OWNER sm_owner;
SQL
export SUPERMARKET_DATABASE_URL="postgresql+psycopg://sm_app@${DB_HOST}:${DB_PORT}/${DB2_NAME}"
export SUPERMARKET_OWNER_DATABASE_URL="postgresql+psycopg://sm_owner@${DB_HOST}:${DB_PORT}/${DB2_NAME}"

step "migrate (phase 2)"
cli migrate

step "init the exponent-0 store and administrator"
SUPERMARKET_INIT_ADMIN_PASSWORD="$P2_ADMIN_PW" cli init \
  --store-code MAIN --store-name "Main Store" --timezone Asia/Baghdad \
  --currency IQD --exponent 0 --prices-include-tax --locale en \
  --admin-username admin --admin-display-name "Administrator"

step "create the cashiers, the supervisor and the latency-check user"
for spec in "cashier.a|Cashier A|cashier" "cashier.b|Cashier B|cashier" \
            "sup|Sam Supervisor|supervisor" "latency|Latency Check|supervisor"; do
  IFS='|' read -r u d r <<<"$spec"
  SUPERMARKET_NEW_USER_PASSWORD="$P2_USER_PW" cli create-user --username "$u" --display-name "$d" --role "$r"
done

step "create the STD tax class at 15%"
cli create-tax-class --code STD --name Standard --rate 15
# The rate starts now. The manual sale's time is typed to the minute, so it must not fall in the
# minute the rate started (it would predate the rate): start the day in the next minute.
sleep "$(( 61 - 10#$(date -u +%S) ))"

step "start the API on port ${API_PORT} (phase 2 database)"
(cd "$ROOT/api" && exec .venv/bin/uvicorn supermarket.asgi:asgi \
  --host 127.0.0.1 --port "$API_PORT" --log-level warning) >"$WORK/api.log" 2>&1 &
API_PID=$!
wait_for_url "$API_URL/api/health" 60 "$API_PID"

step "start the web preview on port ${WEB_PORT}"
(cd "$ROOT/web" && exec ./node_modules/.bin/vite preview \
  --host 127.0.0.1 --port "$WEB_PORT" --strictPort) >"$WORK/web.log" 2>&1 &
WEB_PID=$!
wait_for_url "$WEB_URL/" 60 "$WEB_PID"
wait_for_url "$WEB_URL/api/health" 30 "$WEB_PID"

step "run the phase 2 acceptance spec (real API): the trading day, seeded with the scale products"
# The spec's first step imports web/e2e/fixtures/{checkout,scale}-products.csv through the
# Import screen, then the day runs. The summary must say exactly 10 passed, nothing else.
(
  cd "$ROOT/web"
  export E2E_P2_ADMIN_PASSWORD="$P2_ADMIN_PW" E2E_P2_PIN_A="$PIN_A" E2E_P2_PIN_B="$PIN_B"
  export E2E_P2_PIN_SUP="$PIN_SUP"
  npx playwright test e2e/phase2.spec.ts --trace off 2>&1 | redact | tee "$WORK/phase2.log"
  exit "${PIPESTATUS[0]}"
)
grep -Eq '^[[:space:]]+10 passed' "$WORK/phase2.log" \
  || { echo "phase 2 spec: expected 10 passed" >&2; exit 1; }
if grep -Eq '^[[:space:]]+[0-9]+ (skipped|flaky|failed|did not run|interrupted)' "$WORK/phase2.log"; then
  echo "phase 2 spec: some tests were skipped, flaky or did not run" >&2
  exit 1
fi

step "seed 2,000 products, their batches and the latency till"
export SCAN_API_URL="$API_URL" SCAN_USERNAME=latency
LAT_TOKEN="$(cd "$ROOT/api" && E2E_P2_ADMIN_PASSWORD="$P2_ADMIN_PW" SCAN_PIN="$PIN_LAT" \
  uv run python "$ROOT/scripts/scan-latency.py" seed 2> >(redact >&2))"
[[ -n "$LAT_TOKEN" ]] || { echo "no device token from the seed" >&2; exit 1; }
SECRETS+=("$LAT_TOKEN")

step "time 300 scans (p95 at most 150 ms) and 100 sales of 15 lines (p95 at most 500 ms)"
(cd "$ROOT/api" && SCAN_DEVICE_TOKEN="$LAT_TOKEN" SCAN_PIN="$PIN_LAT" \
  uv run python "$ROOT/scripts/scan-latency.py" run 2>&1 | redact; exit "${PIPESTATUS[0]}")

step "verify the stock ledger"
cli verify-ledger

step "stop the servers (phase 2)"
stop_pid "$WEB_PID"; WEB_PID=""
stop_pid "$API_PID"; API_PID=""

echo "PHASE 2 ACCEPTANCE OK"

# =======================================================================================
# Phase 3: one shop day with promotions, a price list, shelf labels, a reduced sticker, a
# member, a gift card and a store credit note, reconciled in the Z and money-owed reports.
PHASE=3
DB3_NAME=sm_e2e_p3
P3_ADMIN_PW="$(openssl rand -hex 16)"
P3_MANAGER_PW="$(openssl rand -hex 16)"
P3_USER_PW="$(openssl rand -hex 16)"  # the cashier and the supervisor (never used: they sign in by PIN)
PIN_CASHIER="$(pin)"; PIN_SUP3="$(pin)"
SECRETS+=("$P3_ADMIN_PW" "$P3_MANAGER_PW" "$P3_USER_PW" "$PIN_CASHIER" "$PIN_SUP3")

step "recreate database ${DB3_NAME}"
docker exec -i sm-devdb psql -v ON_ERROR_STOP=1 -q -U postgres -d postgres >/dev/null <<SQL
DROP DATABASE IF EXISTS ${DB3_NAME} WITH (FORCE);
CREATE DATABASE ${DB3_NAME} OWNER sm_owner;
SQL
export SUPERMARKET_DATABASE_URL="postgresql+psycopg://sm_app@${DB_HOST}:${DB_PORT}/${DB3_NAME}"
export SUPERMARKET_OWNER_DATABASE_URL="postgresql+psycopg://sm_owner@${DB_HOST}:${DB_PORT}/${DB3_NAME}"

step "migrate (phase 3)"
cli migrate

step "init the store (USD, exponent 2, UTC) and administrator"
SUPERMARKET_INIT_ADMIN_PASSWORD="$P3_ADMIN_PW" cli init \
  --store-code MAIN --store-name "Main Store" --timezone UTC \
  --currency USD --exponent 2 --prices-include-tax --locale en \
  --admin-username admin --admin-display-name "Administrator"

step "create the manager, the cashier and the supervisor"
SUPERMARKET_NEW_USER_PASSWORD="$P3_MANAGER_PW" cli create-user \
  --username manager --display-name "Morgan Manager" --role manager
for spec in "cashier|Casey Cashier|cashier" "sup|Sam Supervisor|supervisor"; do
  IFS='|' read -r u d r <<<"$spec"
  SUPERMARKET_NEW_USER_PASSWORD="$P3_USER_PW" cli create-user --username "$u" --display-name "$d" --role "$r"
done

step "create the STD tax class at 15%"
cli create-tax-class --code STD --name Standard --rate 15

step "start the API on port ${API_PORT} (phase 3 database)"
(cd "$ROOT/api" && exec .venv/bin/uvicorn supermarket.asgi:asgi \
  --host 127.0.0.1 --port "$API_PORT" --log-level warning) >"$WORK/api.log" 2>&1 &
API_PID=$!
wait_for_url "$API_URL/api/health" 60 "$API_PID"

step "start the web preview on port ${WEB_PORT}"
(cd "$ROOT/web" && exec ./node_modules/.bin/vite preview \
  --host 127.0.0.1 --port "$WEB_PORT" --strictPort) >"$WORK/web.log" 2>&1 &
WEB_PID=$!
wait_for_url "$WEB_URL/" 60 "$WEB_PID"
wait_for_url "$WEB_URL/api/health" 30 "$WEB_PID"

step "run the phase 3 acceptance spec (real API): the pricing day, seeded with web/e2e/fixtures/pricing-products.csv"
# The spec's first test imports the catalogue through the Import screen and sets up the till and
# the pricing settings; then the day's eight steps run. The summary must say exactly 9 passed.
(
  cd "$ROOT/web"
  export E2E_P3_ADMIN_PASSWORD="$P3_ADMIN_PW" E2E_P3_MANAGER_PASSWORD="$P3_MANAGER_PW"
  export E2E_P3_PIN_CASHIER="$PIN_CASHIER" E2E_P3_PIN_SUP="$PIN_SUP3"
  npx playwright test e2e/phase3.spec.ts --trace off 2>&1 | redact | tee "$WORK/phase3.log"
  exit "${PIPESTATUS[0]}"
)
grep -Eq '^[[:space:]]+9 passed' "$WORK/phase3.log" \
  || { echo "phase 3 spec: expected 9 passed" >&2; exit 1; }
if grep -Eq '^[[:space:]]+[0-9]+ (skipped|flaky|failed|did not run|interrupted)' "$WORK/phase3.log"; then
  echo "phase 3 spec: some tests were skipped, flaky or did not run" >&2
  exit 1
fi

step "run the goods-in spec (phase 4): a delivery on a phone, with the connection cut in the middle"
# On phase 3's database, with products, a supplier, an order and clerks of its own.
(
  cd "$ROOT/web"
  export E2E_P4_ADMIN_PASSWORD="$P3_ADMIN_PW" E2E_P4_DB="$DB3_NAME"
  npx playwright test e2e/phase4-goods-in.spec.ts --trace off 2>&1 | redact | tee "$WORK/phase4.log"
  exit "${PIPESTATUS[0]}"
)
grep -Eq '^[[:space:]]+1 passed' "$WORK/phase4.log" \
  || { echo "goods-in spec: expected 1 passed" >&2; exit 1; }

step "run the expiry spec (phase 4): the morning round with a phone, and a sticker sold at the till"
(
  cd "$ROOT/web"
  export E2E_P4_ADMIN_PASSWORD="$P3_ADMIN_PW" E2E_P4_DB="$DB3_NAME"
  npx playwright test e2e/phase4-expiry.spec.ts --trace off 2>&1 | redact | tee "$WORK/phase4-expiry.log"
  exit "${PIPESTATUS[0]}"
)
grep -Eq '^[[:space:]]+1 passed' "$WORK/phase4-expiry.log" \
  || { echo "expiry spec: expected 1 passed" >&2; exit 1; }

step "run the count spec (phase 4): two phones, a sale in between, the connection cut, and a review"
(
  cd "$ROOT/web"
  export E2E_P4_ADMIN_PASSWORD="$P3_ADMIN_PW" E2E_P4_DB="$DB3_NAME"
  npx playwright test e2e/phase4-count.spec.ts --trace off 2>&1 | redact | tee "$WORK/phase4-count.log"
  exit "${PIPESTATUS[0]}"
)
grep -Eq '^[[:space:]]+1 passed' "$WORK/phase4-count.log" \
  || { echo "count spec: expected 1 passed" >&2; exit 1; }

step "verify the stock ledger (phase 3)"
cli verify-ledger

step "stop the servers (phase 3)"
stop_pid "$WEB_PID"; WEB_PID=""
stop_pid "$API_PID"; API_PID=""

echo "PHASE 3 ACCEPTANCE OK"

# ---------------------------------------------------------------------------------------
PHASE=4
DB4_NAME=sm_e2e_p4
P4_ADMIN_PW="$(openssl rand -hex 16)"
P4_MANAGER_PW="$(openssl rand -hex 16)"
P4_CLERK_PW="$(openssl rand -hex 16)"
P4_USER_PW="$(openssl rand -hex 16)"  # the cashier and the supervisor (never used: they sign in by PIN)
PIN_CASHIER4="$(pin)"; PIN_SUP4="$(pin)"
SECRETS+=("$P4_ADMIN_PW" "$P4_MANAGER_PW" "$P4_CLERK_PW" "$P4_USER_PW" "$PIN_CASHIER4" "$PIN_SUP4")

step "recreate database ${DB4_NAME}"
docker exec -i sm-devdb psql -v ON_ERROR_STOP=1 -q -U postgres -d postgres >/dev/null <<SQL
DROP DATABASE IF EXISTS ${DB4_NAME} WITH (FORCE);
CREATE DATABASE ${DB4_NAME} OWNER sm_owner;
SQL
export SUPERMARKET_DATABASE_URL="postgresql+psycopg://sm_app@${DB_HOST}:${DB_PORT}/${DB4_NAME}"
export SUPERMARKET_OWNER_DATABASE_URL="postgresql+psycopg://sm_owner@${DB_HOST}:${DB_PORT}/${DB4_NAME}"

step "migrate (phase 4)"
cli migrate

step "init the store (USD, exponent 2, UTC) and administrator"
SUPERMARKET_INIT_ADMIN_PASSWORD="$P4_ADMIN_PW" cli init \
  --store-code MAIN --store-name "Main Store" --timezone UTC \
  --currency USD --exponent 2 --prices-include-tax --locale en \
  --admin-username admin --admin-display-name "Administrator"

step "create the manager, the stock clerk, the cashier and the supervisor"
SUPERMARKET_NEW_USER_PASSWORD="$P4_MANAGER_PW" cli create-user \
  --username manager --display-name "Morgan Manager" --role manager
SUPERMARKET_NEW_USER_PASSWORD="$P4_CLERK_PW" cli create-user \
  --username clerk --display-name "Noor Clerk" --role stock_clerk
for spec in "cashier|Casey Cashier|cashier" "sup|Sam Supervisor|supervisor"; do
  IFS='|' read -r u d r <<<"$spec"
  SUPERMARKET_NEW_USER_PASSWORD="$P4_USER_PW" cli create-user --username "$u" --display-name "$d" --role "$r"
done

step "create the STD tax class at 15%"
cli create-tax-class --code STD --name Standard --rate 15

step "start the API on port ${API_PORT} (phase 4 database)"
(cd "$ROOT/api" && exec .venv/bin/uvicorn supermarket.asgi:asgi \
  --host 127.0.0.1 --port "$API_PORT" --log-level warning) >"$WORK/api.log" 2>&1 &
API_PID=$!
wait_for_url "$API_URL/api/health" 60 "$API_PID"

step "start the web preview on port ${WEB_PORT}"
(cd "$ROOT/web" && exec ./node_modules/.bin/vite preview \
  --host 127.0.0.1 --port "$WEB_PORT" --strictPort) >"$WORK/web.log" 2>&1 &
WEB_PID=$!
wait_for_url "$WEB_URL/" 60 "$WEB_PID"
wait_for_url "$WEB_URL/api/health" 30 "$WEB_PID"

step "run the phase 4 acceptance spec (real API): one shop week"
# The spec's first test imports the catalogue and sets up the till; then the week's eleven steps
# run. The summary must say exactly 12 passed.
(
  cd "$ROOT/web"
  export E2E_P4W_ADMIN_PASSWORD="$P4_ADMIN_PW" E2E_P4W_MANAGER_PASSWORD="$P4_MANAGER_PW" E2E_P4W_CLERK_PASSWORD="$P4_CLERK_PW"
  export E2E_P4W_PIN_CASHIER="$PIN_CASHIER4" E2E_P4W_PIN_SUP="$PIN_SUP4" E2E_P4W_DB="$DB4_NAME"
  npx playwright test e2e/phase4.spec.ts --trace off 2>&1 | redact | tee "$WORK/phase4-week.log"
  exit "${PIPESTATUS[0]}"
)
grep -Eq '^[[:space:]]+12 passed' "$WORK/phase4-week.log" \
  || { echo "phase 4 spec: expected 12 passed" >&2; exit 1; }
if grep -Eq '^[[:space:]]+[0-9]+ (skipped|flaky|failed|did not run|interrupted)' "$WORK/phase4-week.log"; then
  echo "phase 4 spec: some tests were skipped, flaky or did not run" >&2
  exit 1
fi

step "verify the stock ledger (phase 4)"
cli verify-ledger

step "stop the servers (phase 4)"
stop_pid "$WEB_PID"; WEB_PID=""
stop_pid "$API_PID"; API_PID=""

STEP="done"
echo "PHASE 4 ACCEPTANCE OK"
