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
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pyrage
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from supermarket.core.clock import Clock
from supermarket.core.ids import uuid7
from supermarket.core.partitions import PARTITIONED_TABLES, ensure_monthly_partitions
from supermarket.core.settings import Settings
from supermarket.customers.loyalty import expire_inactive, verify_points_ledger
from supermarket.mail import outbox, sender
from supermarket.ops.backup import encrypt_file_atomic, run_backup
from supermarket.ops.base_backup import newest_base_start_file, run_base_backup
from supermarket.ops.restore_check import latest_backup, run_restore_check
from supermarket.ops.retention import (
    WAL_BACKUP_LABEL_RE,
    WAL_HISTORY_RE,
    WAL_SEGMENT_RE,
    wal_segment_precedes,
)
from supermarket.ops.targets import WAL_PREFIX, target_from_url
from supermarket.purchasing import suggestions
from supermarket.stock import counts, daily_sales
from supermarket.stock.ledger_check import verify_ledger
from supermarket.stored_value.service import expire_due, verify_stored_value_ledger

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class JobSpec:
    """When a job runs (store-local time) and how long without a success makes it stale.

    `cron` holds CronTrigger fields; `interval_minutes` is used instead when set.
    `stale_after=None`: the job is never stale by age, only a failed last run is a problem
    (for jobs that may legitimately have nothing to do for days).
    `idle`: given a successful run's detail, says whether the run did no work; such a run
    is not recorded (unless the job's last recorded run failed, so the warning clears).
    An idle run whose detail has `retry_waiting` proves nothing (the work that failed has not
    been tried again), so it does not clear that warning either.
    `heartbeat`: with `idle`, an idle run is still recorded once the job's last recorded run
    is this old, so the run log stays current on a quiet day.
    `offsite_stale_after`: used instead of `stale_after` when the job's latest recorded run
    says an offsite target is configured (`"target_configured": true` in its detail). The
    worker, not the api, has the target setting, so the run log carries it (R40).
    """

    stale_after: timedelta | None
    cron: dict[str, Any] | None = None
    interval_minutes: int | None = None
    idle: Callable[[dict[str, Any]], bool] | None = None
    heartbeat: timedelta | None = None
    offsite_stale_after: timedelta | None = None

    def stale_after_given(self, target_configured: bool) -> timedelta | None:
        if target_configured and self.offsite_stale_after is not None:
            return self.offsite_stale_after
        return self.stale_after


def _wal_sync_idle(detail: dict[str, Any]) -> bool:
    return not detail.get("uploaded")


def _mail_idle(detail: dict[str, Any]) -> bool:
    return not detail.get("attempted")


def _counts_idle(detail: dict[str, Any]) -> bool:
    return not detail.get("counts")


JOB_SCHEDULE: dict[str, JobSpec] = {
    "partitions": JobSpec(timedelta(hours=48), cron={"hour": 1, "minute": 0}),
    "backup": JobSpec(timedelta(hours=36), cron={"hour": 2, "minute": 30}),
    "base_backup": JobSpec(timedelta(days=8), cron={"day_of_week": "sun", "hour": 3, "minute": 0}),
    "restore_check": JobSpec(
        timedelta(days=8), cron={"day_of_week": "sun", "hour": 4, "minute": 30}
    ),
    "verify_ledger": JobSpec(timedelta(hours=36), cron={"hour": 5, "minute": 0}),
    "loyalty_expiry": JobSpec(timedelta(hours=36), cron={"hour": 1, "minute": 30}),
    "stored_value_expiry": JobSpec(timedelta(hours=36), cron={"hour": 1, "minute": 45}),
    "daily_sales": JobSpec(timedelta(hours=36), cron={"hour": 4, "minute": 30}),
    "suggestions": JobSpec(timedelta(hours=36), cron={"hour": 5, "minute": 0}),
    "mail_retention": JobSpec(timedelta(hours=36), cron={"hour": 1, "minute": 15}),
    # Every minute; a run that had nothing to send is recorded only every 12 h.
    "send_receipt_emails": JobSpec(
        timedelta(hours=24),
        interval_minutes=1,
        idle=_mail_idle,
        heartbeat=timedelta(hours=12),
    ),
    # Every minute; recorded every 12 h while no large stock count is being posted.
    "post_counts": JobSpec(
        timedelta(hours=24),
        interval_minutes=1,
        idle=_counts_idle,
        heartbeat=timedelta(hours=12),
    ),
    # Runs every 5 minutes but records a run only when it uploaded something or failed
    # (R37c): a closed shop produces no WAL. An idle run is still recorded every 12 h, so
    # the latest run says whether a target is configured. Without one it is never stale by
    # age; with one, 24 h without a success means the sync is hung or stopped (R39, R40).
    "wal_offsite_sync": JobSpec(
        None,
        interval_minutes=5,
        idle=_wal_sync_idle,
        heartbeat=timedelta(hours=12),
        offsite_stale_after=timedelta(hours=24),
    ),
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


class JobFailed(RuntimeError):
    """A job failure that also carries a detail dict: `run_job` records it (scrubbed)
    together with the error, e.g. what a run did manage before it failed."""

    def __init__(self, message: str, detail: dict[str, Any]) -> None:
        super().__init__(message)
        self.detail = detail


def _last_recorded(engine: Engine, name: str) -> tuple[bool, datetime] | None:
    """(ok, started_at) of the job's last recorded run, or None if it has none."""
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT ok, started_at FROM ops_job_runs WHERE job = :job "
                "ORDER BY started_at DESC, id DESC LIMIT 1"
            ),
            {"job": name},
        ).first()
    return (row.ok, row.started_at) if row else None


def _skip_idle_run(
    engine: Engine, name: str, now: datetime, heartbeat: timedelta | None, retry_waiting: bool
) -> bool:
    """An idle success is not recorded, unless the last recorded run failed (the warning
    must clear, but not while what failed waits for its retry) or, with `heartbeat`, the last
    recorded run is that old or there is none."""
    last = _last_recorded(engine, name)
    if last is not None and not last[0] and retry_waiting:
        return True
    if heartbeat is None:
        return last is None or last[0]
    return last is not None and last[0] and now - last[1] < heartbeat


def run_job_detail(
    engine: Engine,
    clock: Clock,
    name: str,
    fn: Callable[[], dict[str, Any]],
    *,
    secrets: Iterable[str] = (),
    idle: Callable[[dict[str, Any]], bool] | None = None,
    heartbeat: timedelta | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Run `fn`, record the run, and return (ok, stored detail). Never raises.

    With `idle`, a successful run that did no work is not recorded, unless the job's last
    recorded run failed (the success must be stored so the failure warning clears), or,
    with `heartbeat`, the last recorded run is at least that old (or there is none).
    A `JobFailed` is recorded with its detail plus the error.
    """
    secrets = tuple(secrets)
    started = clock.now()
    ok = True
    origin: BaseException | None = None
    try:
        raw: Any = fn()
    except Exception as exc:
        ok, origin, raw = False, exc, {"error": repr(exc)}
        if isinstance(exc, JobFailed) and isinstance(exc.detail, dict):
            raw = {**exc.detail, "error": repr(exc)}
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
            and _skip_idle_run(
                engine, name, clock.now(), heartbeat, bool(detail.get("retry_waiting"))
            )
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
    heartbeat: timedelta | None = None,
) -> bool:
    """Run `fn` and record a row in `ops_job_runs`. Catches every exception, storing
    `{"error": repr(e)}` (scrubbed) as the detail. Returns whether the job succeeded.
    See run_job_detail for `idle` and `heartbeat`."""
    return run_job_detail(engine, clock, name, fn, secrets=secrets, idle=idle, heartbeat=heartbeat)[
        0
    ]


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
    """Stock balances against their movements, batches against their entries and the stock,
    points balances against their entries, and card balances against the stored-value ledger."""
    with engine.connect() as conn:
        found = Counter(m.kind for m in verify_ledger(conn))
        points = verify_points_ledger(conn)
        cards = verify_stored_value_ledger(conn)
    problems = []
    if found["balance"]:
        problems.append(f"{found['balance']} stock balance(s) differ from the movement ledger")
    if found["batch"]:
        problems.append(f"{found['batch']} batch(es) differ from their entries")
    if found["batches_over_stock"]:
        problems.append(
            f"{found['batches_over_stock']} product(s) have more in batches than in stock"
        )
    if points:
        problems.append(f"{len(points)} points balance(s) differ from the points ledger")
    if cards:
        problems.append(f"{len(cards)} card balance(s) differ from the stored-value ledger")
    if problems:
        raise RuntimeError("; ".join(problems))
    return {
        "mismatches": 0,
        "batch_mismatches": 0,
        "points_mismatches": 0,
        "stored_value_mismatches": 0,
    }


def job_loyalty_expiry(engine: Engine, clock: Clock) -> dict[str, Any]:
    """Expire the points of members inactive for longer than their store's
    `points_expiry_months`. One transaction; idempotent (see `expire_inactive`)."""
    with engine.connect() as conn, Session(bind=conn) as session:
        detail = expire_inactive(session, clock.now())
        session.commit()
    return detail


def job_stored_value_expiry(engine: Engine, clock: Clock) -> dict[str, Any]:
    """Write off the balance of gift cards past their expiry date. One transaction;
    idempotent (see `expire_due`)."""
    with engine.connect() as conn, Session(bind=conn) as session:
        detail = expire_due(session, clock.now())
        session.commit()
    return detail


def _fail_if_any(failures: list[dict[str, str]], detail: dict[str, Any]) -> dict[str, Any]:
    """The detail of a run over every store; `JobFailed`, with what it did manage, if a store
    failed."""
    if not failures:
        return detail
    listed = "; ".join(" ".join(failure.values()) for failure in failures)
    raise JobFailed(f"failed for {listed}", detail | {"failures": failures})


def job_daily_sales(engine: Engine, clock: Clock) -> dict[str, Any]:
    """Sum up the sales of every business day that is over and not done yet, up to 90 days back:
    one transaction a day, oldest first (see `daily_sales`). A store that fails does not stop
    the others."""
    filled = daily_sales.fill_missing_days(engine, clock.now())
    return _fail_if_any(filled.failures, {"days": filled.days, "product_days": filled.product_days})


def job_suggestions(engine: Engine, clock: Clock) -> dict[str, Any]:
    """Rebuild every store's reorder suggestions, one transaction a store. The day that ended at
    a 04:00 cut-off is summed up first: at 04:30 it was too fresh (see `daily_sales.GRACE`).
    Suggestions are rebuilt also if that failed, from the days there are, and a store that
    fails does not stop the others."""
    filled = daily_sales.fill_missing_days(engine, clock.now())
    failures = list(filled.failures)
    counts = {"stores": 0, "days": filled.days, "suggestions": 0, "without_supplier": 0}
    for store_id, code in daily_sales.store_codes(engine):
        try:
            with engine.connect() as conn, Session(bind=conn) as session:
                refreshed = suggestions.refresh(session, store_id, clock.now())
                session.commit()
        except Exception as exc:
            failures.append({"store": code, "error": repr(exc)})
            continue
        counts["stores"] += 1
        counts["suggestions"] += refreshed.products
        counts["without_supplier"] += refreshed.without_supplier
    return _fail_if_any(failures, counts)


def job_post_counts(engine: Engine, clock: Clock) -> dict[str, Any]:
    """Go on posting the stock counts that are too large for one request, a few products a
    transaction (see `counts.post_next`), until they are done. What a stopped run did stays
    done. A count that cannot go on does not stop the others; products that could not be
    corrected are shown on their count, and do not fail the run."""
    with engine.connect() as conn, Session(bind=conn) as session:
        waiting = counts.waiting_counts(session)
    detail = {"counts": 0, "products": 0, "failed_products": 0}
    failures = []
    for count in waiting:
        finished = False
        try:
            while not finished:
                with engine.connect() as conn, Session(bind=conn) as session:
                    done = counts.post_next(session, clock, count)
                    session.commit()
                detail["products"] += done.products
                detail["failed_products"] += done.failed
                finished = done.finished
        except Exception as exc:
            failures.append({"count": count.number, "error": repr(exc)})
            continue
        detail["counts"] += 1
    return _fail_if_any(failures, detail)


# At most this many messages are sent in one run.
MAIL_BATCH = 50


def mail_secrets(settings: Settings) -> tuple[str, ...]:
    """What must never appear in a stored or logged mail error."""
    if settings.smtp_password is None:
        return ()
    password = settings.smtp_password.get_secret_value()
    return (password, *sender.auth_forms(settings.smtp_user or "", password))


def job_send_receipt_emails(
    engine: Engine,
    settings: Settings,
    clock: Clock,
    send: Callable[[Settings, EmailMessage], None] = sender.send,
) -> dict[str, Any]:
    """Send up to MAIL_BATCH due messages, one transaction each, so that a slow mail server
    holds one row lock and a crash loses at most one message's bookkeeping. A failure of
    the server itself (no connection, a refused login) ends the run, as the rest would only
    meet the same, and fails the job so that the status page shows it. A run with nothing due
    while failed messages wait for their retry says so in `retry_waiting`."""
    if not settings.smtp_host:
        return {"skipped": "smtp_not_configured"}
    # Configuration errors fail the run before any message's attempt is used up.
    if not settings.smtp_from:
        raise RuntimeError("SM_SMTP_FROM is not set")
    sender.refuse_plaintext_login(settings)
    secrets = mail_secrets(settings)
    counts = {"sent": 0, "retrying": 0, "failed": 0}
    for _ in range(MAIL_BATCH):
        with engine.connect() as conn, Session(bind=conn) as session:
            delivery = outbox.deliver_next(
                session, settings, clock.now(), send, lambda error: scrub(error, secrets)
            )
            session.commit()
        if delivery is None:
            break
        if delivery.outcome in counts:
            counts[delivery.outcome] += 1
        if delivery.server_error is not None:
            raise JobFailed(
                f"the mail server failed: {delivery.server_error}",
                {"attempted": sum(counts.values()), **counts},
            )
    detail = {"attempted": sum(counts.values()), **counts}
    if not detail["attempted"]:
        with engine.connect() as conn, Session(bind=conn) as session:
            waiting = outbox.retries_waiting(session)
        if waiting:
            detail["retry_waiting"] = waiting
    return detail


def job_mail_retention(engine: Engine, clock: Clock) -> dict[str, Any]:
    """Remove old mail: see `outbox.apply_retention`. One transaction; idempotent."""
    with engine.connect() as conn, Session(bind=conn) as session:
        detail = outbox.apply_retention(session, clock.now())
        session.commit()
    return detail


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
# At most this many short segment names go into a run's detail.
SHORT_SEGMENTS_LISTED = 20


def _complete_wal_names(wal_dir: Path) -> list[str]:
    if not wal_dir.is_dir():
        return []
    return sorted(
        p.name
        for p in wal_dir.iterdir()
        if _is_complete_wal_name(p.name) and p.is_file() and not p.is_symlink()
    )


def _short_segments(
    settings: Settings, wal_dir: Path, names: list[str], now: datetime
) -> tuple[list[str], list[str]]:
    """Archived segments that stopped short of full size (untouched for SHORT_SEGMENT_GRACE),
    as `NAME (N bytes)`: (those that matter, those older than the newest local base
    backup's start WAL file, which recovery from that backup no longer needs). Without a
    readable base backup manifest every short segment matters."""
    start = newest_base_start_file(settings.backup_dir)
    matter: list[str] = []
    ignored: list[str] = []
    for name in names:
        if not WAL_SEGMENT_RE.fullmatch(name):
            continue
        try:
            st = (wal_dir / name).stat()
        except FileNotFoundError:
            continue
        written = datetime.fromtimestamp(st.st_mtime, UTC)
        if st.st_size != settings.wal_segment_size and now - written > SHORT_SEGMENT_GRACE:
            old = start is not None and wal_segment_precedes(name, start)
            (ignored if old else matter).append(f"{name} ({st.st_size} bytes)")
    return matter, ignored


def _upload_wal(
    settings: Settings, offsite_target: str, wal_dir: Path, local: list[str]
) -> dict[str, Any]:
    if not settings.backup_recipient:
        raise RuntimeError("backup_recipient not configured")
    recipient = pyrage.x25519.Recipient.from_str(settings.backup_recipient)
    target = target_from_url(offsite_target, s3_endpoint_url=settings.s3_endpoint_url)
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
                    skipped += 1  # still being copied (or truncated): never uploaded short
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


def job_wal_offsite_sync(settings: Settings, clock: Clock) -> dict[str, Any]:
    """Encrypt and upload every complete WAL file the offsite target does not have yet.

    Only complete archive names are considered (`.partial` files and temporary copies are
    skipped). The archive_command may copy non-atomically, so a segment is uploaded only
    when its size equals `settings.wal_segment_size`; a shorter (in-progress) one is
    skipped this run and picked up by a later run once it is full size. Timeline `.history`
    and `.backup` label files are small by nature and are uploaded whatever their size.
    A file that vanishes between listing and upload is skipped. Files already under `wal/`
    on the target are skipped by name, which makes the job idempotent.

    Only AFTER every full-size file has been uploaded (R39), and whether or not an offsite
    target is configured, the run FAILS (`JobFailed`, detail listing them) when a segment
    not written for SHORT_SEGMENT_GRACE is still short: a hole in the archive, e.g. after
    a power cut, not a copy in progress. A short segment older than the newest local base
    backup's start WAL file does not fail the run (recovery from that backup does not need
    it); it is listed in the detail as `ignored_short_segments`.

    The detail always says `target_configured`, which the status page reads (R40).
    """
    wal_dir = Path(settings.wal_archive_dir)
    local = _complete_wal_names(wal_dir)
    detail: dict[str, Any] = (
        {
            **_upload_wal(settings, settings.offsite_target, wal_dir, local),
            "target_configured": True,
        }
        if settings.offsite_target
        else {"skipped": "offsite_target not configured", "target_configured": False}
    )
    short, ignored = _short_segments(settings, wal_dir, local, clock.now())
    if ignored:
        detail["ignored_short_segments"] = ignored[:SHORT_SEGMENTS_LISTED]
    if short:
        detail["short_segments"] = short[:SHORT_SEGMENTS_LISTED]
        raise JobFailed(
            f"WAL archive has {len(short)} truncated segment(s) (expected after a power cut); "
            "point-in-time recovery cannot pass them, the other segments were still synced. "
            "Take a new base backup: the warning clears once they are older than the newest "
            f"base backup's start WAL file. {', '.join(short[:5])}",
            detail,
        )
    return detail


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
