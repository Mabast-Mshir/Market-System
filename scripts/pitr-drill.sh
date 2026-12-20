#!/usr/bin/env bash
# Rehearsal of the point-in-time recovery in docs/operations/backup-and-restore.md §4.
# It performs the documented steps against a throwaway stack (project smpitr, alternate
# ports, everything removed at the end): base backup, rows, a target time, a "mistake",
# archive, copy out, decrypt, replay to the target, then asserts the mistake is gone.
#
# Must run as root (the documented steps chown to uid 999). It works in its own uniquely
# named directory under the repository (restore-drill.XXXXXX) and deletes only that; it never
# touches ./restore, the documentation's directory for a real recovery.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "pitr-drill.sh must run as root (try: sudo $0)" >&2; exit 1; }

HERE=$(cd "$(dirname "$0")" && pwd)
cd "$HERE/.."
ROOT=$PWD
PROJECT=smpitr
NET=smpitr-recovery
REC=smpitr-recovered
TMP=$(mktemp -d)
ENV_FILE=$TMP/env
export HTTPS_PORT=${HTTPS_PORT:-19443} HTTP_PORT=${HTTP_PORT:-19080}
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_DEFAULT_REGION SUPERMARKET_OFFSITE_TARGET \
  SUPERMARKET_BACKUP_RECIPIENT SUPERMARKET_S3_ENDPOINT_URL
DC=(docker compose -p "$PROJECT" --env-file "$ENV_FILE")
. "$HERE/deploy-lib.sh"

step() { printf '\n== %s\n' "$*"; }
fail() { printf 'FAIL %s\n' "$*" >&2; exit 1; }
sql() { "${DC[@]}" exec -T db psql -X -U postgres -d supermarket -qtAc "$1"; }

cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then
    echo "--- PITR drill FAILED (exit $status)" >&2
    docker logs --tail 30 "$REC" >&2 2>&1 || true
  fi
  docker rm -f "$REC" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  "${DC[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  # pgdata/wal belong to uid 999 after the drill
  if [ -n "${DRILL_DIR:-}" ]; then   # only what this run created (files are owned by uid 999)
    docker run --rm -v "$ROOT:/t" --entrypoint rm postgres:18 -rf "/t/$DRILL_DIR" >/dev/null 2>&1 || true
  fi
  rm -rf "$TMP"
  exit "$status"
}
trap cleanup EXIT

ensure_docker
write_env "$ENV_FILE"
step "build and start a throwaway stack"
build_images >/dev/null
"${DC[@]}" run --rm keytool >"$TMP/keygen.out"
echo "SUPERMARKET_BACKUP_RECIPIENT=$(sed -n 's/^Public recipient.*: //p' "$TMP/keygen.out")" >>"$ENV_FILE"
"${DC[@]}" up -d --no-build --wait --wait-timeout 240

step "data before the base backup, then the base backup"
sql "create table drill(id serial primary key, note text not null)"
sql "alter table drill owner to sm_owner"   # like the real tables, owned by sm_owner
sql "insert into drill(note) values ('before-1'), ('before-2')"
"${DC[@]}" exec -T worker python -c \
  "from supermarket.ops.jobs import job_base_backup; from supermarket.core.settings import Settings; from supermarket.core.clock import SystemClock; print(job_base_backup(Settings(), SystemClock()))"

step "work after the base backup, the target time, then the mistake"
sql "insert into drill(note) values ('after-base')"
sleep 2
TARGET=$(sql "select to_char(now() at time zone 'UTC', 'YYYY-MM-DD HH24:MI:SS.US') || '+00'")
echo "target time: $TARGET"
sleep 2
sql "insert into drill(note) values ('MISTAKE')"

# ---- §4 of the documentation starts here ------------------------------------------------
step "0. archive the live WAL (pg_switch_wal)"
SEG=$(sql "select pg_walfile_name(pg_switch_wal())")
for _ in $(seq 1 60); do
  "${DC[@]}" exec -T db test -f "/wal-archive/$SEG" && break
  sleep 1
done
"${DC[@]}" exec -T db test -f "/wal-archive/$SEG" || fail "segment $SEG was not archived"
echo "archived $SEG"

step "1. copy the base backup, the WAL archive and the identity out"
R=$(mktemp -d "restore-drill.XXXXXX")   # not ./restore: that is for a real recovery
DRILL_DIR=$R; chmod 755 "$R"   # the containers (uid 999) read it
BASE_FILE=$("${DC[@]}" exec -T worker sh -c 'ls /backups | grep -E "^base-.*\.tar\.gz\.age$" | sort | tail -1')
"${DC[@]}" cp "worker:/backups/$BASE_FILE" "$R/"
"${DC[@]}" cp db:/wal-archive "$R/wal"
"${DC[@]}" run --rm --no-deps -T worker cat /identity/identity.txt >"$R/identity.txt"

step "2. decrypt the base backup"
if command -v age >/dev/null; then
  age -d -i "$R/identity.txt" -o "$R/base.tar.gz" "$R/$BASE_FILE"
else
  docker run --rm -u "$(id -u):$(id -g)" -v "$PWD/$R:/work" supermarket-api:local python -c "
import sys, pathlib, pyrage
ident = pyrage.x25519.Identity.from_str(
    next(w for w in pathlib.Path('/work/identity.txt').read_text().split() if w.startswith('AGE-SECRET-KEY-')))
for name in sys.argv[1:]:
    p = pathlib.Path('/work') / name
    p.with_suffix('').write_bytes(pyrage.decrypt(p.read_bytes(), [ident]))
" "$BASE_FILE"
  mv "$R/${BASE_FILE%.age}" "$R/base.tar.gz"
fi

step "3. unpack, configure the recovery target, fix ownership"
mkdir "$R/pgdata"
tar -xzf "$R/base.tar.gz" -C "$R/pgdata" --no-same-owner
cat >>"$R/pgdata/postgresql.auto.conf" <<CONF
restore_command = 'cp /restore/wal/%f "%p"'
recovery_target_time = '$TARGET'
recovery_target_action = 'promote'
CONF
touch "$R/pgdata/recovery.signal"
chmod 700 "$R/pgdata"
chown -R 999:999 "$R/pgdata" "$R/wal"

step "4. start PostgreSQL 18 on the recovered data"
docker network create "$NET" >/dev/null
docker run -d --name "$REC" --network "$NET" \
  -v "$PWD/$R/pgdata:/var/lib/postgresql/18/docker" -v "$PWD/$R/wal:/restore/wal:ro" postgres:18 >/dev/null
for _ in $(seq 1 90); do
  [ "$(docker exec "$REC" psql -U postgres -d supermarket -tAc 'select pg_is_in_recovery()' 2>/dev/null || true)" = "f" ] && break
  sleep 1
done
docker logs "$REC" 2>&1 | grep -E "recovery stopping|redo done|ready to accept" || true

step "5. check the data"
rows=$(docker exec "$REC" psql -U postgres -d supermarket -tAc "select string_agg(note, ',' order by id) from drill")
echo "rows after recovery: $rows"
[ "$rows" = "before-1,before-2,after-base" ] || fail "unexpected rows: $rows (MISTAKE must be absent)"
echo "live server still has: $(sql "select string_agg(note, ',' order by id) from drill")"

step "5b. verify-ledger against the recovered cluster"
set -a; . "$ENV_FILE"; set +a
export SUPERMARKET_DATABASE_URL="postgresql+psycopg://sm_app:$SM_APP_PASSWORD@$REC:5432/supermarket"
export SUPERMARKET_OWNER_DATABASE_URL="postgresql+psycopg://sm_owner:$SM_OWNER_PASSWORD@$REC:5432/supermarket"
docker run --rm --network "$NET" -e SUPERMARKET_DATABASE_URL -e SUPERMARKET_OWNER_DATABASE_URL \
  supermarket-api:local supermarket verify-ledger
unset SUPERMARKET_DATABASE_URL SUPERMARKET_OWNER_DATABASE_URL

step "6. put it into service: dump the recovered database, restore into a database of the stack"
docker exec "$REC" pg_dump -U postgres -Fc supermarket >"$R/recovered.dump"
[ -s "$R/recovered.dump" ] || fail "empty dump"
export PGPASSWORD=$SM_OWNER_PASSWORD
"${DC[@]}" exec -T -e PGPASSWORD db createdb -h db -U sm_owner drill_restore
"${DC[@]}" run --rm --no-deps -T -v "$PWD/$R:/work:ro" -e PGPASSWORD worker \
  pg_restore -h db -U sm_owner -d drill_restore --exit-on-error /work/recovered.dump
got=$("${DC[@]}" exec -T db psql -X -U postgres -d drill_restore -tAc "select string_agg(note, ',' order by id) from drill")
[ "$got" = "before-1,before-2,after-base" ] || fail "restored copy has: $got"
echo "restored copy has: $got"

printf '\nPITR DRILL OK\n'
