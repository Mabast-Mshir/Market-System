"""The scheduler: registers every job in `JOB_SCHEDULE` and runs them in store-local time."""

import signal
from collections.abc import Callable
from typing import Any
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from supermarket.core.clock import Clock
from supermarket.core.db import make_engine
from supermarket.core.settings import Settings
from supermarket.ops import jobs
from supermarket.ops.jobs import JOB_SCHEDULE, run_job
from supermarket.stores.models import Store

# A worker restarted a little late still runs the job it missed (once: coalesce).
MISFIRE_GRACE_SECONDS = 3600


def lookup_timezone(session: Session) -> str:
    """The store's time zone, or UTC if there is no store yet."""
    zone = session.execute(
        select(Store.timezone).order_by(Store.created_at, Store.id).limit(1)
    ).scalar_one_or_none()
    return zone or "UTC"


def store_timezone(settings: Settings) -> str:
    engine = make_engine(settings.database_url)
    try:
        with Session(engine) as session:
            return lookup_timezone(session)
    finally:
        engine.dispose()


def _passwords(settings: Settings) -> tuple[str, ...]:
    urls = (settings.database_url, settings.owner_url)
    return tuple(p for u in urls if (p := make_url(u).password))


def build_scheduler(
    settings: Settings, clock: Clock, *, timezone: str | None = None
) -> BlockingScheduler:
    """A scheduler with every job registered (`max_instances=1`, `coalesce=True`).

    Times are in the store's time zone (looked up unless `timezone` is given; UTC if there
    is no store). Nothing runs until `.start()`.
    """
    zone = ZoneInfo(timezone or store_timezone(settings))
    app_engine = make_engine(settings.database_url)
    owner_engine = make_engine(settings.owner_url)
    secrets = (*_passwords(settings), *jobs.mail_secrets(settings))

    work: dict[str, Callable[[], dict[str, Any]]] = {
        "partitions": lambda: jobs.job_partitions(owner_engine, clock),
        "backup": lambda: jobs.job_backup(settings, clock),
        "base_backup": lambda: jobs.job_base_backup(settings, clock),
        "restore_check": lambda: jobs.job_restore_check(settings),
        "verify_ledger": lambda: jobs.job_verify_ledger(app_engine),
        "loyalty_expiry": lambda: jobs.job_loyalty_expiry(app_engine, clock),
        "stored_value_expiry": lambda: jobs.job_stored_value_expiry(app_engine, clock),
        "daily_sales": lambda: jobs.job_daily_sales(app_engine, clock),
        "suggestions": lambda: jobs.job_suggestions(app_engine, clock),
        "mail_retention": lambda: jobs.job_mail_retention(app_engine, clock),
        "send_receipt_emails": lambda: jobs.job_send_receipt_emails(app_engine, settings, clock),
        "post_counts": lambda: jobs.job_post_counts(app_engine, clock),
        "wal_offsite_sync": lambda: jobs.job_wal_offsite_sync(settings, clock),
        "disk_space": lambda: jobs.job_disk_space(settings),
    }
    scheduler = BlockingScheduler(timezone=zone)
    for name, spec in JOB_SCHEDULE.items():
        trigger = (
            IntervalTrigger(minutes=spec.interval_minutes, timezone=zone)
            if spec.interval_minutes
            else CronTrigger(timezone=zone, **(spec.cron or {}))
        )

        def run(name: str = name, idle: Any = spec.idle, heartbeat: Any = spec.heartbeat) -> bool:
            return run_job(
                app_engine, clock, name, work[name], secrets=secrets, idle=idle, heartbeat=heartbeat
            )

        scheduler.add_job(
            run,
            trigger,
            id=name,
            name=name,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=MISFIRE_GRACE_SECONDS,
        )
    return scheduler


def run_worker(scheduler: BlockingScheduler) -> None:
    """Block running `scheduler`; SIGTERM stops it cleanly."""

    def stop(*_: object) -> None:
        scheduler.shutdown(wait=False)

    signal.signal(signal.SIGTERM, stop)
    try:
        scheduler.start()
    except KeyboardInterrupt, SystemExit:
        pass
