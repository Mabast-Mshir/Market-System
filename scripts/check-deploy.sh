#!/usr/bin/env bash
# Live drill of the production stack: builds the images, starts everything with a throwaway
# configuration, and checks HTTPS, headers, roles, backups, restore check and WAL archiving.
# Uses its own compose project (smcheck) and volumes, and removes them at the end.
#
# Env: HTTPS_PORT/HTTP_PORT (default 18443/18080, so a running stack is not disturbed).
# Behind a proxy (HTTPS_PROXY set) builds use --network host, pass the proxy as build
# arguments and mount $SSL_CERT_FILE as the `extra_ca` build secret.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
cd "$HERE/.."
PROJECT=smcheck
TMP=$(mktemp -d)
ENV_FILE=$TMP/env
export HTTPS_PORT=${HTTPS_PORT:-18443} HTTP_PORT=${HTTP_PORT:-18080}
# The sandbox injects dummy cloud credentials; the stack must not inherit them.
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_DEFAULT_REGION SUPERMARKET_OFFSITE_TARGET \
  SUPERMARKET_BACKUP_RECIPIENT SUPERMARKET_S3_ENDPOINT_URL
DC=(docker compose -p "$PROJECT" --env-file "$ENV_FILE")
BASE=https://localhost:$HTTPS_PORT
PASS=0

step() { printf '\n== %s\n' "$*"; }
ok() { PASS=$((PASS + 1)); printf 'ok   %s\n' "$*"; }
fail() { printf 'FAIL %s\n' "$*" >&2; exit 1; }

cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then
    echo "--- deploy check FAILED (exit $status); recent logs:" >&2
    "${DC[@]}" logs --tail 25 2>&1 >&2 || true
  fi
  "${DC[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$TMP"
  exit "$status"
}
trap cleanup EXIT

. "$HERE/deploy-lib.sh"
ensure_docker

ADMIN_PW=$(openssl rand -hex 24)
write_env "$ENV_FILE"

step "validate compose file"
"${DC[@]}" config -q
ok "docker compose config -q"
"${DC[@]}" --profile tools config -q

step "build images"
build_images
ok "images built"

step "create backup key pair"
"${DC[@]}" run --rm keytool >"$TMP/keygen.out"
RECIPIENT=$(sed -n 's/^Public recipient.*: //p' "$TMP/keygen.out")
[[ "$RECIPIENT" == age1* ]] || fail "no recipient in gen-backup-key output"
echo "SUPERMARKET_BACKUP_RECIPIENT=$RECIPIENT" >>"$ENV_FILE"
ok "key pair generated (recipient $RECIPIENT)"

step "start the stack"
"${DC[@]}" up -d --no-build --wait --wait-timeout 240
for _ in $(seq 1 60); do
  [ "$(curl -fsk "$BASE/api/health" || true)" = '{"status":"ok","database":"ok"}' ] && break
  sleep 2
done
[ "$(curl -fsk "$BASE/api/health")" = '{"status":"ok","database":"ok"}' ] || fail "health"
ok "https $BASE/api/health through Caddy"

step "security headers and SPA fallback"
headers=$(curl -sk -D - -o /dev/null "$BASE/some/spa/route")
grep -qi "^content-security-policy: default-src 'self'; frame-ancestors 'none'" <<<"$headers" || fail "CSP"
grep -qi '^x-content-type-options: nosniff' <<<"$headers" || fail "nosniff"
grep -qi '^referrer-policy: same-origin' <<<"$headers" || fail "referrer-policy"
grep -qi '^HTTP/.* 200' <<<"$headers" || fail "SPA fallback did not return 200"
page=$(curl -fsk "$BASE/some/spa/route")
grep -q '<div id="root">' <<<"$page" || fail "SPA fallback is not the built app"
asset=$(grep -o '/assets/[^"]*\.js' <<<"$page" | head -1)
[ -n "$asset" ] || fail "built index.html references no script asset"
curl -fsk -o /dev/null "$BASE$asset" || fail "built script asset $asset not served"
grep -q '<script>' <<<"$page" && fail "index.html has an inline script (blocked by the CSP)"
ok "CSP, nosniff, referrer-policy present; unknown path falls back to the built app (script asset served, no inline script)"

step "caching: index.html revalidated, assets immutable, missing asset 404"
for path in / /some/spa/route /index.html; do
  grep -qi '^cache-control: no-cache' <<<"$(curl -sk -D - -o /dev/null "$BASE$path")" \
    || fail "$path is not Cache-Control: no-cache"
done
asset_headers=$(curl -sk -D - -o /dev/null "$BASE$asset")
grep -qi '^cache-control: public, max-age=31536000, immutable' <<<"$asset_headers" \
  || fail "asset $asset is not cached as immutable"
code=$(curl -sk -o /dev/null -w '%{http_code}' "$BASE/assets/no-such-file-0000.js")
[ "$code" = "404" ] || fail "missing asset returned $code, expected 404 (no SPA fallback)"
ok "index.html no-cache; /assets/* immutable; a missing asset is a 404"

step "ports: only Caddy publishes"
[ -z "$(docker port "$("${DC[@]}" ps -q db)")" ] || fail "db port is published"
[ -n "$(docker port "$("${DC[@]}" ps -q web)" 443)" ] || fail "caddy does not publish 443"
ok "db port not published; Caddy publishes 80/443"

step "containers run as non-root"
[ "$("${DC[@]}" exec -T web id -u)" != "0" ] || fail "web (Caddy) runs as root"
[ "$("${DC[@]}" exec -T api id -u)" = "999" ] || fail "api is not uid 999"
[ "$("${DC[@]}" exec -T worker id -u)" = "999" ] || fail "worker is not uid 999"
ok "web uid $("${DC[@]}" exec -T web id -u); api and worker uid 999"
[ "$(docker inspect -f '{{.HostConfig.SecurityOpt}}' "$("${DC[@]}" ps -q web)")" = "[no-new-privileges:true]" ] \
  || fail "web lacks no-new-privileges"
ok "web has no-new-privileges"

step "API container holds no owner credentials"
"${DC[@]}" exec -T api sh -c 'env | grep -q "^SUPERMARKET_OWNER_DATABASE_URL=" && exit 1; exit 0' \
  || fail "api container has SUPERMARKET_OWNER_DATABASE_URL"
docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$("${DC[@]}" ps -q api)" \
  | grep -qi 'sm_owner' && fail "api container configuration mentions sm_owner"
"${DC[@]}" exec -T worker sh -c 'test -n "$SUPERMARKET_OWNER_DATABASE_URL"' \
  || fail "worker lacks the owner URL"
ok "api environment has no owner URL (worker has it)"

step "archive settings: fsync in archive_command, 30-minute archive_timeout"
cmd=$("${DC[@]}" exec -T db psql -X -U postgres -tAc "show archive_command")
grep -q 'sync /wal-archive/%f.tmp && mv' <<<"$cmd" || fail "archive_command does not fsync the copy"
grep -q '&& sync /wal-archive; fi' <<<"$cmd" || fail "archive_command does not fsync the directory"
[ "$("${DC[@]}" exec -T db psql -X -U postgres -tAc "show archive_timeout")" = "30min" ] \
  || fail "archive_timeout is not 30min"
ok "archive_command fsyncs file and directory; archive_timeout 30min"

step "archive_command: absent, identical, different, larger, truncated"
"${DC[@]}" exec -T -u postgres db bash -c '
set -u
cmd=$(psql -U postgres -tAc "show archive_command")
f=ZZTESTSEG
run() { sh -c "$(printf %s "$cmd" | sed "s#%p#/tmp/p#g; s#%f#$f#g")"; }
rm -f /wal-archive/$f /wal-archive/$f.tmp; echo one >/tmp/p
run || { echo "absent: expected success"; exit 1; }
cmp -s /tmp/p /wal-archive/$f || { echo "absent: not copied"; exit 1; }
[ ! -e /wal-archive/$f.tmp ] || { echo "tmp left behind"; exit 1; }
run || { echo "identical: expected success"; exit 1; }
echo two >/tmp/p
if run; then echo "different: expected failure"; exit 1; fi
[ "$(cat /wal-archive/$f)" = one ] || { echo "different: archived file was overwritten"; exit 1; }
echo x >/tmp/p
if run; then echo "larger archived copy: expected failure"; exit 1; fi
[ "$(cat /wal-archive/$f)" = one ] || { echo "larger: archived file was overwritten"; exit 1; }
printf on >/wal-archive/$f  # a copy truncated by a power cut
echo one >/tmp/p
run || { echo "truncated copy: expected success"; exit 1; }
cmp -s /tmp/p /wal-archive/$f || { echo "truncated copy: not replaced"; exit 1; }
[ ! -e /wal-archive/$f.tmp ] || { echo "tmp left behind after replacing"; exit 1; }
rm -f /wal-archive/$f /tmp/p
' || fail "archive_command cases"
ok "archive_command: absent copies atomically, identical succeeds, different or larger fails untouched, truncated copy replaced"

step "supermarket init (admin password from the environment)"
export SUPERMARKET_INIT_ADMIN_PASSWORD=$ADMIN_PW
"${DC[@]}" exec -T -e SUPERMARKET_INIT_ADMIN_PASSWORD worker supermarket init \
  --store-code MAIN --store-name "Main Store" --timezone UTC --currency USD --exponent 2 \
  --prices-include-tax --admin-username admin --admin-display-name Admin
unset SUPERMARKET_INIT_ADMIN_PASSWORD
ok "init"

step "login sets a Secure cookie"
cookie=$(curl -sk -D - -o /dev/null -H 'Content-Type: application/json' \
  -d "{\"username\":\"admin\",\"password\":\"$ADMIN_PW\"}" "$BASE/api/auth/login")
grep -qi '^HTTP/.* 200' <<<"$cookie" || fail "login failed"
grep -i '^set-cookie:' <<<"$cookie" | grep -qi 'secure' || fail "cookie is not Secure"
ok "login ok, cookie Secure"

step "database roles"
psql_as() { # psql_as ROLE PASSWORD_VAR SQL : over TCP so scram-sha-256 applies
  "${DC[@]}" exec -T db sh -c \
    "PGPASSWORD=\"\$$2\" psql -X -h db -U $1 -d supermarket -tAc \"\$0\"" "$3"
}
attrs=$(psql_as sm_app SM_APP_PASSWORD \
  "select concat(rolsuper::int, rolcreatedb::int, rolreplication::int) from pg_roles where rolname='sm_app'")
[ "$attrs" = "000" ] || fail "sm_app has extra attributes ($attrs)"
attrs=$(psql_as sm_owner SM_OWNER_PASSWORD \
  "select concat(rolsuper::int, rolcreatedb::int, rolreplication::int) from pg_roles where rolname='sm_owner'")
[ "$attrs" = "011" ] || fail "sm_owner attributes wrong ($attrs)"
ok "sm_app LOGIN only; sm_owner LOGIN CREATEDB REPLICATION"
for stmt in "update audit_log set action = action" "delete from audit_log"; do
  if out=$(psql_as sm_app SM_APP_PASSWORD "$stmt" 2>&1); then fail "sm_app could run: $stmt"; fi
  grep -qi 'permission denied' <<<"$out" || fail "unexpected error for '$stmt': $out"
done
ok "sm_app cannot UPDATE or DELETE audit_log"
if "${DC[@]}" exec -T db sh -c 'PGPASSWORD="$SM_APP_PASSWORD" psql -X -h db -U sm_app -d supermarket -c "select 1"' \
  >/dev/null 2>&1; then ok "sm_app connects over the network with scram"; else fail "sm_app cannot connect"; fi
if "${DC[@]}" exec -T db sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -X -h db -U postgres -d supermarket -c "select 1"' \
  >/dev/null 2>&1; then fail "superuser can log in over the network"; fi
ok "postgres superuser cannot log in over the network"

step "volumes"
"${DC[@]}" exec -T worker sh -c '! touch /identity/x 2>/dev/null' || fail "identity writable on worker"
"${DC[@]}" exec -T worker test -r /identity/identity.txt || fail "worker cannot read identity"
"${DC[@]}" exec -T api sh -c 'test -z "$(ls -A /identity)"' || fail "identity visible to api"
"${DC[@]}" exec -T web sh -c '! test -e /identity' || fail "identity visible to web"
ok "identity read-only on worker only"

step "identity restore on a fresh machine (documented keytool command)"
"${DC[@]}" run --rm --no-deps -T worker cat /identity/identity.txt >"$TMP/identity.txt"
"${DC[@]}" run --rm --no-deps -T keytool sh -c 'rm /identity/identity.txt'
"${DC[@]}" run --rm --no-deps -T keytool sh -c 'umask 077; cat > /identity/identity.txt' <"$TMP/identity.txt"
[ "$("${DC[@]}" exec -T worker stat -c '%a %U' /identity/identity.txt)" = "600 postgres" ] || fail "identity mode/owner"
ok "identity written back into the volume (mode 600, owner postgres)"

step "backup and restore check (inside the worker)"
"${DC[@]}" exec -T worker supermarket backup
"${DC[@]}" exec -T worker supermarket restore-check
ok "supermarket backup + restore-check"

step "base backup"
"${DC[@]}" exec -T worker python -c \
  "from supermarket.ops.jobs import job_base_backup; from supermarket.core.settings import Settings; from supermarket.core.clock import SystemClock; print(job_base_backup(Settings(), SystemClock()))"
ok "job_base_backup (pg_basebackup over replication as sm_owner)"

step "WAL archiving"
"${DC[@]}" exec -T db psql -X -U postgres -d supermarket -qtAc "select pg_switch_wal()" >/dev/null
found=""
for _ in $(seq 1 30); do
  found=$("${DC[@]}" exec -T db sh -c 'ls /wal-archive | grep -E "^[0-9A-F]{24}$" | head -1' || true)
  [ -n "$found" ] && break
  sleep 1
done
[ -n "$found" ] || fail "no WAL segment in /wal-archive"
leftover=$("${DC[@]}" exec -T db sh -c 'ls /wal-archive | grep -c "\.tmp$" || true')
[ "$leftover" = "0" ] || fail "temporary archive file left behind"
"${DC[@]}" exec -T worker sh -c "test -r /wal-archive/$found && touch /wal-archive/probe && rm /wal-archive/probe" \
  || fail "worker cannot read/write the WAL archive"
ok "WAL segment $found archived atomically; worker can read and write the archive"

step "oversized upload"
head -c $((51 * 1024 * 1024)) /dev/zero >"$TMP/big.bin"
code=$(curl -sk -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/octet-stream' \
  --data-binary "@$TMP/big.bin" "$BASE/api/catalogue/import")
[ "$code" = "413" ] || fail "oversized upload returned $code, expected 413"
ok "51 MiB upload rejected with 413"

printf '\nDEPLOY CHECK OK (%d checks)\n' "$PASS"
