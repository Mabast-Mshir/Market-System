"""Encrypted database backups.

The backup is `pg_dump` (custom format) streamed straight through age encryption into a
`.partial` file that is fsynced and renamed, so a reader never sees a half-written backup
and plaintext never touches the disk. The manifest is built inside the same
REPEATABLE READ snapshot that `pg_dump --snapshot` uses, so its counts describe exactly
what the dump holds.
"""

import hashlib
import json
import os
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

import pyrage
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import make_url

from supermarket.core.db import libpq_url
from supermarket.core.settings import Settings
from supermarket.ops.retention import MANIFEST_SUFFIX, select_for_deletion
from supermarket.ops.targets import LocalDirectoryTarget, target_from_url
from supermarket.stock.ledger_check import verify_ledger


@dataclass(frozen=True)
class BackupResult:
    path: Path
    manifest_path: Path
    manifest: dict[str, Any]


def pg_tool(settings: Settings, tool: str) -> str:
    """`settings.pg_bin_dir/<tool>` when set, otherwise the tool from PATH."""
    return str(settings.pg_bin_dir / tool) if settings.pg_bin_dir else tool


def libpq_args(sqlalchemy_url: str, *, database: str | None = None) -> tuple[str, dict[str, str]]:
    """A libpq URL without the password, plus the environment that carries it.

    Passwords never go on a command line (they show in `ps` and `docker inspect`); the
    docker wrappers forward `PGPASSWORD` by name only.
    """
    url = make_url(libpq_url(sqlalchemy_url))
    if database is not None:
        url = url.set(database=database)
    env = dict(os.environ)
    if url.password:
        env["PGPASSWORD"] = url.password
    # URL.set() ignores None, so the password must be dropped with _replace().
    return url._replace(password=None).render_as_string(hide_password=False), env


def backup_name(now: datetime) -> str:
    return f"supermarket-{now.astimezone(UTC):%Y%m%dT%H%M%SZ}.dump.age"


def table_row_counts(conn: Connection) -> dict[str, int]:
    """Row count of every `public` table. A partitioned table counts through its parent;
    partition children are skipped. `alembic_version` is included."""
    names = conn.execute(
        text(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT c.relispartition "
            "ORDER BY c.relname"
        )
    ).scalars()
    quote = conn.dialect.identifier_preparer.quote
    return {
        name: conn.execute(text(f"SELECT count(*) FROM public.{quote(name)}")).scalar_one()
        for name in list(names)
    }


def alembic_revision(conn: Connection) -> str | None:
    return conn.execute(text("SELECT max(version_num) FROM alembic_version")).scalar_one()


def _spawn_pg_dump(settings: Settings, snapshot: str, stderr: IO[bytes]) -> subprocess.Popen:
    url, env = libpq_args(settings.owner_database_url)
    return subprocess.Popen(
        [
            pg_tool(settings, "pg_dump"),
            "--format=custom",
            f"--snapshot={snapshot}",
            f"--dbname={url}",
        ],
        stdout=subprocess.PIPE,
        stderr=stderr,
        env=env,
    )


def _stderr_tail(stderr: IO[bytes]) -> str:
    stderr.seek(0)
    return stderr.read()[-500:].decode("utf-8", "replace").strip()


def _write_private(path: Path, data: bytes) -> None:
    """Write `path` atomically (partial + fsync + rename) with mode 0600."""
    partial = path.with_name(path.name + ".partial")
    try:
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        partial.replace(path)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def encrypt_process_output(
    proc: subprocess.Popen,
    path: Path,
    recipient: pyrage.x25519.Recipient,
    stderr: IO[bytes],
    *,
    what: str,
    reader: Callable[[IO[bytes]], IO[bytes]] | None = None,
) -> None:
    """Encrypt `proc.stdout` into `path`, atomically, and only if the process succeeded.

    The ciphertext goes to `path.partial` (mode 0600, fsynced) and is renamed into place
    after the process exits 0; on any failure the partial is removed and the process
    killed. Plaintext never touches the disk. `reader` may wrap stdout (e.g. to inspect
    the stream on its way through).
    """
    backup_dir = path.parent
    partial = path.with_name(path.name + ".partial")
    try:
        try:
            assert proc.stdout is not None
            source = reader(proc.stdout) if reader else proc.stdout
            fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as out:
                pyrage.encrypt_io(source, out, [recipient])
                out.flush()
                os.fsync(out.fileno())
        except BaseException:
            proc.kill()
            raise
        finally:
            if proc.stdout:
                proc.stdout.close()
            returncode = proc.wait()
        if returncode != 0:
            raise RuntimeError(f"{what} failed (exit {returncode}): {_stderr_tail(stderr)}")
        partial.replace(path)
        _fsync_dir(backup_dir)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def encrypt_file_atomic(src: Path, path: Path, recipient: pyrage.x25519.Recipient) -> None:
    """Encrypt the file `src` to `path` (partial + fsync + rename, mode 0600)."""
    partial = path.with_name(path.name + ".partial")
    try:
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as out, src.open("rb") as f:
            pyrage.encrypt_io(f, out, [recipient])
            out.flush()
            os.fsync(out.fileno())
        partial.replace(path)
        _fsync_dir(path.parent)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def create_backup(settings: Settings, *, now: datetime) -> BackupResult:
    if not settings.backup_recipient:
        raise RuntimeError("backup_recipient not configured")
    recipient = pyrage.x25519.Recipient.from_str(settings.backup_recipient)
    name = backup_name(now)
    backup_dir = settings.backup_dir
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = backup_dir / name

    engine = create_engine(settings.owner_database_url, hide_parameters=True)
    try:
        # The exporting transaction stays open until pg_dump has exited: the snapshot is
        # only importable while it is.
        with engine.connect().execution_options(
            isolation_level="REPEATABLE READ", postgresql_readonly=True
        ) as conn:
            snapshot = conn.execute(text("SELECT pg_export_snapshot()")).scalar_one()
            manifest: dict[str, Any] = {
                "created_at": now.astimezone(UTC).isoformat(),
                "alembic_revision": alembic_revision(conn),
                "row_counts": table_row_counts(conn),
                "ledger_mismatches": len(verify_ledger(conn)),
            }
            with tempfile.TemporaryFile() as stderr:
                proc = _spawn_pg_dump(settings, snapshot, stderr)
                encrypt_process_output(proc, path, recipient, stderr, what="pg_dump")
    finally:
        engine.dispose()

    manifest["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest_path = path.with_name(name + MANIFEST_SUFFIX)
    _write_private(manifest_path, json.dumps(manifest, indent=2, sort_keys=True).encode())
    _fsync_dir(backup_dir)
    return BackupResult(path=path, manifest_path=manifest_path, manifest=manifest)


def _apply_retention(target, settings: Settings, protect: str) -> None:
    # `protect` is the backup just written: never pruned, whatever the clock says.
    for name in select_for_deletion(
        target.list(),
        keep_daily=settings.backup_keep_daily,
        keep_weekly=settings.backup_keep_weekly,
    ):
        if name == protect:
            continue
        target.delete(name)
        target.delete(name + MANIFEST_SUFFIX)  # manifests follow their dump


def run_backup(settings: Settings, *, now: datetime) -> BackupResult:
    """Back up, copy offsite if configured, then prune old backups locally and offsite.

    Pruning happens only after everything else succeeded, so a failed run never costs
    an older backup.
    """
    result = create_backup(settings, now=now)
    offsite = (
        target_from_url(settings.offsite_target, s3_endpoint_url=settings.s3_endpoint_url)
        if settings.offsite_target
        else None
    )
    if offsite is not None:
        offsite.put(result.path, result.path.name)
        offsite.put(result.manifest_path, result.manifest_path.name)
    _apply_retention(LocalDirectoryTarget(settings.backup_dir), settings, result.path.name)
    if offsite is not None:
        _apply_retention(offsite, settings, result.path.name)
    return result
