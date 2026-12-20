# Backups and restore

What runs automatically (the `worker` service, store time zone):

| Job | When | What |
| --- | --- | --- |
| `backup` | daily 02:30 | encrypted `pg_dump` of the database into `/backups` (+ offsite) |
| `base_backup` | Sunday 03:00 | encrypted physical base backup; prunes to the newest 4; cleans the local WAL archive |
| `restore_check` | Sunday 04:30 | restores the latest dump into a scratch database and compares it with its manifest |
| `wal_offsite_sync` | every 5 min | encrypts and uploads new WAL segments to the offsite target; fails (after uploading the rest) if an archived segment that recovery still needs is truncated |
| `disk_space` | hourly | checks free space where `/backups` and `/wal-archive` live; fails below 5 GiB or 10 % free |

`wal_offsite_sync` records a run on the operations status page when it uploaded something or
failed; a closed shop writes no WAL, so most runs have nothing to do and are not recorded. It
still records a run at least every 12 hours, saying whether an offsite target is configured
(only the worker has that setting; the status page reads it from the latest run). With a target,
**24 hours without a successful run is a warning** ("Off-site log sync is overdue"): the worker
is stopped or the sync hangs. Without a target it is never overdue. A failed run is a warning (for
example a truncated segment, or an unreachable bucket), as is a failed `disk_space` check; the
first successful run after a failure clears it. The disk thresholds are
`SUPERMARKET_DISK_LOW_FREE_GIB` and `SUPERMARKET_DISK_LOW_FREE_PERCENT` (worker environment).

### A truncated WAL segment ("Off-site log sync failed")

After a power cut an archived segment can be left shorter than a full segment (16 MiB). If
PostgreSQL had not yet marked that segment as archived, it archives it again after the restart
and the archive command **replaces the short copy by itself** (it replaces an archived copy only
when it is shorter than PostgreSQL's segment; a same-size or larger different copy is never
overwritten, and archiving then stops with errors in the `db` log). Otherwise the short copy
stays: a short segment untouched for 10 minutes is a hole in the archive, and point-in-time
recovery cannot replay past it. This is expected after a power cut; nothing is wrong with the
database itself.
The sync never uploads a short segment, but it **still uploads every full one**, and then
fails, listing the short ones (`short_segments` in the job's detail on the status page, or
`docker compose exec db psql -U postgres -d supermarket -c "select detail from ops_job_runs
where job = 'wal_offsite_sync' order by started_at desc limit 1"`).

What to do:

1. **Take a new base backup** now, rather than waiting for Sunday:
   ```bash
   docker compose exec -T worker python -c "from supermarket.ops.jobs import job_base_backup; from supermarket.core.settings import Settings; from supermarket.core.clock import SystemClock; print(job_base_backup(Settings(), SystemClock()))"
   ```
   It starts in a newer WAL segment, so recovery from it never needs the short one.
2. The warning clears on the next sync (within 5 minutes): a short segment older than the
   newest base backup's start WAL file (`start_wal_file` in its manifest) no longer fails the
   run; it is listed as `ignored_short_segments` instead. The short file stays in the archive
   until weekly cleanup removes it (when no kept base backup needs it, up to about four weeks).
   Until then, recovery to a time *before* the hole works only from an older base backup up to
   the hole.
3. If the warning does not clear (no readable base backup manifest, or the short segment is
   newer than the new base backup's start), you can move the file aside. It is useless for
   recovery anyway; keep it, do not delete it:
   ```bash
   docker compose exec -u postgres db sh -c 'mkdir -p /wal-archive/short && mv /wal-archive/<SEGMENT> /wal-archive/short/'
   ```
   The sync and cleanup ignore subdirectories. Then take a base backup as in step 1, because
   recovery cannot pass that point.

PostgreSQL archives every WAL segment to the `wal-archive` volume (`archive_mode=on`,
`archive_timeout=1800`). The archive command copies to `<segment>.tmp`, flushes it to disk,
renames it and flushes the directory, so a half-copied segment never has its final name and an
archived segment survives a power cut. If the segment is already archived, an identical copy is
success, a shorter one (truncated) is replaced the same way, and any other difference is a
failure. `SUPERMARKET_WAL_SEGMENT_SIZE` (default 16 MiB) must
match the cluster's `--wal-segsize`; do not change either.

**What point-in-time recovery can lose.** A WAL segment is archived when it is full or, while
the database is busy, at most 30 minutes after its first change (`archive_timeout=1800`). If the
server's disk is lost, the changes not yet archived are lost with it: **up to 30 minutes of
work** (less on a busy day, when segments fill sooner). On top of that, the offsite copy lags the
local archive by up to five minutes (the sync interval). The timeout is not shorter on purpose:
each forced switch writes a whole 16 MiB segment, so 5 minutes filled the archive with about
4.5 GiB a day even with the shop closed. If the live server is still running when you recover,
step 0 of §4 archives the last minutes first, and nothing is lost.

Backups are encrypted with [age](https://age-encryption.org) to a public key; the server holds
the private identity only in the `backup-identity` volume, mounted read-only into the worker
(for the restore check) and nowhere else.

## 1. Generate the key pair (once)

```bash
docker compose run --rm keytool
```

It prints the public key (set it as `SUPERMARKET_BACKUP_RECIPIENT` in `.env`) and writes the
identity to the `backup-identity` volume as `/identity/identity.txt`. It refuses to overwrite
an existing key. **Whoever has the identity can read every backup; without it no backup can be
restored.** Print it and store the paper copy offline (a safe, not the server room). The worker has the
identity read-only, so to display it:

```bash
docker compose run --rm --no-deps worker cat /identity/identity.txt
```

Also keep a copy on an encrypted USB stick, kept apart from the backups themselves.

## 2. Offsite storage

Set in `.env` (the worker passes them through):

- `SUPERMARKET_OFFSITE_TARGET=s3://my-bucket/supermarket` (any S3-compatible service), or
  `file:///mnt/nas/supermarket` for a mounted disk (mount it into the worker in a
  `docker-compose.override.yml`).
- For S3: `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_DEFAULT_REGION`, and
  `SUPERMARKET_S3_ENDPOINT_URL` for non-AWS services. Use a key limited to that bucket.

Restart the worker (`docker compose up -d worker`). Dumps, base backups and their manifests are
copied offsite after each job; WAL under `wal/` every five minutes. Everything offsite is
encrypted. Test it: `docker compose exec worker supermarket backup` and look in the bucket.

### Pruning offsite WAL

The worker prunes local dumps, base backups (offsite too) and the local WAL archive, but
**never prunes the offsite `wal/` prefix**. Do it yourself, on this rule: offsite WAL older than
the *oldest kept offsite base backup's start WAL file* can be deleted; never delete anything
newer. The start file is the `start_wal_file` field in that base backup's
`base-<time>.tar.gz.age.manifest.json`. A segment name sorts in log order, so "older" means a
smaller name within the same timeline.

- S3 lifecycle rule (simplest): expire objects under `wal/` after a fixed age longer than four
  weekly base backups, e.g. 45 days. Four base backups are kept (about four weeks), so 45 days
  always covers the oldest kept one. If base backups ever stop succeeding, the rule would eat
  the WAL you need: watch the operations status page.
- Manually: read `start_wal_file` from the oldest kept manifest, list what would go, check the
  list by eye, then delete it (same timeline only; never touch `.history` files or newer names):

  ```bash
  START=000000010000000000000042       # start_wal_file of the oldest kept base backup
  BUCKET=s3://my-bucket/supermarket/wal/
  aws s3 ls "$BUCKET" | awk '{print $4}' | grep -E "^${START:0:8}[0-9A-F]{16}\.age\$" \
    | while read -r f; do [[ "${f%.age}" < "$START" ]] && echo "$f"; done > to-delete.txt
  cat to-delete.txt                   # check it
  xargs -a to-delete.txt -I{} aws s3 rm "$BUCKET{}"
  ```

## 3. Restoring the nightly dump

On a new or repaired machine, install Docker and this repository, create `.env`, and start only
the database (`docker compose up -d db`; the init script creates the roles and database
`supermarket`). **A restore elsewhere needs the `sm_owner` and `sm_app` roles to exist first**
(the dump references them). On a plain PostgreSQL 18 server that is not this stack:

```sql
CREATE ROLE sm_owner LOGIN CREATEDB REPLICATION PASSWORD '...';
CREATE ROLE sm_app LOGIN PASSWORD '...';
CREATE DATABASE supermarket OWNER sm_owner;
```

Decrypt the dump. The identity is the paper or USB copy. With the `age` tool installed:

```bash
age -d -i identity.txt -o supermarket.dump supermarket-20261218T023000Z.dump.age
```

Without `age`, the worker image can decrypt (in memory, fine for a dump; use `age` for large
base backups). Put `identity.txt` and the `.age` files in the current directory:

```bash
docker run --rm -u "$(id -u):$(id -g)" -v "$PWD:/work" supermarket-api:local python -c "
import sys, pathlib, pyrage
ident = pyrage.x25519.Identity.from_str(
    next(w for w in pathlib.Path('/work/identity.txt').read_text().split() if w.startswith('AGE-SECRET-KEY-')))
for name in sys.argv[1:]:
    p = pathlib.Path('/work') / name
    p.with_suffix('').write_bytes(pyrage.decrypt(p.read_bytes(), [ident]))
" supermarket-20261218T023000Z.dump.age
```

(each `X.age` becomes `X`; pass several names to decrypt several files).

Restore into this stack. The database is reachable only inside the compose network, so run
`pg_restore` from the worker image, which has the PostgreSQL 18 tools. The order on a fresh
machine is: put the backup identity back, database, restore, then everything else.

**Identity first.** A fresh machine has an empty `backup-identity` volume, and the weekly restore
check (and every restore) needs the private key. Write the paper/USB copy back into the volume
(through the `keytool` service, which mounts it writable; the file is created mode 600):

```bash
docker compose run --rm --no-deps -T keytool sh -c 'umask 077; cat > /identity/identity.txt' < identity.txt
docker compose run --rm --no-deps -T worker head -c 20 /identity/identity.txt     # check it is there
```

(Or start over with `docker compose run --rm keytool`, put the new public key into
`SUPERMARKET_BACKUP_RECIPIENT`, and keep the old identity for the old backups: it can still decrypt
them, but only the new one will decrypt new ones.)

**Offsite prefix second, before anything starts the worker.** A restore makes a fresh cluster,
which starts its WAL numbering again (`000000010000000000000001`), while the offsite `wal/` prefix
still holds the *old* cluster's segments under the same names. The WAL sync skips names that
already exist offsite, so the new cluster's segments would silently never be uploaded until it
passed the old one's highest number, and one prefix would mix two clusters' WAL. So, now, edit
`.env`: point `SUPERMARKET_OFFSITE_TARGET` at a new prefix or bucket (for example
`s3://my-bucket/supermarket-restored-20261222`) and keep the old prefix until the backups in it
have expired. (The application does not detect this itself; this step is the safeguard. The
`docker compose up -d` below starts the worker, so the edit must come first.)

Then the database and the restore:

```bash
docker compose up -d db                    # creates the roles and the empty database
set -a; . ./.env; set +a
export PGPASSWORD="$SM_OWNER_PASSWORD"     # passed by name below, never typed on a command line
docker compose run --rm --no-deps -T -v "$PWD:/work:ro" -e PGPASSWORD worker \
  pg_restore -h db -U sm_owner -d supermarket --exit-on-error /work/supermarket.dump
unset PGPASSWORD
docker compose up -d                       # starts everything, the worker too; migrate reports "Database is up to date."
docker compose exec worker supermarket verify-ledger
```

When the restored system is checked, delete the decrypted dump and `identity.txt` from the
working directory (`shred -u` where available): the identity decrypts every backup.

On a plain PostgreSQL 18 server that is not this stack (roles created as above) use
`pg_restore --dbname "postgresql://sm_owner@host/supermarket" --exit-on-error supermarket.dump`.

## 4. Point-in-time recovery

Base backup + archived WAL lets you stop just before a mistake (a wrong bulk update, a deleted
catalogue). **Rehearse it before you need it:** `scripts/pitr-drill.sh` performs exactly the steps
below on a throwaway stack (base backup, rows, target time, a "mistake", copy out, decrypt, replay,
assertions) and prints `PITR DRILL OK`. Then do it once with your real backups on a spare machine.

All commands run in the repository directory; the working files go in `./restore/`.

**0. Archive the last minutes.** If the live server is still up, force the current WAL segment out
first; otherwise up to 30 minutes (often exactly where the mistake is) are not archived, and
recovery ends with `FATAL: recovery ended before configured recovery target was reached`.

```bash
docker compose exec db psql -U postgres -c "select pg_switch_wal()"
sleep 10
```

**1. Copy out** the newest base backup taken *before* the target time, the WAL archive and the
identity (the local archive is plain; only offsite WAL is encrypted):

```bash
mkdir restore
docker compose cp worker:/backups/base-20261220T030000Z.tar.gz.age restore/
docker compose cp db:/wal-archive restore/wal
docker compose run --rm --no-deps -T worker cat /identity/identity.txt > restore/identity.txt
```

If the server is gone, take them from offsite instead (base backups at the target's top level,
WAL under `wal/`, all encrypted):

```bash
aws s3 cp s3://my-bucket/supermarket/base-20261220T030000Z.tar.gz.age restore/
aws s3 cp --recursive s3://my-bucket/supermarket/wal/ restore/wal-offsite/
mkdir -p restore/wal
for f in restore/wal-offsite/*.age; do
  age -d -i restore/identity.txt -o "restore/wal/$(basename "${f%.age}")" "$f"
done
```

(No `age`? use the container decrypt from §3 on the same files, mounting `./restore`.)

**2. Decrypt and unpack** the base backup into a data directory:

```bash
age -d -i restore/identity.txt -o restore/base.tar.gz restore/base-20261220T030000Z.tar.gz.age
mkdir restore/pgdata
tar -xzf restore/base.tar.gz -C restore/pgdata --no-same-owner
```

**3. Say where the WAL is and when to stop.** The time may carry the store's local offset (here
Asia/Baghdad, +03: a mistake at 17:07 local is 14:07 UTC) or be written in UTC; always include the
offset. Choose a moment just *before* the mistake:

```bash
cat >> restore/pgdata/postgresql.auto.conf <<'CONF'
restore_command = 'cp /restore/wal/%f "%p"'
recovery_target_time = '2026-12-22 17:05:00+03'
recovery_target_action = 'promote'
CONF
touch restore/pgdata/recovery.signal
chmod 700 restore/pgdata
sudo chown -R 999:999 restore/pgdata restore/wal
```

The `chown` matters: the postgres user in the image is uid 999, WAL copied out of a volume is
root-owned mode 600 (recovery fails with `cp: cannot open ... Permission denied`, then `FATAL: could
not locate required checkpoint record`), and `tar` run as root otherwise maps owners by *name*, which
is wrong on a host that has its own `postgres` user. For a rehearsal that must not stop at the target,
use `recovery_target_action = 'pause'` to inspect first.

**4. Start PostgreSQL 18** on the recovered data. The image's data directory is
`/var/lib/postgresql/18/docker`; mount there and let the entrypoint start it (no `postgres -D`, no
`POSTGRES_PASSWORD`: it sees `PG_VERSION` and skips initialisation):

```bash
docker network create recovery
docker run -d --name recovered --network recovery \
  -v "$PWD/restore/pgdata:/var/lib/postgresql/18/docker" -v "$PWD/restore/wal:/restore/wal:ro" postgres:18
docker logs -f recovered     # wait for: "recovery stopping before commit ..." and "ready to accept connections"
```

Harmless noise: `cp: cannot stat ... 00000002.history` and `...000000010000000000000004` (recovery
asks for files that do not exist: the next segment, the new timeline's history).

**5. Check the data**, including the stock ledger against the recovered cluster:

```bash
docker exec recovered psql -U postgres -d supermarket -c "select count(*) from products"
set -a; . ./.env; set +a
export SUPERMARKET_DATABASE_URL="postgresql+psycopg://sm_app:$SM_APP_PASSWORD@recovered:5432/supermarket"
export SUPERMARKET_OWNER_DATABASE_URL="postgresql+psycopg://sm_owner:$SM_OWNER_PASSWORD@recovered:5432/supermarket"
docker run --rm --network recovery -e SUPERMARKET_DATABASE_URL -e SUPERMARKET_OWNER_DATABASE_URL \
  supermarket-api:local supermarket verify-ledger     # passwords passed by name, not on the command line
unset SUPERMARKET_DATABASE_URL SUPERMARKET_OWNER_DATABASE_URL
```

Confirm that the mistake is gone and the last good transactions are present.

**6. Put the recovered data into service.** The simplest verified path: dump it, then restore the
dump into a fresh stack exactly as in §3.

```bash
docker exec recovered pg_dump -U postgres -Fc supermarket > supermarket.dump
docker rm -f recovered; docker network rm recovery
```

Then bring up a fresh stack and follow §3 in its order: identity, then the new offsite prefix in
`.env` (a fresh cluster restarts WAL numbering), and only then `docker compose up -d db`, the
restore and `docker compose up -d`. To reuse this machine, remove *only* the database volume (do
that before §3's `docker compose up -d db`):

```bash
docker compose down                        # NOT "down -v"
docker volume ls | grep pgdata             # e.g. supermarket_pgdata (<project>_pgdata)
docker volume rm supermarket_pgdata        # use the exact name listed
```

**7. Clean up.** Once the recovered data is in service and checked, delete the working directory:
`sudo rm -rf restore` (and `supermarket.dump`). **`./restore` holds the plaintext identity**
(`restore/identity.txt`, which decrypts every backup) and an unencrypted copy of the database;
never leave it on the machine.

> **Never run `docker compose down -v` on a live install.** It deletes *every* volume of the
> project: `backup-identity` (the private key: no backup could be decrypted again), `backups` and
> `wal-archive` (all local dumps, base backups and WAL), and `caddy-data` (the local certificate
> authority: every till and PC would need a new root certificate). Remove `pgdata` alone, and only
> after you hold the dump and an offsite copy of it.

**If recovery fails** with `could not open file "pg_wal/..."`, `cp: cannot stat '/restore/wal/<segment>'`
for a segment *before* the target, or `FATAL: recovery ended before configured recovery target was
reached`, the WAL needed is missing: the segments between the base backup's `start_wal_file` and the
target are not all in `restore/wal` (step 0 skipped, a gap in the archive, or the base backup is newer
than the target). Compare the segment names with the manifest's `start_wal_file`, try an older base
backup, or fall back to the last dump (§3).

## 5. What the weekly restore check proves, and what it does not

It proves the *latest nightly dump*: that the file exists and decrypts with the identity on the
server, that `pg_restore` loads it into a scratch database (created and dropped for the check),
that every table's row count and the migration revision equal the manifest taken in the same
snapshot, and that the stock ledger still reconciles. The result and time show on the
operations status page.

It does **not** prove: that you hold a usable *offsite* copy (it checks the local file; do an
occasional restore from the bucket), that the *printed identity* is correct (the server's copy
is used; test the paper copy at the drill), that the base backups and WAL archive replay (only
the PITR drill proves that), that the application works against the restored data, or that
anything in the last day exists in the dump: data newer than the dump is only recoverable with
WAL replay.
