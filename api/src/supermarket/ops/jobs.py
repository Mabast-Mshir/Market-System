"""Scheduled jobs and the run log.

Each `job_*` function does one thing and returns a detail dict, or raises. `run_job`
wraps any of them: it records a row in `ops_job_runs` and never lets an exception escape,
so one failing job cannot stop the worker. The recorded detail is shown to administrators
in `/api/ops/status`, so everything stored is scrubbed of credentials first.
"""

import json
import logging
import re
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pyrage
from sqlalchemy import Engine, text

from supermarket.core.clock import Clock
from supermarket.core.ids import uuid7
from supermarket.core.partitions import PARTITIONED_TABLES, ensure_monthly_partitions
from supermarket.core.settings import Settings
from supermarket.ops.backup import encrypt_file_atomic, run_backup
from supermarket.ops.base_backup import run_base_backup
from supermarket.ops.restore_check import latest_backup, run_restore_check
from supermarket.ops.retention import WAL_BACKUP_LABEL_RE, WAL_HISTORY_RE, WAL_SEGMENT_RE
from supermarket.ops.targets import WAL_PREFIX, target_from_url
from supermarket.stock.ledger_check import verify_ledger

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class JobSpec:
    """When a job runs (store-local time) and how long without a success makes it stale.

    `cron` holds CronTrigger fields; `interval_minutes` is used instead when set.
    """

    stale_after: timedelta
    cron: dict[str, Any] | None = None
    interval_minutes: int | None = None


JOB_SCHEDULE: dict[str, JobSpec] = {
    "partitions": JobSpec(timedelta(hours=48), cron={"hour": 1, "minute": 0}),
    "backup": JobSpec(timedelta(hours=36), cron={"hour": 2, "minute": 30}),
    "base_backup": JobSpec(timedelta(days=8), cron={"day_of_week": "sun", "hour": 3, "minute": 0}),
    "restore_check": JobSpec(
        timedelta(days=8), cron={"day_of_week": "sun", "hour": 4, "minute": 30}
    ),
    "verify_ledger": JobSpec(timedelta(hours=36), cron={"hour": 5, "minute": 0}),
    "wal_offsite_sync": JobSpec(timedelta(minutes=30), interval_minutes=5),
}

# ---- secret scrubbing -------------------------------------------------------------------

_URL_CREDENTIALS = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]*://[^\s:/@]+):[^\s@]*@")
_PASSWORD_PARAM = re.compile(r"(?i)\b(password|passwd|pwd)(\s*=\s*)('[^']*'|\"[^\"]*\"|\S+)")


def _secret_forms(secrets: Iterable[str]) -> list[str]:
    """Each secret as it may appear in text: raw, repr()-escaped, JSON-escaped."""
    forms: set[str] = set()
    for secret in secrets:
        if secret:
            forms |= {secret, repr(secret)[1:-1], json.dumps(secret)[1:-1]}
    return sorted((f for f in forms if f), key=len, reverse=True)


def scrub(value: str, secrets: Iterable[str] = ()) -> str:
    """Hide credentials in text that will be stored or shown: `scheme://user:pass@` becomes
    `scheme://user:***@`, `password=...` becomes `password=***`, and every string in
    `secrets` (e.g. the configured database passwords) is replaced wherever it occurs."""
    for form in _secret_forms(secrets):
        value = value.replace(form, "***")
    value = _URL_CREDENTIALS.sub(r"\1:***@", value)
    return _PASSWORD_PARAM.sub(r"\1\2***", value)


def scrub_value(value: Any, secrets: Iterable[str] = ()) -> Any:
    """Scrub every string in a detail structure (dict keys and values, lists) in place of
    serialising it: scrubbing never goes through JSON text, so it cannot corrupt it."""
    secrets = tuple(secrets)
    if isinstance(value, str):
        return scrub(value, secrets)
    if isinstance(value, dict):
        return {scrub_value(str(k), secrets): scrub_value(v, secrets) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [scrub_value(v, secrets) for v in value]
    if value is None or isinstance(value, bool | int | float):
        return value
    return scrub(str(value), secrets)


def run_job_detail(
    engine: Engine,
    clock: Clock,
    name: str,
    fn: Callable[[], dict[str, Any]],
    *,
    secrets: Iterable[str] = (),
) -> tuple[bool, dict[str, Any]]:
    """Run `fn`, record the run, and return (ok, stored detail). Never raises."""
    secrets = tuple(secrets)
    started = clock.now()
    ok = True
    origin: BaseException | None = None
    try:
        raw: Any = fn()
    except Exception as exc:
        ok, origin, raw = False, exc, {"error": repr(exc)}
    try:
        detail = scrub_value(raw, secrets)
        if not isinstance(detail, dict):
            raise TypeError("job detail is not a dict")
    except Exception as exc:
        # Unscrubbable detail is never stored: keep only the type name of the exception.
        ok = False
        detail = {"error": type(origin or exc).__name__}
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO ops_job_runs (id, job, started_at, finished_at, ok, detail) "
                    "VALUES (:id, :job, :started, :finished, :ok, CAST(:detail AS jsonb))"
                ),
                {
                    "id": uuid7(),
                    "job": name,
                    "started": started,
                    "finished": clock.now(),
                    "ok": ok,
                    "detail": json.dumps(detail),
                },
            )
    except Exception as exc:
        # The run could not be recorded: say so (scrubbed) and report it as failed.
        try:
            log.error("could not record run of job %s: %s", name, scrub(repr(exc), secrets))
        except Exception:
            log.error("could not record run of job %s: %s", name, type(exc).__name__)
        return False, detail
    return ok, detail


def run_job(
    engine: Engine,
    clock: Clock,
    name: str,
    fn: Callable[[], dict[str, Any]],
    *,
    secrets: Iterable[str] = (),
) -> bool:
    """Run `fn` and record a row in `ops_job_runs`. Catches every exception, storing
    `{"error": repr(e)}` (scrubbed) as the detail. Returns whether the job succeeded."""
    return run_job_detail(engine, clock, name, fn, secrets=secrets)[0]


# ---- the jobs ---------------------------------------------------------------------------


def job_backup(settings: Settings, clock: Clock) -> dict[str, Any]:
    result = run_backup(settings, now=clock.now())
    return {
        "file": result.path.name,
        "bytes": result.path.stat().st_size,
        "ledger_mismatches": result.manifest["ledger_mismatches"],
    }


def job_restore_check(settings: Settings) -> dict[str, Any]:
    path, manifest = latest_backup(settings)
    result = run_restore_check(settings, path, manifest)
    if not result.ok:
        raise RuntimeError(f"restore check of {result.backup} failed: {'; '.join(result.problems)}")
    return {"backup": result.backup}


def _months_ahead(year: int, month: int, n: int) -> tuple[int, int]:
    index = year * 12 + month - 1 + n
    return index // 12, index % 12 + 1


def job_partitions(owner_engine: Engine, clock: Clock) -> dict[str, Any]:
    """Make sure every partitioned table has partitions from this month through 3 ahead.

    Months are UTC, like the partition bounds.
    """
    today = clock.now().date()
    through = today.replace(*(_months_ahead(today.year, today.month, 3)), 1)
    created: dict[str, list[str]] = {}
    with owner_engine.begin() as conn:
        for table in PARTITIONED_TABLES:
            created[table] = ensure_monthly_partitions(conn, table, start=today, through=through)
    return {"created": created}


def job_verify_ledger(engine: Engine) -> dict[str, Any]:
    with engine.connect() as conn:
        mismatches = verify_ledger(conn)
    if mismatches:
        raise RuntimeError(f"{len(mismatches)} stock balance(s) differ from the movement ledger")
    return {"mismatches": 0}


def job_base_backup(settings: Settings, clock: Clock) -> dict[str, Any]:
    return run_base_backup(settings, now=clock.now())


def _is_complete_wal_name(name: str) -> bool:
    return bool(
        WAL_SEGMENT_RE.fullmatch(name)
        or WAL_BACKUP_LABEL_RE.fullmatch(name)
        or WAL_HISTORY_RE.fullmatch(name)
    )


def job_wal_offsite_sync(settings: Settings) -> dict[str, Any]:
    """Encrypt and upload every complete WAL file the offsite target does not have yet.

    Only complete archive names are considered (`.partial` files and temporary copies are
    skipped). The archive_command may copy non-atomically, so a segment is uploaded only
    when its size equals `settings.wal_segment_size`; a shorter (in-progress) one is
    skipped this run and picked up by a later run once it is full size. Timeline `.history`
    and `.backup` label files are small by nature and are uploaded whatever their size.
    A file that vanishes between listing and upload is skipped. Files already under `wal/`
    on the target are skipped by name, which makes the job idempotent.
    """
    if not settings.offsite_target:
        return {"skipped": "offsite_target not configured"}
    if not settings.backup_recipient:
        raise RuntimeError("backup_recipient not configured")
    recipient = pyrage.x25519.Recipient.from_str(settings.backup_recipient)
    target = target_from_url(settings.offsite_target, s3_endpoint_url=settings.s3_endpoint_url)
    wal_dir = Path(settings.wal_archive_dir)
    local = (
        sorted(
            p.name
            for p in wal_dir.iterdir()
            if _is_complete_wal_name(p.name) and p.is_file() and not p.is_symlink()
        )
        if wal_dir.is_dir()
        else []
    )
    present = set(target.list(WAL_PREFIX))
    uploaded = already = skipped = 0
    with tempfile.TemporaryDirectory(prefix="wal-sync-") as tmp:  # mode 0700
        for name in local:
            remote = f"{WAL_PREFIX}{name}.age"
            if remote in present:
                already += 1
                continue
            source = wal_dir / name
            try:
                if (
                    WAL_SEGMENT_RE.fullmatch(name)
                    and source.stat().st_size != settings.wal_segment_size
                ):
                    skipped += 1  # still being copied: a later run uploads it
                    continue
                encrypted = Path(tmp) / f"{name}.age"
                encrypt_file_atomic(source, encrypted, recipient)
            except FileNotFoundError:
                skipped += 1  # removed (e.g. by cleanup) after it was listed
                continue
            target.put(encrypted, remote)
            encrypted.unlink()
            uploaded += 1
    return {"uploaded": uploaded, "already_offsite": already, "skipped": skipped}
