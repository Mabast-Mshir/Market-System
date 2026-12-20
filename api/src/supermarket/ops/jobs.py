"""Scheduled jobs and the run log.

Each `job_*` function does one thing and returns a detail dict, or raises. `run_job`
wraps any of them: it records a row in `ops_job_runs` and never lets an exception escape,
so one failing job cannot stop the worker. The recorded detail is shown to administrators
in `/api/ops/status`, so everything stored is scrubbed of credentials first.
"""

import json
import logging
import re
import shutil
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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
    `stale_after=None`: the job is never stale by age, only a failed last run is a problem
    (for jobs that may legitimately have nothing to do for days).
    `idle`: given a successful run's detail, says whether the run did no work; such a run
    is not recorded (unless the job's last recorded run failed, so the warning clears).
    """

    stale_after: timedelta | None
    cron: dict[str, Any] | None = None
    interval_minutes: int | None = None
    idle: Callable[[dict[str, Any]], bool] | None = None


def _wal_sync_idle(detail: dict[str, Any]) -> bool:
    return not detail.get("uploaded")


JOB_SCHEDULE: dict[str, JobSpec] = {
    "partitions": JobSpec(timedelta(hours=48), cron={"hour": 1, "minute": 0}),
    "backup": JobSpec(timedelta(hours=36), cron={"hour": 2, "minute": 30}),
    "base_backup": JobSpec(timedelta(days=8), cron={"day_of_week": "sun", "hour": 3, "minute": 0}),
    "restore_check": JobSpec(
        timedelta(days=8), cron={"day_of_week": "sun", "hour": 4, "minute": 30}
    ),
    "verify_ledger": JobSpec(timedelta(hours=36), cron={"hour": 5, "minute": 0}),
    # Runs every 5 minutes but records a run only when it uploaded something or failed
    # (R37c): a closed shop produces no WAL, so "no recent success" means nothing.
    "wal_offsite_sync": JobSpec(None, interval_minutes=5, idle=_wal_sync_idle),
    "disk_space": JobSpec(timedelta(hours=3), interval_minutes=60),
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


def _last_recorded_ok(engine: Engine, name: str) -> bool | None:
    with engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT ok FROM ops_job_runs WHERE job = :job "
                "ORDER BY started_at DESC, id DESC LIMIT 1"
            ),
            {"job": name},
        ).scalar_one_or_none()


def run_job_detail(
    engine: Engine,
    clock: Clock,
    name: str,
    fn: Callable[[], dict[str, Any]],
    *,
    secrets: Iterable[str] = (),
    idle: Callable[[dict[str, Any]], bool] | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Run `fn`, record the run, and return (ok, stored detail). Never raises.

    With `idle`, a successful run that did no work is not recorded, unless the job's last
    recorded run failed (the success must be stored so the failure warning clears).
    """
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
        if (
            ok
            and idle is not None
            and idle(detail)
            and _last_recorded_ok(engine, name) is not False
        ):
            return ok, detail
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
    idle: Callable[[dict[str, Any]], bool] | None = None,
) -> bool:
    """Run `fn` and record a row in `ops_job_runs`. Catches every exception, storing
    `{"error": repr(e)}` (scrubbed) as the detail. Returns whether the job succeeded.
    See run_job_detail for `idle`."""
    return run_job_detail(engine, clock, name, fn, secrets=secrets, idle=idle)[0]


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


# A full-named segment this much older than its last write and still short is not being
# copied any more: the archive lost data (e.g. a power cut before the copy reached the disk).
SHORT_SEGMENT_GRACE = timedelta(minutes=10)


def _complete_wal_names(wal_dir: Path) -> list[str]:
    if not wal_dir.is_dir():
        return []
    return sorted(
        p.name
        for p in wal_dir.iterdir()
        if _is_complete_wal_name(p.name) and p.is_file() and not p.is_symlink()
    )


def _check_no_short_segments(settings: Settings, wal_dir: Path, names: list[str], now: datetime):
    """Fail (so the banner warns) when an archived segment stopped short of full size."""
    short = []
    for name in names:
        if not WAL_SEGMENT_RE.fullmatch(name):
            continue
        try:
            st = (wal_dir / name).stat()
        except FileNotFoundError:
            continue
        written = datetime.fromtimestamp(st.st_mtime, UTC)
        if st.st_size != settings.wal_segment_size and now - written > SHORT_SEGMENT_GRACE:
            short.append(f"{name} ({st.st_size} bytes)")
    if short:
        raise RuntimeError(
            "WAL archive has truncated segment(s), point-in-time recovery past them is not "
            f"possible; take a new base backup: {', '.join(short[:5])}"
        )


def job_wal_offsite_sync(settings: Settings, clock: Clock) -> dict[str, Any]:
    """Encrypt and upload every complete WAL file the offsite target does not have yet.

    Only complete archive names are considered (`.partial` files and temporary copies are
    skipped). The archive_command may copy non-atomically, so a segment is uploaded only
    when its size equals `settings.wal_segment_size`; a shorter (in-progress) one is
    skipped this run and picked up by a later run once it is full size. Timeline `.history`
    and `.backup` label files are small by nature and are uploaded whatever their size.
    A file that vanishes between listing and upload is skipped. Files already under `wal/`
    on the target are skipped by name, which makes the job idempotent.

    Whether or not an offsite target is configured, the job FAILS when a segment that has
    not been written for SHORT_SEGMENT_GRACE is still shorter than a full segment: that is
    a hole in the archive, not a copy in progress.
    """
    wal_dir = Path(settings.wal_archive_dir)
    local = _complete_wal_names(wal_dir)
    _check_no_short_segments(settings, wal_dir, local, clock.now())
    if not settings.offsite_target:
        return {"skipped": "offsite_target not configured"}
    if not settings.backup_recipient:
        raise RuntimeError("backup_recipient not configured")
    recipient = pyrage.x25519.Recipient.from_str(settings.backup_recipient)
    target = target_from_url(settings.offsite_target, s3_endpoint_url=settings.s3_endpoint_url)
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


GIB = 1024**3


def job_disk_space(settings: Settings) -> dict[str, Any]:
    """Report free space where backups and archived WAL are kept; fail when either is low
    (below `disk_low_free_gib` GiB or `disk_low_free_percent` % free), so the banner warns
    before a full disk stops archiving (and then the database)."""
    dirs = {"backups": Path(settings.backup_dir), "wal_archive": Path(settings.wal_archive_dir)}
    report: dict[str, Any] = {}
    low = []
    for label, path in dirs.items():
        usage = shutil.disk_usage(path)
        percent = 100 * usage.free / usage.total if usage.total else 0.0
        report[label] = {
            "free_bytes": usage.free,
            "total_bytes": usage.total,
            "free_percent": round(percent, 1),
        }
        if (
            usage.free < settings.disk_low_free_gib * GIB
            or percent < settings.disk_low_free_percent
        ):
            low.append(f"{label} {usage.free / GIB:.1f} GiB free ({percent:.0f}%)")
    if low:
        raise RuntimeError(f"low disk space: {'; '.join(low)}")
    return report
