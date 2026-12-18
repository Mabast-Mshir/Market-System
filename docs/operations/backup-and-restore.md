# Backups and restore

What runs automatically (the `worker` service, store time zone):

| Job | When | What |
| --- | --- | --- |
| `backup` | daily 02:30 | encrypted `pg_dump` of the database into `/backups` (+ offsite) |
| `base_backup` | Sunday 03:00 | encrypted physical base backup; prunes to the newest 4; cleans the local WAL archive |
| `restore_check` | Sunday 04:30 | restores the latest dump into a scratch database and compares it with its manifest |
| `wal_offsite_sync` | every 5 min | encrypts and uploads new WAL segments to the offsite target |

PostgreSQL archives every WAL segment to the `wal-archive` volume (`archive_mode=on`,
`archive_timeout=300`, so at most about five minutes of changes are not yet archived). The
archive command copies to `<segment>.tmp` and renames, so a half-copied segment never has its
final name. `SUPERMARKET_WAL_SEGMENT_SIZE` (default 16 MiB) must match the cluster's
`--wal-segsize`; do not change either.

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
- Manually: read `start_wal_file` from the oldest kept manifest, then delete each
  `wal/<name>.age` with a name lower than it (same timeline), e.g. with the AWS CLI:
  `aws s3 ls s3://bucket/supermarket/wal/ | awk '{print $4}' | sort | awk -v k=<start>.age -F/ '$0 < k' ...`
  and `aws s3 rm` the result after checking the list by eye. Do not delete `.history` files.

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

Decrypt and restore. The identity is the paper or USB copy. With the `age` tool installed:

```bash
age -d -i identity.txt supermarket-20261218T023000Z.dump.age > supermarket.dump
pg_restore --dbname "postgresql://sm_owner@host/supermarket" --exit-on-error supermarket.dump
```

Without `age`, the worker image can decrypt (in memory, fine for a dump; use `age` for large
base backups). Put `identity.txt` and the `.age` file in the current directory:

```bash
docker compose run --rm --no-deps -v "$PWD:/work:ro" worker python -c "
import sys, pathlib, pyrage
ident = pyrage.x25519.Identity.from_str(
    next(l for l in pathlib.Path('/work/identity.txt').read_text().split() if l.startswith('AGE-SECRET-KEY-')))
sys.stdout.buffer.write(pyrage.decrypt(pathlib.Path(sys.argv[1]).read_bytes(), [ident]))
" /work/supermarket-20261218T023000Z.dump.age > supermarket.dump
```

Then start the whole stack (`docker compose up -d`; `migrate` finds the restored schema up to date)
and run `docker compose exec worker supermarket verify-ledger`.

## 4. Point-in-time recovery drill

Do this on a spare machine (or the same one with a different project name,
`docker compose -p drill ...`) at least once before you need it. Base backup + WAL replay lets
you stop just before a mistake.

1. Get the newest base backup older than the target time, and its manifest, from `/backups` (or
   offsite): `base-<time>.tar.gz.age`. Get all archived WAL from that base backup's
   `start_wal_file` onward: the `wal-archive` volume, or offsite `wal/<name>.age` (decrypt each with
   `age -d -i identity.txt -o <name>`).
2. Unpack into an empty data directory owned by the postgres user:

   ```bash
   mkdir pgdata && age -d -i identity.txt base-20261220T030000Z.tar.gz.age | tar -xz -C pgdata
   chmod 700 pgdata
   ```
3. Put the WAL in a directory, e.g. `/restore/wal`, and tell PostgreSQL where it is and when to
   stop:

   ```bash
   cat >> pgdata/postgresql.auto.conf <<'CONF'
   restore_command = 'cp /restore/wal/%f "%p"'
   recovery_target_time = '2026-12-22 14:05:00+00'
   recovery_target_action = 'promote'
   CONF
   touch pgdata/recovery.signal
   ```
4. Start PostgreSQL 18 on that directory (for example `docker run -v $PWD/pgdata:/var/lib/postgresql/data
   -v /restore/wal:/restore/wal postgres:18 postgres -D /var/lib/postgresql/data`, mount paths
   matching your layout). The log shows `recovery stopping before commit ...` and
   `database system is ready`. Before `promote` you can inspect with `recovery_target_action = 'pause'`.
5. Check the data (`select max(created_at) from stock_movements`, `supermarket verify-ledger` against it) and
   that nothing after the target time is present. Record how long it took.

If recovery stops early with "requested timeline does not contain minimum recovery point" or a
missing-file error, the WAL archive has a gap: compare the segment names, and fall back to the
last dump.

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
