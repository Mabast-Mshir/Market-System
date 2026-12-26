"""Prove a backup restores: decrypt it into a scratch database and compare to its manifest."""

import hashlib
import json
import re
import secrets
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyrage
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import make_url

from supermarket.core.settings import Settings
from supermarket.ops.backup import (
    alembic_revision,
    libpq_args,
    pg_tool,
    table_row_counts,
)
from supermarket.ops.retention import BACKUP_NAME_RE, MANIFEST_SUFFIX, backup_timestamp
from supermarket.ops.targets import LocalDirectoryTarget
from supermarket.stock.ledger_check import verify_ledger


@dataclass(frozen=True)
class RestoreCheckResult:
    ok: bool
    backup: str
    problems: list[str]


def load_identity(path: Path) -> pyrage.x25519.Identity:
    """Read an age identity file (`age-keygen` format: comment lines, then the key)."""
    for line in path.read_text().splitlines():
        if line.strip().startswith("AGE-SECRET-KEY-"):
            return pyrage.x25519.Identity.from_str(line.strip())
    raise ValueError("no age identity found in the identity file")


def _scratch_name(manifest: dict[str, Any], dump_path: Path) -> str:
    stamp = str(manifest.get("created_at") or "")
    if not stamp:
        ts = backup_timestamp(dump_path.name)
        stamp = ts.isoformat() if ts else "unknown"
    stamp = (re.sub(r"[^a-z0-9]+", "_", stamp.lower()).strip("_") or "x")[:20]
    # A random suffix: a scratch DB left by a killed check can never block a later one.
    return f"sm_restore_check_{stamp}_{secrets.token_hex(4)}"


def _restore_into(settings: Settings, scratch: str, dump_path: Path, identity) -> None:
    """Decrypt `dump_path` straight into pg_restore's stdin: plaintext never touches disk."""
    url, env = libpq_args(settings.owner_url, database=scratch)
    with tempfile.TemporaryFile() as stderr:
        proc = subprocess.Popen(
            [
                pg_tool(settings, "pg_restore"),
                "--no-owner",
                "--role=sm_owner",
                f"--dbname={url}",
            ],
            stdin=subprocess.PIPE,
            stderr=stderr,
            env=env,
        )
        decrypt_error: BaseException | None = None
        try:
            assert proc.stdin is not None
            with dump_path.open("rb") as src:
                pyrage.decrypt_io(src, proc.stdin, [identity])
        except BaseException as exc:  # incl. BrokenPipeError if pg_restore died early
            decrypt_error = exc
            proc.kill()
        finally:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except OSError:
                pass
            returncode = proc.wait()
        if decrypt_error is not None and not isinstance(decrypt_error, BrokenPipeError):
            raise decrypt_error
        if returncode != 0:
            stderr.seek(0)
            tail = stderr.read()[-500:].decode("utf-8", "replace").strip()
            raise RuntimeError(f"pg_restore failed (exit {returncode}): {tail}")


def _compare(settings: Settings, scratch: str, manifest: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    url = make_url(settings.owner_url).set(database=scratch)
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.connect() as conn:
            revision = alembic_revision(conn)
            counts = table_row_counts(conn)
            mismatches = len(verify_ledger(conn))
    finally:
        engine.dispose()
    if revision != manifest.get("alembic_revision"):
        problems.append(
            f"alembic revision: manifest {manifest.get('alembic_revision')!r}, "
            f"restored {revision!r}"
        )
    expected = manifest.get("row_counts", {})
    for table in sorted(set(expected) | set(counts)):
        if expected.get(table) != counts.get(table):
            problems.append(
                f"row count for {table}: manifest {expected.get(table)}, "
                f"restored {counts.get(table)}"
            )
    if mismatches != manifest.get("ledger_mismatches"):
        problems.append(
            f"ledger mismatches: manifest {manifest.get('ledger_mismatches')}, "
            f"restored {mismatches}"
        )
    return problems


def _drop_scratch(conn: Connection, scratch: str) -> None:
    """End our own sessions, then drop. Not WITH (FORCE): that would also have to end an
    autovacuum worker, which sm_owner may not. A plain drop stops autovacuum by itself, and
    waits a few seconds for sessions that are ending."""
    conn.execute(
        text(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = :name AND usename = current_user AND pid <> pg_backend_pid()"
        ),
        {"name": scratch},
    )
    conn.execute(text(f'DROP DATABASE IF EXISTS "{scratch}"'))


def run_restore_check(
    settings: Settings, dump_path: Path, manifest: dict[str, Any]
) -> RestoreCheckResult:
    """Restore `dump_path` into a throwaway database and compare it with `manifest`.

    Never raises: every failure becomes an entry in `problems`. The scratch database is
    always dropped.
    """
    problems: list[str] = []
    scratch = ""
    created = False
    admin = None
    try:
        if not isinstance(manifest, dict):
            raise ValueError("manifest is not a JSON object")
        scratch = _scratch_name(manifest, dump_path)
        digest = hashlib.sha256(dump_path.read_bytes()).hexdigest()
        if digest != manifest.get("sha256"):
            problems.append(
                f"sha256 mismatch: manifest {manifest.get('sha256')}, file {digest} "
                "(the backup file is corrupt or was altered)"
            )
        else:
            if settings.backup_identity_file is None:
                raise ValueError("backup_identity_file not configured")
            identity = load_identity(settings.backup_identity_file)
            admin = create_engine(
                settings.owner_url, isolation_level="AUTOCOMMIT", hide_parameters=True
            )
            with admin.connect() as conn:
                conn.execute(text(f'CREATE DATABASE "{scratch}" OWNER sm_owner'))
            created = True
            _restore_into(settings, scratch, dump_path, identity)
            problems.extend(_compare(settings, scratch, manifest))
    except Exception as exc:
        problems.append(f"{type(exc).__name__}: {exc}")
    finally:
        if created and admin is not None:
            try:
                with admin.connect() as conn:
                    _drop_scratch(conn, scratch)
            except Exception as exc:
                problems.append(f"could not drop scratch database {scratch}: {exc}")
        if admin is not None:
            admin.dispose()
    return RestoreCheckResult(ok=not problems, backup=Path(dump_path).name, problems=problems)


def latest_backup(settings: Settings) -> tuple[Path, dict[str, Any]]:
    """The newest local backup and its manifest."""
    names = [
        n for n in LocalDirectoryTarget(settings.backup_dir).list() if BACKUP_NAME_RE.fullmatch(n)
    ]
    if not names:
        raise FileNotFoundError(f"no backups in {settings.backup_dir}")
    newest = max(names)  # names embed a fixed-width UTC timestamp
    path = settings.backup_dir / newest
    manifest_path = path.with_name(newest + MANIFEST_SUFFIX)
    return path, json.loads(manifest_path.read_text())
