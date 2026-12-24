import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pyrage
import pytest
from factories import make_product, make_store
from sqlalchemy import text
from typer.testing import CliRunner

from supermarket import cli
from supermarket.cli import app
from supermarket.core.clock import FixedClock, SystemClock
from supermarket.core.ids import uuid7
from supermarket.core.partitions import PARTITIONED_TABLES
from supermarket.ops import jobs, worker
from supermarket.ops.jobs import JOB_SCHEDULE, run_job, scrub
from supermarket.ops.targets import LocalDirectoryTarget

NOW = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)


@pytest.fixture
def job_runs_cleanup(owner_engine):
    """run_job commits: remove the rows these tests create (job names start with test_)."""
    yield
    with owner_engine.begin() as conn:
        conn.execute(text("delete from ops_job_runs where job like 'test\\_%'"))


def sync(s):
    """The WAL sync job at the real time (the files' mtimes are real)."""
    return jobs.job_wal_offsite_sync(s, SystemClock())


def rows(engine, job: str):
    with engine.connect() as conn:
        return conn.execute(
            text("select ok, detail, started_at, finished_at from ops_job_runs where job = :j"),
            {"j": job},
        ).all()


def test_run_job_records_success_and_failure(app_engine, clock, job_runs_cleanup):
    assert run_job(app_engine, clock, "test_ok", lambda: {"n": 3}) is True

    def boom() -> dict:
        raise RuntimeError("disk on fire")

    assert run_job(app_engine, clock, "test_bad", boom) is False  # does not raise
    ok_row = rows(app_engine, "test_ok")[0]
    assert ok_row.ok is True and ok_row.detail == {"n": 3}
    assert ok_row.started_at == NOW and ok_row.finished_at == NOW
    bad_row = rows(app_engine, "test_bad")[0]
    assert bad_row.ok is False
    assert bad_row.detail == {"error": repr(RuntimeError("disk on fire"))}


def test_run_job_never_raises_even_for_base_exceptions_it_can_handle(app_engine, clock):
    class Dead:
        def begin(self):
            raise OSError("database is down")

    assert run_job(Dead(), clock, "test_x", lambda: {}) is False


def test_error_detail_never_contains_secrets(app_engine, clock, job_runs_cleanup):
    def boom() -> dict:
        raise RuntimeError(
            "connect failed: postgresql+psycopg://sm_owner:hunter2@db:5432/x and "
            "s3://AKIA:sekrit/ket@bucket/p; also host=db password=hunter2 user=u; "
            "and the configured one: ownerpw-9"
        )

    assert run_job(app_engine, clock, "test_leak", boom, secrets=("ownerpw-9", "")) is False
    stored = json.dumps(rows(app_engine, "test_leak")[0].detail)
    for secret in ("hunter2", "sekrit", "ownerpw-9"):
        assert secret not in stored
    assert "postgresql+psycopg://sm_owner:***@db:5432/x" in stored


def test_scrub_leaves_clean_text_alone():
    assert scrub("plain error: no such file /x/y") == "plain error: no such file /x/y"
    assert scrub("see https://example.com/a?b=c") == "see https://example.com/a?b=c"


def test_success_detail_is_scrubbed_too(app_engine, clock, job_runs_cleanup):
    assert run_job(app_engine, clock, "test_d", lambda: {"u": "s3://k:topsecret@b/p"}) is True
    assert "topsecret" not in json.dumps(rows(app_engine, "test_d")[0].detail)


def test_job_schedule_values():
    assert {k: v.stale_after for k, v in JOB_SCHEDULE.items()} == {
        "partitions": timedelta(hours=48),
        "backup": timedelta(hours=36),
        "base_backup": timedelta(days=8),
        "restore_check": timedelta(days=8),
        "verify_ledger": timedelta(hours=36),
        "loyalty_expiry": timedelta(hours=36),
        "stored_value_expiry": timedelta(hours=36),
        "daily_sales": timedelta(hours=36),
        "suggestions": timedelta(hours=36),
        "mail_retention": timedelta(hours=36),
        "send_receipt_emails": timedelta(hours=24),
        "post_counts": timedelta(hours=24),
        "wal_offsite_sync": None,  # never stale by age: a closed shop makes no WAL (R37c)
        "disk_space": timedelta(hours=3),
    }
    wal = JOB_SCHEDULE["wal_offsite_sync"]
    assert wal.offsite_stale_after == timedelta(hours=24)  # R39/R40: only with a target
    assert wal.heartbeat == timedelta(hours=12)


def test_scheduler_registers_expected_jobs(settings, clock):
    scheduler = worker.build_scheduler(settings, clock, timezone="Asia/Baghdad")
    registered = {j.id: j for j in scheduler.get_jobs()}
    assert set(registered) == set(JOB_SCHEDULE)
    for job in registered.values():
        assert job.max_instances == 1 and job.coalesce is True
        assert str(job.trigger.timezone) == "Asia/Baghdad"
    # Friday 2026-12-18 10:00 UTC; Baghdad is UTC+3 all year.
    fire = lambda name: registered[name].trigger.get_next_fire_time(None, NOW)  # noqa: E731
    assert fire("backup") == datetime(2026, 12, 18, 23, 30, tzinfo=UTC)  # 02:30 local
    assert fire("partitions") == datetime(2026, 12, 18, 22, 0, tzinfo=UTC)  # 01:00
    assert fire("verify_ledger") == datetime(2026, 12, 19, 2, 0, tzinfo=UTC)  # 05:00
    assert fire("loyalty_expiry") == datetime(2026, 12, 18, 22, 30, tzinfo=UTC)  # 01:30
    assert fire("stored_value_expiry") == datetime(2026, 12, 18, 22, 45, tzinfo=UTC)  # 01:45
    assert fire("daily_sales") == datetime(2026, 12, 19, 1, 30, tzinfo=UTC)  # 04:30
    assert fire("suggestions") == datetime(2026, 12, 19, 2, 0, tzinfo=UTC)  # 05:00
    assert fire("base_backup") == datetime(2026, 12, 20, 0, 0, tzinfo=UTC)  # Sunday 03:00
    assert fire("restore_check") == datetime(2026, 12, 20, 1, 30, tzinfo=UTC)  # Sunday 04:30
    assert registered["wal_offsite_sync"].trigger.interval == timedelta(minutes=5)
    assert registered["disk_space"].trigger.interval == timedelta(minutes=60)


def test_scheduler_in_utc(settings, clock):
    scheduler = worker.build_scheduler(settings, clock, timezone="UTC")
    backup = {j.id: j for j in scheduler.get_jobs()}["backup"]
    assert str(backup.trigger.timezone) == "UTC"
    assert backup.trigger.get_next_fire_time(None, NOW) == datetime(2026, 12, 19, 2, 30, tzinfo=UTC)


def test_lookup_timezone_reads_the_store_row(db, clock):
    assert worker.lookup_timezone(db) == "UTC"  # no store: UTC
    make_store(db, clock, timezone="Asia/Tokyo")
    assert worker.lookup_timezone(db) == "Asia/Tokyo"


def test_scheduler_default_timezone_is_utc_when_the_database_has_no_store(settings, clock):
    scheduler = worker.build_scheduler(settings, clock)
    assert str(scheduler.timezone) == "UTC"


def test_job_partitions_creates_future_months(owner_conn):
    class Rolled:  # job_partitions only needs .begin(); keep the DDL in the rolled-back txn
        @contextmanager
        def begin(self):
            yield owner_conn

    clock = FixedClock(datetime(2041, 11, 20, 12, 0, tzinfo=UTC))
    detail = jobs.job_partitions(Rolled(), clock)
    expected = {"p204111", "p204112", "p204201", "p204202"}
    for table in PARTITIONED_TABLES:
        assert {n.removeprefix(f"{table}_") for n in detail["created"][table]} == expected
        assert owner_conn.scalar(text("select to_regclass(:n)"), {"n": f"{table}_p204202"})
    assert jobs.job_partitions(Rolled(), clock) == {"created": {t: [] for t in PARTITIONED_TABLES}}


class RolledBackEngine:
    def __init__(self, conn) -> None:
        self.conn = conn

    @contextmanager
    def connect(self):
        yield self.conn


def test_job_verify_ledger_ok_and_failing(db, clock):
    engine = RolledBackEngine(db.connection())
    assert jobs.job_verify_ledger(engine) == {
        "mismatches": 0,
        "batch_mismatches": 0,
        "points_mismatches": 0,
        "stored_value_mismatches": 0,
    }
    store = make_store(db, clock)
    product = make_product(db, clock, store)
    db.execute(
        text(
            "insert into stock_balances (store_id, product_id, quantity, updated_at) "
            "values (:s, :p, 7, now())"
        ),
        {"s": store.id, "p": product.id},
    )
    with pytest.raises(RuntimeError, match="1 stock balance"):
        jobs.job_verify_ledger(engine)


def test_job_verify_ledger_names_batch_problems(db, clock):
    store = make_store(db, clock)
    product = make_product(db, clock, store)
    db.execute(
        text(
            "insert into stock_batches (id, store_id, product_id, expiry_date, received_at, "
            "quantity_received, quantity_remaining) "
            "values (gen_random_uuid(), :s, :p, '2027-01-01', now(), 5, 5)"
        ),
        {"s": store.id, "p": product.id},
    )
    with pytest.raises(RuntimeError) as failed:
        jobs.job_verify_ledger(RolledBackEngine(db.connection()))
    assert str(failed.value) == (
        "1 batch(es) differ from their entries; 1 product(s) have more in batches than in stock"
    )


def insert_run(db, job: str, at: datetime, *, ok: bool, detail: dict | None = None) -> None:
    db.execute(
        text(
            "insert into ops_job_runs (id, job, started_at, finished_at, ok, detail) "
            "values (:id, :job, :at, :at, :ok, CAST(:detail AS jsonb))"
        ),
        {"id": uuid7(), "job": job, "at": at, "ok": ok, "detail": json.dumps(detail or {})},
    )


def test_ops_status_marks_stale_and_failed(client_as, db, clock):
    admin = client_as("admin")  # logged in "now"; the runs below are 37 h old
    past = NOW - timedelta(hours=37)  # equivalent to advancing the clock 37 h after the runs
    insert_run(db, "backup", past, ok=True, detail={"file": "a"})
    insert_run(db, "verify_ledger", past, ok=True)
    insert_run(db, "verify_ledger", past + timedelta(minutes=5), ok=False, detail={"error": "x"})
    insert_run(db, "restore_check", NOW - timedelta(days=1), ok=True)
    db.flush()
    by_name = {j["name"]: j for j in admin.get("/api/ops/status").json()["jobs"]}
    assert list(by_name) == list(JOB_SCHEDULE)
    assert by_name["backup"]["stale"] is True  # 37 h > 36 h
    assert by_name["backup"]["last_ok"] is True
    assert by_name["backup"]["detail"] == {"file": "a"}
    assert by_name["backup"]["last_ok_at"] == by_name["backup"]["last_run_at"]
    assert by_name["restore_check"]["stale"] is False
    vl = by_name["verify_ledger"]  # failed latest run; last success 37 h ago -> stale too
    assert vl["last_ok"] is False and vl["detail"] == {"error": "x"}
    assert vl["stale"] is True
    assert vl["last_ok_at"].startswith("2026-12-16T21:00:00")
    assert vl["last_run_at"].startswith("2026-12-16T21:05:00")
    never = by_name["partitions"]
    assert never == {
        "name": "partitions",
        "last_run_at": None,
        "last_ok_at": None,
        "last_ok": None,
        "stale": True,
        "detail": None,
    }


def test_ops_status_fresh_job_is_not_stale_even_after_one_failure(client_as, db, clock):
    admin = client_as("admin")
    insert_run(db, "backup", NOW - timedelta(hours=10), ok=True)
    insert_run(db, "backup", NOW - timedelta(hours=1), ok=False, detail={"error": "e"})
    db.flush()
    backup = {j["name"]: j for j in admin.get("/api/ops/status").json()["jobs"]}["backup"]
    assert backup["stale"] is False and backup["last_ok"] is False


def test_ops_status_requires_settings_manage(client_as, client):
    assert client_as("manager").get("/api/ops/status").status_code == 403
    assert client.get("/api/ops/status").status_code == 401
    body = client_as("manager").get("/api/ops/status").json()
    assert body["error"]["code"]


def test_wal_sync_uploads_only_new_files(tmp_path, settings):
    identity = pyrage.x25519.Identity.generate()
    wal = tmp_path / "wal"
    wal.mkdir()
    offsite = tmp_path / "offsite"
    s = settings.model_copy(
        update={
            "wal_archive_dir": wal,
            "offsite_target": f"file://{offsite}",
            "backup_recipient": str(identity.to_public()),
            "wal_segment_size": 700,
        }
    )
    seg = lambda n: f"{n:024X}"  # noqa: E731
    (wal / seg(1)).write_bytes(b"wal-one" * 100)  # 700 bytes: a full segment
    (wal / seg(2)).write_bytes(b"w" * 700)
    (wal / (seg(3) + ".partial")).write_bytes(b"incomplete")  # still being archived
    (wal / "tmp-copy").write_bytes(b"junk")
    (wal / "notes.txt").write_bytes(b"junk")
    assert sync(s) == {
        "uploaded": 2,
        "already_offsite": 0,
        "skipped": 0,
        "target_configured": True,
    }
    target = LocalDirectoryTarget(offsite)
    assert target.list("wal/") == [f"wal/{seg(1)}.age", f"wal/{seg(2)}.age"]
    stored = (offsite / "wal" / f"{seg(1)}.age").read_bytes()
    assert b"wal-one" not in stored  # encrypted
    assert pyrage.decrypt(stored, [identity]) == b"wal-one" * 100
    assert oct((offsite / "wal" / f"{seg(1)}.age").stat().st_mode & 0o777) == "0o600"

    (wal / seg(3)).write_bytes(b"t" * 700)
    (wal / (seg(3) + ".partial")).unlink()
    assert sync(s) == {
        "uploaded": 1,
        "already_offsite": 2,
        "skipped": 0,
        "target_configured": True,
    }
    assert len(target.list("wal/")) == 3
    assert sync(s) == {
        "uploaded": 0,
        "already_offsite": 3,
        "skipped": 0,
        "target_configured": True,
    }
    assert not list(offsite.rglob("*.partial"))


def test_wal_sync_without_offsite_target_is_a_noop(tmp_path, settings):
    s = settings.model_copy(update={"wal_archive_dir": tmp_path, "offsite_target": None})
    assert sync(s) == {"skipped": "offsite_target not configured", "target_configured": False}


def test_wal_sync_requires_recipient_when_offsite_is_set(tmp_path, settings):
    s = settings.model_copy(
        update={
            "wal_archive_dir": tmp_path,
            "offsite_target": f"file://{tmp_path / 'o'}",
            "backup_recipient": None,
        }
    )
    with pytest.raises(RuntimeError, match="backup_recipient"):
        sync(s)


def test_job_restore_check_fails_when_there_is_no_backup(tmp_path, settings):
    s = settings.model_copy(update={"backup_dir": tmp_path / "none"})
    with pytest.raises(FileNotFoundError):
        jobs.job_restore_check(s)


def test_worker_runner_records_through_run_job(settings, clock, monkeypatch):
    calls = []
    monkeypatch.setattr(
        worker, "run_job", lambda engine, c, name, fn, **kw: calls.append((name, kw)) or True
    )
    scheduler = worker.build_scheduler(settings, clock, timezone="UTC")
    job = {j.id: j for j in scheduler.get_jobs()}["wal_offsite_sync"]
    job.func()
    assert calls[0][0] == "wal_offsite_sync"
    assert "secrets" in calls[0][1]
    assert calls[0][1]["idle"] is JOB_SCHEDULE["wal_offsite_sync"].idle


def test_cli_ensure_partitions_fails_with_nonzero_exit(monkeypatch):
    dead = "postgresql+psycopg://sm_owner:pw-canary-1@127.0.0.1:1/none"
    monkeypatch.setenv("SUPERMARKET_DATABASE_URL", dead)
    monkeypatch.setenv("SUPERMARKET_OWNER_DATABASE_URL", dead)
    result = CliRunner().invoke(app, ["ensure-partitions"])
    assert result.exit_code == 1
    assert "pw-canary-1" not in result.output


def test_cli_ensure_partitions_success(monkeypatch):
    monkeypatch.setenv("SUPERMARKET_DATABASE_URL", "postgresql+psycopg://x@127.0.0.1:1/n")
    monkeypatch.setenv("SUPERMARKET_OWNER_DATABASE_URL", "postgresql+psycopg://x@127.0.0.1:1/n")
    monkeypatch.setattr(
        cli, "run_job_detail", lambda engine, clock, name, fn, **kw: (True, {"created": {}})
    )
    result = CliRunner().invoke(app, ["ensure-partitions"])
    assert result.exit_code == 0, result.output


def test_cli_worker_starts_the_scheduler(monkeypatch):
    monkeypatch.setenv("SUPERMARKET_DATABASE_URL", "postgresql+psycopg://x@127.0.0.1:1/n")
    monkeypatch.setenv("SUPERMARKET_OWNER_DATABASE_URL", "postgresql+psycopg://x@127.0.0.1:1/n")
    started = []

    class Fake:
        def start(self):
            started.append(True)

        def shutdown(self, wait=True):
            pass

    monkeypatch.setattr(cli, "build_scheduler", lambda settings, clock: Fake())
    result = CliRunner().invoke(app, ["worker"])
    assert result.exit_code == 0, result.output
    assert started == [True]


def test_migration_0008_grants_and_shape(owner_engine):
    with owner_engine.connect() as conn:
        privs = set(
            conn.execute(
                text(
                    "select privilege_type from information_schema.role_table_grants "
                    "where grantee = 'sm_app' and table_name = 'ops_job_runs'"
                )
            ).scalars()
        )
        assert {"SELECT", "INSERT", "UPDATE", "DELETE"} <= privs
        cols = set(
            conn.execute(
                text(
                    "select column_name from information_schema.columns "
                    "where table_name = 'ops_job_runs'"
                )
            ).scalars()
        )
    assert cols == {"id", "job", "started_at", "finished_at", "ok", "detail"}


def wal_settings(tmp_path, settings, size=64):
    identity = pyrage.x25519.Identity.generate()
    wal = tmp_path / "wal"
    wal.mkdir(exist_ok=True)
    return (
        identity,
        wal,
        settings.model_copy(
            update={
                "wal_archive_dir": wal,
                "offsite_target": f"file://{tmp_path / 'offsite'}",
                "backup_recipient": str(identity.to_public()),
                "wal_segment_size": size,
                "backup_dir": tmp_path / "backups",
            }
        ),
    )


def test_wal_sync_skips_a_short_segment_until_it_is_full_size(tmp_path, settings):
    identity, wal, s = wal_settings(tmp_path, settings)
    name = f"{1:024X}"
    (wal / name).write_bytes(b"a" * 20)  # caught mid-copy
    (wal / "00000002.history").write_bytes(b"1\t0/3000000\tno reason\n")  # small by nature
    assert sync(s) == {
        "uploaded": 1,
        "already_offsite": 0,
        "skipped": 1,
        "target_configured": True,
    }
    target = LocalDirectoryTarget(tmp_path / "offsite")
    assert target.list("wal/") == ["wal/00000002.history.age"]
    (wal / name).write_bytes(b"a" * 64)  # the copy finished
    assert sync(s) == {
        "uploaded": 1,
        "already_offsite": 1,
        "skipped": 0,
        "target_configured": True,
    }
    stored = (tmp_path / "offsite" / "wal" / f"{name}.age").read_bytes()
    assert pyrage.decrypt(stored, [identity]) == b"a" * 64
    assert sync(s) == {
        "uploaded": 0,
        "already_offsite": 2,
        "skipped": 0,
        "target_configured": True,
    }


def test_wal_sync_survives_a_file_deleted_mid_run(tmp_path, settings, monkeypatch):
    _, wal, s = wal_settings(tmp_path, settings)
    for n in (1, 2, 3):
        (wal / f"{n:024X}").write_bytes(b"x" * 64)
    real = jobs.encrypt_file_atomic

    def vanish(src, dest, recipient):
        if src.name == f"{2:024X}":
            src.unlink()
        real(src, dest, recipient)

    monkeypatch.setattr(jobs, "encrypt_file_atomic", vanish)
    assert sync(s) == {
        "uploaded": 2,
        "already_offsite": 0,
        "skipped": 1,
        "target_configured": True,
    }
    assert len(LocalDirectoryTarget(tmp_path / "offsite").list("wal/")) == 2


def test_run_job_scrubs_a_trailing_password_without_raising(app_engine, clock, job_runs_cleanup):
    def boom() -> dict:
        raise RuntimeError("connect: host=db password=hunter2")

    assert run_job(app_engine, clock, "test_tail", boom) is False
    stored = json.dumps(rows(app_engine, "test_tail")[0].detail)
    assert "hunter2" not in stored and "password=***" in stored


@pytest.mark.parametrize("secret", ["pässwörd-ü", 'pa"ss', "a:b,c}d", 'it\'s "both" \\ ok'])
def test_run_job_scrubs_awkward_configured_passwords(app_engine, clock, job_runs_cleanup, secret):
    def boom() -> dict:
        raise RuntimeError(f"auth failed with {secret}")  # repr() escapes quotes and backslashes

    assert run_job(app_engine, clock, "test_odd", boom, secrets=(secret,)) is False
    detail = rows(app_engine, "test_odd")[0].detail
    assert "error" in detail and "***" in detail["error"]
    for part in (secret, repr(secret)[1:-1]):
        assert part not in detail["error"]
    ok_secret = {"x": secret}
    assert run_job(app_engine, clock, "test_odd2", lambda: ok_secret, secrets=(secret,)) is True
    assert rows(app_engine, "test_odd2")[0].detail == {"x": "***"}


def test_run_job_scrubs_nested_detail(app_engine, clock, job_runs_cleanup):
    detail = {
        "a": ["s3://u:p4ss@b/x", {"deep": "password=zzz"}],
        "n": 3,
        "ok": True,
        "none": None,
        "s3://k:keypw@h": "key",
    }
    assert run_job(app_engine, clock, "test_nest", lambda: detail) is True
    stored = json.dumps(rows(app_engine, "test_nest")[0].detail)
    for secret in ("p4ss", "zzz", "keypw"):
        assert secret not in stored
    assert rows(app_engine, "test_nest")[0].detail["n"] == 3


def test_a_failing_scrubber_never_escapes_and_is_never_stored_raw(
    app_engine, clock, job_runs_cleanup, monkeypatch
):
    def bad_scrub(value, secrets=()):
        raise ValueError("scrubber broke")

    monkeypatch.setattr(jobs, "scrub", bad_scrub)

    def boom() -> dict:
        raise KeyError("password=hunter2")

    assert run_job(app_engine, clock, "test_sf", boom) is False
    assert rows(app_engine, "test_sf")[0].detail == {"error": "KeyError"}
    assert run_job(app_engine, clock, "test_sf2", lambda: {"a": "b"}) is False
    assert rows(app_engine, "test_sf2")[0].detail == {"error": "ValueError"}


def test_run_job_returns_false_when_recording_fails_even_with_password_text(clock):
    class Dead:
        def begin(self):
            raise OSError("db down password=hunter2")

    def boom() -> dict:
        raise RuntimeError("connect: host=db password=hunter2")

    assert run_job(Dead(), clock, "test_dead", boom) is False


# ---- I4: no run rows for idle WAL syncs; disk space ---------------------------------------


def test_idle_run_is_not_recorded_but_work_and_failures_are(app_engine, clock, job_runs_cleanup):
    idle = JOB_SCHEDULE["wal_offsite_sync"].idle
    nothing = {"uploaded": 0, "already_offsite": 3, "skipped": 0}
    assert run_job(app_engine, clock, "test_wal", lambda: nothing, idle=idle) is True
    assert run_job(app_engine, clock, "test_wal", lambda: {"skipped": "x"}, idle=idle) is True
    assert rows(app_engine, "test_wal") == []
    assert run_job(app_engine, clock, "test_wal", lambda: {"uploaded": 2}, idle=idle) is True
    assert [r.ok for r in rows(app_engine, "test_wal")] == [True]

    def boom() -> dict:
        raise RuntimeError("offsite unreachable")

    clock.advance(timedelta(minutes=5))
    assert run_job(app_engine, clock, "test_wal", boom, idle=idle) is False
    assert sorted(r.ok for r in rows(app_engine, "test_wal")) == [False, True]
    # after a failure, the next success is recorded even with nothing to do (clears the
    # warning); the one after that is idle again and not recorded
    clock.advance(timedelta(minutes=5))
    assert run_job(app_engine, clock, "test_wal", lambda: nothing, idle=idle) is True
    clock.advance(timedelta(minutes=5))
    assert run_job(app_engine, clock, "test_wal", lambda: nothing, idle=idle) is True
    assert sorted(r.ok for r in rows(app_engine, "test_wal")) == [False, True, True]


def test_ops_status_wal_sync_never_stale_by_age_only_by_failure(client_as, db, clock):
    admin = client_as("admin")
    status = lambda: {j["name"]: j for j in admin.get("/api/ops/status").json()["jobs"]}  # noqa: E731
    assert status()["wal_offsite_sync"]["stale"] is False  # never ran: fine (no WAL yet)
    insert_run(db, "wal_offsite_sync", NOW - timedelta(days=3), ok=True, detail={"uploaded": 1})
    db.flush()
    assert status()["wal_offsite_sync"]["stale"] is False  # shop closed for days: fine
    insert_run(db, "wal_offsite_sync", NOW - timedelta(minutes=5), ok=False, detail={"error": "e"})
    db.flush()
    wal = status()["wal_offsite_sync"]
    assert wal["last_ok"] is False and wal["stale"] is False  # the failure is the signal


# ---- I5: a truncated archived segment fails the sync -------------------------------------


def _age(path, minutes):
    import os
    import time

    t = time.time() - minutes * 60
    os.utime(path, (t, t))


def test_wal_sync_fails_on_an_old_short_segment(tmp_path, settings):
    _, wal, s = wal_settings(tmp_path, settings)
    name = f"{7:024X}"
    (wal / name).write_bytes(b"a" * 20)
    _age(wal / name, 9)  # may still be being copied: skipped, not an error
    assert sync(s)["skipped"] == 1
    _age(wal / name, 11)  # untouched for over 10 minutes and still short: a hole
    with pytest.raises(RuntimeError, match=name):
        sync(s)
    # also without an offsite target: the archive itself is broken
    no_target = s.model_copy(update={"offsite_target": None})
    with pytest.raises(RuntimeError, match="truncated"):
        sync(no_target)
    # an old FULL segment and an old small .history file are fine
    (wal / name).write_bytes(b"a" * 64)
    _age(wal / name, 60)
    (wal / "00000002.history").write_bytes(b"1\t0/3000000\tno reason\n")
    _age(wal / "00000002.history", 60)
    assert sync(no_target) == {
        "skipped": "offsite_target not configured",
        "target_configured": False,
    }


def test_disk_space_reports_both_directories(tmp_path, settings):
    s = settings.model_copy(
        update={
            "backup_dir": tmp_path,
            "wal_archive_dir": tmp_path,
            "disk_low_free_gib": 0,
            "disk_low_free_percent": 0,
        }
    )
    detail = jobs.job_disk_space(s)
    assert set(detail) == {"backups", "wal_archive"}
    for d in detail.values():
        assert d["free_bytes"] > 0 and d["total_bytes"] >= d["free_bytes"]
        assert 0 <= d["free_percent"] <= 100


@pytest.mark.parametrize(
    "free,total,low",
    [
        (4 * 1024**3, 1000 * 1024**3, True),  # under 5 GiB
        (20 * 1024**3, 1000 * 1024**3, True),  # 2 %
        (60 * 1024**3, 100 * 1024**3, False),
        (6 * 1024**3, 50 * 1024**3, False),  # 12 %, 6 GiB
    ],
)
def test_disk_space_fails_below_either_threshold(tmp_path, settings, monkeypatch, free, total, low):
    import shutil
    from collections import namedtuple

    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: usage(total, total - free, free))
    s = settings.model_copy(update={"backup_dir": tmp_path, "wal_archive_dir": tmp_path})
    if low:
        with pytest.raises(RuntimeError, match="low disk space"):
            jobs.job_disk_space(s)
    else:
        assert jobs.job_disk_space(s)["backups"]["free_bytes"] == free


def test_ops_status_shows_a_failed_disk_check(client_as, db, clock):
    admin = client_as("admin")
    error = "RuntimeError('low disk space: wal_archive 1.0 GiB free (1%)')"
    insert_run(db, "disk_space", NOW - timedelta(minutes=10), ok=False, detail={"error": error})
    db.flush()
    disk = {j["name"]: j for j in admin.get("/api/ops/status").json()["jobs"]}["disk_space"]
    assert disk["last_ok"] is False and "low disk space" in disk["detail"]["error"]


# ---- R39: a truncated segment never stops the other uploads; staleness with a target ------


def seg(n: int, timeline: int = 1) -> str:
    return f"{timeline:08X}{n:016X}"


def write_base_backup(backup_dir, stamp: str, start_wal_file: str | None) -> None:
    """A local base backup and its manifest (None: the manifest is missing)."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    name = f"base-{stamp}.tar.gz.age"
    (backup_dir / name).write_bytes(b"encrypted")
    if start_wal_file is not None:
        (backup_dir / f"{name}.manifest.json").write_text(
            json.dumps({"start_wal_file": start_wal_file})
        )


def test_wal_sync_uploads_full_segments_then_fails_on_an_old_short_one(tmp_path, settings):
    identity, wal, s = wal_settings(tmp_path, settings)
    (wal / seg(1)).write_bytes(b"1" * 64)
    (wal / seg(2)).write_bytes(b"2" * 20)  # truncated by a power cut
    _age(wal / seg(2), 60)
    (wal / seg(3)).write_bytes(b"3" * 64)
    (wal / "00000002.history").write_bytes(b"1\t0/3000000\tno reason\n")
    with pytest.raises(jobs.JobFailed) as failed:
        sync(s)
    target = LocalDirectoryTarget(tmp_path / "offsite")
    assert target.list("wal/") == [
        f"wal/{seg(1)}.age",
        f"wal/{seg(3)}.age",
        "wal/00000002.history.age",
    ]
    stored = (tmp_path / "offsite" / "wal" / f"{seg(3)}.age").read_bytes()
    assert pyrage.decrypt(stored, [identity]) == b"3" * 64
    assert seg(2) in str(failed.value) and "base backup" in str(failed.value)
    detail = failed.value.detail
    assert detail["uploaded"] == 3 and detail["skipped"] == 1
    assert detail["short_segments"] == [f"{seg(2)} (20 bytes)"]
    # the next run fails again but uploads nothing twice; a new full segment still goes up
    (wal / seg(4)).write_bytes(b"4" * 64)
    with pytest.raises(jobs.JobFailed) as again:
        sync(s)
    assert again.value.detail["uploaded"] == 1
    assert again.value.detail["already_offsite"] == 3


def test_run_job_records_the_detail_of_a_failed_wal_sync(
    tmp_path, settings, app_engine, job_runs_cleanup
):
    _, wal, s = wal_settings(tmp_path, settings)
    (wal / seg(1)).write_bytes(b"1" * 64)
    (wal / seg(2)).write_bytes(b"2" * 20)
    _age(wal / seg(2), 60)
    ok, detail = jobs.run_job_detail(app_engine, SystemClock(), "test_wal_r39", lambda: sync(s))
    assert ok is False
    assert detail["uploaded"] == 1
    assert detail["short_segments"] == [f"{seg(2)} (20 bytes)"]
    assert seg(2) in detail["error"]
    assert rows(app_engine, "test_wal_r39")[0].detail == detail


def test_wal_sync_ignores_a_short_segment_older_than_the_newest_base_backup(tmp_path, settings):
    _, wal, s = wal_settings(tmp_path, settings)
    for n in (5, 6):
        (wal / seg(n)).write_bytes(b"x" * 64)
    (wal / seg(3)).write_bytes(b"3" * 20)  # the hole from last week's power cut
    _age(wal / seg(3), 60 * 24)
    write_base_backup(s.backup_dir, "20261206T030000Z", seg(1))
    write_base_backup(s.backup_dir, "20261213T030000Z", seg(5))  # newest: starts after it
    assert sync(s) == {
        "uploaded": 2,
        "already_offsite": 0,
        "skipped": 1,
        "target_configured": True,
        "ignored_short_segments": [f"{seg(3)} (20 bytes)"],
    }
    # a short segment at (or after) the newest base backup's start still fails the run
    (wal / seg(5)).write_bytes(b"5" * 20)
    _age(wal / seg(5), 60)
    with pytest.raises(jobs.JobFailed, match=seg(5)):
        sync(s)


def test_wal_sync_compares_short_segments_like_cleanup_does(tmp_path, settings):
    _, wal, s = wal_settings(tmp_path, settings)
    # on the newer timeline 2: sorts after a timeline-1 start file, as cleanup_wal keeps it
    (wal / seg(3, timeline=2)).write_bytes(b"3" * 20)
    _age(wal / seg(3, timeline=2), 60)
    write_base_backup(s.backup_dir, "20261213T030000Z", seg(5, timeline=1))
    with pytest.raises(jobs.JobFailed, match=seg(3, timeline=2)):
        sync(s)


def test_wal_sync_without_a_base_backup_manifest_counts_every_short_segment(tmp_path, settings):
    _, wal, s = wal_settings(tmp_path, settings)
    (wal / seg(3)).write_bytes(b"3" * 20)
    _age(wal / seg(3), 60)
    with pytest.raises(jobs.JobFailed, match=seg(3)):
        sync(s)  # no base backup at all
    write_base_backup(s.backup_dir, "20261213T030000Z", None)  # manifest missing
    with pytest.raises(jobs.JobFailed, match=seg(3)):
        sync(s)
    # an unreadable newest manifest falls back to the newest readable one
    write_base_backup(s.backup_dir, "20261206T030000Z", seg(5))
    assert sync(s)["ignored_short_segments"] == [f"{seg(3)} (20 bytes)"]


def test_wal_sync_a_recent_short_segment_is_not_a_failure(tmp_path, settings):
    _, wal, s = wal_settings(tmp_path, settings)
    (wal / seg(1)).write_bytes(b"1" * 64)
    (wal / seg(2)).write_bytes(b"2" * 20)  # still being copied
    _age(wal / seg(2), 9)
    assert sync(s) == {
        "uploaded": 1,
        "already_offsite": 0,
        "skipped": 1,
        "target_configured": True,
    }


def test_wal_sync_ignored_short_segments_also_without_a_target(tmp_path, settings):
    _, wal, s = wal_settings(tmp_path, settings)
    s = s.model_copy(update={"offsite_target": None})
    (wal / seg(3)).write_bytes(b"3" * 20)
    _age(wal / seg(3), 60)
    with pytest.raises(jobs.JobFailed, match="truncated"):
        sync(s)
    write_base_backup(s.backup_dir, "20261213T030000Z", seg(5))
    assert sync(s) == {
        "skipped": "offsite_target not configured",
        "target_configured": False,
        "ignored_short_segments": [f"{seg(3)} (20 bytes)"],
    }


@pytest.fixture
def wal_runs_cleanup(owner_engine):
    """Tests that record real `wal_offsite_sync` runs (committed): start and end empty."""

    def clean():
        with owner_engine.begin() as conn:
            conn.execute(text("delete from ops_job_runs where job = 'wal_offsite_sync'"))

    clean()
    yield
    clean()


def test_ops_status_wal_staleness_comes_from_the_recorded_runs(
    client_as, app_engine, settings, tmp_path, wal_runs_cleanup
):
    """The api has no offsite target setting (in deployment only the worker has it): the
    24 h staleness is decided by what the worker's recorded runs say (R40)."""
    admin = client_as("admin")  # the status is read at NOW
    assert admin.app.state.settings.offsite_target is None
    spec = JOB_SCHEDULE["wal_offsite_sync"]
    _, _, with_target = wal_settings(tmp_path, settings)
    without_target = with_target.model_copy(update={"offsite_target": None})

    def stale() -> bool:
        jobs_by_name = {j["name"]: j for j in admin.get("/api/ops/status").json()["jobs"]}
        return jobs_by_name["wal_offsite_sync"]["stale"]

    def worker_run(s, at: datetime) -> bool:
        c = FixedClock(at)
        return run_job(
            app_engine,
            c,
            "wal_offsite_sync",
            lambda: jobs.job_wal_offsite_sync(s, c),
            idle=spec.idle,
            heartbeat=spec.heartbeat,
        )

    # with a target, a worker that stopped 25 h ago: stale
    assert worker_run(with_target, NOW - timedelta(hours=25)) is True
    assert [r.detail["target_configured"] for r in rows(app_engine, "wal_offsite_sync")] == [True]
    assert stale() is True
    # a quiet day with a target, the worker running every 30 minutes: the heartbeat keeps it fresh
    at = NOW - timedelta(hours=25)
    while at <= NOW:
        assert worker_run(with_target, at) is True
        at += timedelta(minutes=30)
    assert len(rows(app_engine, "wal_offsite_sync")) == 3  # -25 h, -13 h, -1 h
    assert stale() is False
    # a failure whose detail does not say (e.g. no recipient) keeps the last known answer
    broken = with_target.model_copy(update={"backup_recipient": None})
    assert worker_run(broken, NOW - timedelta(minutes=30)) is False
    assert stale() is False

    # without a target: never stale by age, however old the last run
    with app_engine.begin() as conn:
        conn.execute(text("delete from ops_job_runs where job = 'wal_offsite_sync'"))
    assert worker_run(without_target, NOW - timedelta(days=5)) is True
    assert [r.detail["target_configured"] for r in rows(app_engine, "wal_offsite_sync")] == [False]
    assert stale() is False
    # a target configured later: the next recorded run says so
    assert worker_run(with_target, NOW - timedelta(hours=26)) is True  # heartbeat due
    assert stale() is True


def test_quiet_day_records_a_run_every_12_hours(app_engine, job_runs_cleanup):
    """With the heartbeat, idle runs are still recorded every 12 h, so a shop that makes no
    WAL all day never goes stale (24 h with a target); without one nothing idle is recorded."""
    spec = JOB_SCHEDULE["wal_offsite_sync"]
    nothing = {"uploaded": 0, "already_offsite": 3, "skipped": 0}
    clock = FixedClock(NOW)
    heartbeat = spec.heartbeat

    def run(job: str, beat):
        return run_job(app_engine, clock, job, lambda: nothing, idle=spec.idle, heartbeat=beat)

    for _ in range(12 * 48):  # two quiet days, a run every 5 minutes
        assert run("test_quiet_target", heartbeat) is True
        assert run("test_quiet_none", None) is True
        last = max(r.started_at for r in rows(app_engine, "test_quiet_target"))
        assert clock.now() - last <= heartbeat < spec.offsite_stale_after
        clock.advance(timedelta(minutes=5))
    assert len(rows(app_engine, "test_quiet_target")) == 4  # 0 h, 12 h, 24 h, 36 h
    assert rows(app_engine, "test_quiet_none") == []

    # the first success after a failure is still recorded at once, heartbeat or not
    def boom() -> dict:
        raise RuntimeError("offsite unreachable")

    assert run_job(app_engine, clock, "test_quiet_target", boom, idle=spec.idle) is False
    clock.advance(timedelta(minutes=5))
    assert run("test_quiet_target", heartbeat) is True
    assert [
        r.ok for r in sorted(rows(app_engine, "test_quiet_target"), key=lambda r: r.started_at)
    ][-2:] == [False, True]


def test_worker_passes_the_heartbeat_with_or_without_an_offsite_target(
    settings, clock, monkeypatch
):
    """Also without a target: after a target is removed, a recorded run soon says so (R40)."""
    calls = []
    monkeypatch.setattr(
        worker, "run_job", lambda engine, c, name, fn, **kw: calls.append((name, kw)) or True
    )
    for target, expected in ((None, timedelta(hours=12)), ("file:///tmp/o", timedelta(hours=12))):
        s = settings.model_copy(update={"offsite_target": target})
        scheduler = worker.build_scheduler(s, clock, timezone="UTC")
        jobs_by_id = {j.id: j for j in scheduler.get_jobs()}
        jobs_by_id["wal_offsite_sync"].func()
        assert calls[-1][0] == "wal_offsite_sync"
        assert calls[-1][1]["heartbeat"] == expected
