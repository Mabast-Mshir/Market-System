import hashlib
import json
import os
import secrets
import stat
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyrage
import pytest
from alembic import command
from alembic.config import Config
from conftest import ADMIN_URL, API_DIR, PG_BIN_DIR
from factories import make_product, make_store, system_ctx
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from supermarket.cli import app
from supermarket.core.clock import FixedClock
from supermarket.core.settings import Settings
from supermarket.ops import backup as backup_mod
from supermarket.ops import restore_check as restore_mod
from supermarket.ops.backup import create_backup, run_backup
from supermarket.ops.restore_check import latest_backup, run_restore_check
from supermarket.stock import service as stock_service
from supermarket.stock.rules import MovementType

pytestmark = pytest.mark.slow

NAME_CANARY = "Zanzibar-Canary-Tomato-4711"
NOW = datetime(2026, 12, 18, 2, 30, tzinfo=UTC)
CLOCK = FixedClock(NOW)


def leftover_scratch_databases() -> list[str]:
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            return list(
                conn.execute(
                    text(
                        "select datname from pg_database "
                        "where datname like 'sm\\_restore\\_check\\_%'"
                    )
                ).scalars()
            )
    finally:
        admin.dispose()


@pytest.fixture
def scratch_database(tmp_path):
    """A fresh migrated database with one store, product, +5 movement and balance (committed)."""
    name = f"sm_bk_{secrets.token_hex(4)}"
    admin_url = make_url(ADMIN_URL)
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}" OWNER sm_owner'))
    owner_url = admin_url.set(username="sm_owner", database=name).render_as_string(False)
    app_url = admin_url.set(username="sm_app", database=name).render_as_string(False)
    before = set(leftover_scratch_databases())
    try:
        cfg = Config(str(API_DIR / "alembic.ini"))
        cfg.attributes["url"] = owner_url
        command.upgrade(cfg, "head")
        engine = create_engine(owner_url)
        with Session(engine) as session:
            store = make_store(session, CLOCK)
            product = make_product(session, CLOCK, store, name={"en": NAME_CANARY})
            ctx = system_ctx(session, CLOCK, store.id)
            stock_service.record_movement(
                ctx,
                product_id=product.id,
                movement_type=MovementType.COUNT_CORRECTION,
                quantity_delta=5,
                reason="seed",
            )
            session.commit()
        engine.dispose()

        identity = pyrage.x25519.Identity.generate()
        identity_file = tmp_path / "identity.txt"
        identity_file.write_text(str(identity))
        backup_dir = tmp_path / "backups"
        settings = Settings(
            database_url=app_url,
            owner_database_url=owner_url,
            cookie_secure=False,
            pg_bin_dir=PG_BIN_DIR,
            backup_dir=backup_dir,
            backup_recipient=str(identity.to_public()),
            backup_identity_file=identity_file,
        )
        yield settings
        assert set(leftover_scratch_databases()) <= before, "scratch restore database leaked"
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def count(settings: Settings, sql: str) -> int:
    engine = create_engine(settings.owner_database_url)
    try:
        with engine.connect() as conn:
            return conn.execute(text(sql)).scalar_one()
    finally:
        engine.dispose()


def test_backup_is_encrypted(scratch_database):
    result = create_backup(scratch_database, now=NOW)
    data = result.path.read_bytes()
    assert result.path.name == "supermarket-20261218T023000Z.dump.age"
    assert NAME_CANARY.encode() not in data
    plaintext = pyrage.decrypt(
        data, [pyrage.x25519.Identity.from_str(scratch_database.backup_identity_file.read_text())]
    )
    assert plaintext.startswith(b"PGDMP")  # a pg_dump custom-format archive
    # Custom-format archives are compressed, so prove the plaintext really holds the name
    # (and that the encrypted file hiding it is therefore meaningful) by listing it with pg_restore.
    dumped = subprocess.run(
        [str(PG_BIN_DIR / "pg_restore"), "--data-only", "--file=-"],
        input=plaintext,
        capture_output=True,
        timeout=120,
        check=True,
    )
    assert NAME_CANARY.encode() in dumped.stdout
    assert not list(scratch_database.backup_dir.glob("*.partial"))


def test_manifest_contents_and_file_modes(scratch_database):
    s = scratch_database
    result = create_backup(s, now=NOW)
    m = result.manifest
    assert json.loads(result.manifest_path.read_text()) == m
    assert result.manifest_path.name == result.path.name + ".manifest.json"
    assert m["created_at"] == "2026-12-18T02:30:00+00:00"
    assert m["alembic_revision"] == str(
        create_engine(s.owner_database_url)
        .connect()
        .execute(text("select version_num from alembic_version"))
        .scalar_one()
    )
    assert m["sha256"] == hashlib.sha256(result.path.read_bytes()).hexdigest()
    assert m["ledger_mismatches"] == 0
    rc = m["row_counts"]
    assert rc["products"] == 1 and rc["stores"] == 1 and rc["stock_movements"] == 1
    assert rc["stock_balances"] == 1 and "alembic_version" in rc
    # Partitioned tables are counted through the parent; partition children are skipped.
    assert rc["audit_log"] == count(s, "select count(*) from audit_log")
    assert not any(k.startswith("audit_log_") for k in rc)
    for p in (result.path, result.manifest_path):
        assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_restore_check_passes_on_fresh_backup(scratch_database):
    result = create_backup(scratch_database, now=NOW)
    check = run_restore_check(scratch_database, result.path, result.manifest)
    assert check.problems == []
    assert check.ok and check.backup == result.path.name
    assert leftover_scratch_databases() == []


def test_restore_check_detects_count_mismatch(scratch_database):
    result = create_backup(scratch_database, now=NOW)
    manifest = json.loads(json.dumps(result.manifest))
    manifest["row_counts"]["products"] += 1
    check = run_restore_check(scratch_database, result.path, manifest)
    assert not check.ok
    assert len(check.problems) == 1 and "products" in check.problems[0]


def test_restore_check_detects_revision_and_ledger_mismatch(scratch_database):
    result = create_backup(scratch_database, now=NOW)
    manifest = json.loads(json.dumps(result.manifest))
    manifest["alembic_revision"] = "bogus"
    manifest["ledger_mismatches"] = 2
    check = run_restore_check(scratch_database, result.path, manifest)
    assert not check.ok
    assert any("revision" in p for p in check.problems)
    assert any("ledger" in p for p in check.problems)


def test_restore_check_detects_sha_mismatch_without_restoring(scratch_database, monkeypatch):
    result = create_backup(scratch_database, now=NOW)

    def boom(*a, **k):
        raise AssertionError("restore must not be attempted")

    monkeypatch.setattr(restore_mod, "_restore_into", boom)
    with result.path.open("ab") as f:
        f.write(b"tamper")
    check = run_restore_check(scratch_database, result.path, result.manifest)
    assert not check.ok and any("sha256" in p for p in check.problems)


def test_restore_check_reports_missing_identity(scratch_database):
    result = create_backup(scratch_database, now=NOW)
    for settings in (
        scratch_database.model_copy(update={"backup_identity_file": None}),
        scratch_database.model_copy(
            update={"backup_identity_file": scratch_database.backup_dir / "nope.txt"}
        ),
    ):
        check = run_restore_check(settings, result.path, result.manifest)
        assert not check.ok and check.problems
    assert leftover_scratch_databases() == []


def test_restore_check_reports_wrong_identity(scratch_database, tmp_path):
    result = create_backup(scratch_database, now=NOW)
    other = tmp_path / "other.txt"
    other.write_text(str(pyrage.x25519.Identity.generate()))
    settings = scratch_database.model_copy(update={"backup_identity_file": other})
    check = run_restore_check(settings, result.path, result.manifest)
    assert not check.ok and check.problems
    assert leftover_scratch_databases() == []


def test_restore_check_never_raises_for_missing_file(scratch_database, tmp_path):
    check = run_restore_check(scratch_database, tmp_path / "gone.dump.age", {"sha256": "x"})
    assert not check.ok and check.problems


def test_backup_without_recipient_fails(scratch_database):
    settings = scratch_database.model_copy(update={"backup_recipient": None})
    with pytest.raises(RuntimeError, match="backup_recipient not configured"):
        create_backup(settings, now=NOW)
    assert not list(settings.backup_dir.glob("*"))


def test_failed_pg_dump_removes_partial_and_raises(scratch_database, tmp_path):
    fake = tmp_path / "fakebin"
    fake.mkdir()
    tool = fake / "pg_dump"
    tool.write_text("#!/bin/sh\necho 'partial garbage'\necho 'boom: secret detail' >&2\nexit 3\n")
    tool.chmod(0o755)
    settings = scratch_database.model_copy(update={"pg_bin_dir": fake})
    with pytest.raises(RuntimeError, match="pg_dump failed"):
        create_backup(settings, now=NOW)
    assert list(settings.backup_dir.glob("*")) == []


def test_scratch_restore_database_is_dropped(scratch_database, monkeypatch):
    result = create_backup(scratch_database, now=NOW)
    assert run_restore_check(scratch_database, result.path, result.manifest).ok
    assert leftover_scratch_databases() == []

    # Even when the restore itself blows up, the scratch database is dropped.
    def boom(*a, **k):
        raise OSError("disk on fire")

    monkeypatch.setattr(restore_mod, "_restore_into", boom)
    check = run_restore_check(scratch_database, result.path, result.manifest)
    assert not check.ok and any("disk on fire" in p for p in check.problems)
    assert leftover_scratch_databases() == []


def test_the_scratch_database_is_dropped_under_an_open_session(scratch_database, monkeypatch):
    """A session of ours that is still there does not keep the scratch database."""
    result = create_backup(scratch_database, now=NOW)
    held = []
    compare = restore_mod._compare

    def compare_and_stay(settings, scratch, manifest):
        url = make_url(settings.owner_url).set(database=scratch)
        held.append(create_engine(url))
        held.append(held[0].connect())
        held[1].execute(text("select 1"))
        return compare(settings, scratch, manifest)

    monkeypatch.setattr(restore_mod, "_compare", compare_and_stay)
    try:
        check = run_restore_check(scratch_database, result.path, result.manifest)
        assert check.ok, check.problems
        assert leftover_scratch_databases() == []
    finally:
        held[1].invalidate()
        held[0].dispose()


def test_rows_committed_after_the_snapshot_are_not_in_the_backup(scratch_database, monkeypatch):
    s = scratch_database
    real_spawn = backup_mod._spawn_pg_dump

    def commit_then_dump(*args, **kwargs):
        # The snapshot has been exported; commit a new row on another connection, then dump.
        engine = create_engine(s.owner_database_url)
        with engine.begin() as conn:
            conn.execute(text("update stock_balances set quantity = quantity + 100"))
            conn.execute(
                text(
                    "insert into tax_classes (id, code, name) "
                    "select gen_random_uuid(), 'LATE', 'late'"
                )
            )
        engine.dispose()
        return real_spawn(*args, **kwargs)

    monkeypatch.setattr(backup_mod, "_spawn_pg_dump", commit_then_dump)
    result = create_backup(s, now=NOW)
    # Live data has moved on, but the backup is a consistent picture of the snapshot...
    assert count(s, "select count(*) from tax_classes where code = 'LATE'") == 1
    check = run_restore_check(s, result.path, result.manifest)
    assert check.problems == [], check.problems
    assert result.manifest["ledger_mismatches"] == 0
    # ...and a live database now disagrees with the manifest (proves the late row was excluded).
    assert result.manifest["row_counts"]["tax_classes"] == (
        count(s, "select count(*) from tax_classes") - 1
    )


def test_run_backup_offsite_and_retention(scratch_database, tmp_path):
    offsite = tmp_path / "offsite"
    s = scratch_database.model_copy(
        update={
            "offsite_target": f"file://{offsite}",
            "backup_keep_daily": 2,
            "backup_keep_weekly": 0,
        }
    )
    results = [run_backup(s, now=NOW + timedelta(days=d)) for d in range(3)]
    newest = results[-1].path.name
    local = sorted(p.name for p in s.backup_dir.iterdir())
    remote = sorted(p.name for p in offsite.iterdir())
    assert len([n for n in local if n.endswith(".dump.age")]) == 2
    assert newest in local and newest + ".manifest.json" in local
    assert results[0].path.name not in local
    assert results[0].path.name + ".manifest.json" not in local  # manifests follow their dump
    assert local == remote


def test_run_backup_offsite_failure_raises_and_keeps_local_backups(scratch_database, tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    s = scratch_database.model_copy(update={"offsite_target": f"file://{blocker}/sub"})
    with pytest.raises(OSError):
        run_backup(s, now=NOW)
    assert len(list(s.backup_dir.glob("*.dump.age"))) == 1


def test_latest_backup(scratch_database):
    s = scratch_database
    with pytest.raises(FileNotFoundError):
        latest_backup(s)
    create_backup(s, now=NOW)
    second = create_backup(s, now=NOW + timedelta(days=1))
    (s.backup_dir / "notes.txt").write_text("x")
    path, manifest = latest_backup(s)
    assert path == second.path and manifest == second.manifest


# ---- CLI --------------------------------------------------------------------------------


def cli_env(s: Settings) -> dict[str, str]:
    env = {
        "SUPERMARKET_DATABASE_URL": s.database_url,
        "SUPERMARKET_OWNER_DATABASE_URL": s.owner_database_url,
        "SUPERMARKET_BACKUP_DIR": str(s.backup_dir),
        "SUPERMARKET_PG_BIN_DIR": str(s.pg_bin_dir),
    }
    if s.backup_recipient:
        env["SUPERMARKET_BACKUP_RECIPIENT"] = s.backup_recipient
    if s.backup_identity_file:
        env["SUPERMARKET_BACKUP_IDENTITY_FILE"] = str(s.backup_identity_file)
    return env


def test_cli_backup_and_restore_check_round_trip(scratch_database):
    runner = CliRunner()
    env = cli_env(scratch_database)
    started = time.monotonic()
    r = runner.invoke(app, ["backup"], env=env)
    assert r.exit_code == 0, r.output
    r = runner.invoke(app, ["restore-check"], env=env)
    elapsed = time.monotonic() - started
    assert r.exit_code == 0, r.output
    print(f"\nbackup + restore-check round trip: {elapsed:.1f}s")
    assert list(scratch_database.backup_dir.glob("*.dump.age"))
    assert leftover_scratch_databases() == []


def test_cli_restore_check_file_option_and_failure_exit(scratch_database):
    s = scratch_database
    runner = CliRunner()
    env = cli_env(s)
    result = create_backup(s, now=NOW)
    r = runner.invoke(app, ["restore-check", "--file", str(result.path)], env=env)
    assert r.exit_code == 0, r.output
    manifest = json.loads(result.manifest_path.read_text())
    manifest["row_counts"]["products"] += 1
    result.manifest_path.write_text(json.dumps(manifest))
    r = runner.invoke(app, ["restore-check", "--file", str(result.path)], env=env)
    assert r.exit_code == 1
    assert "products" in r.output


def test_cli_backup_exits_nonzero_without_recipient(scratch_database):
    env = cli_env(scratch_database.model_copy(update={"backup_recipient": None}))
    r = CliRunner().invoke(app, ["backup"], env=env)
    assert r.exit_code != 0
    assert "backup_recipient not configured" in r.output


def test_cli_restore_check_without_backups_exits_nonzero(scratch_database):
    r = CliRunner().invoke(app, ["restore-check"], env=cli_env(scratch_database))
    assert r.exit_code == 1


def test_gen_backup_key(tmp_path):
    out = tmp_path / "key.txt"
    r = CliRunner().invoke(app, ["gen-backup-key", str(out)])
    assert r.exit_code == 0, r.output
    identity_text = out.read_text()
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    identity = pyrage.x25519.Identity.from_str(identity_text.strip().splitlines()[-1])
    assert str(identity.to_public()) in r.output
    assert "AGE-SECRET-KEY" not in r.output
    # Refuses to overwrite, leaving the original untouched.
    r = CliRunner().invoke(app, ["gen-backup-key", str(out)])
    assert r.exit_code != 0
    assert out.read_text() == identity_text
    assert "AGE-SECRET-KEY" not in r.output


def test_gen_backup_key_is_created_private_from_the_start(tmp_path, monkeypatch):
    seen = {}
    real_open = os.open

    def spy(path, flags, mode=0o777, *a, **k):
        if str(path).endswith("k.txt"):
            seen["flags"], seen["mode"] = flags, mode
        return real_open(path, flags, mode, *a, **k)

    monkeypatch.setattr(os, "open", spy)
    r = CliRunner().invoke(app, ["gen-backup-key", str(tmp_path / "k.txt")])
    assert r.exit_code == 0
    assert seen["flags"] & os.O_EXCL and seen["flags"] & os.O_CREAT and seen["mode"] == 0o600


def test_backup_cli_wrappers_do_not_put_passwords_on_command_lines():
    for tool in ("pg_dump", "pg_restore"):
        assert "-e PGPASSWORD" in (PG_BIN_DIR / tool).read_text()


# ---- fix round 1 ------------------------------------------------------------------------

SECRET_PASSWORDS = ["hunter2", "p@ss:w/rd%40 x", "a%b", "@:/?#"]


@pytest.mark.parametrize("password", SECRET_PASSWORDS)
def test_libpq_args_strips_the_password_from_the_url(password):
    from urllib.parse import quote

    from supermarket.ops.backup import libpq_args

    url = f"postgresql+psycopg://sm_owner:{quote(password, safe='')}@127.0.0.1:54329/sm"
    out_url, env = libpq_args(url, database="scratch")
    assert out_url == "postgresql://sm_owner@127.0.0.1:54329/scratch"
    assert env["PGPASSWORD"] == password
    for fragment in (password, quote(password, safe="")):
        assert fragment not in out_url


@pytest.mark.parametrize("password", SECRET_PASSWORDS)
def test_no_password_in_pg_dump_or_pg_restore_argv(scratch_database, monkeypatch, password):
    from urllib.parse import quote

    real_popen = subprocess.Popen
    captured: list[tuple[list[str], dict]] = []

    def spy(args, *a, **kw):
        captured.append((list(args), kw.get("env") or {}))
        return real_popen(args, *a, **kw)

    s = scratch_database
    result = create_backup(s, now=NOW)
    owner = make_url(s.owner_database_url)
    with_pw = owner.set(password=password).render_as_string(hide_password=False)
    settings = s.model_copy(update={"owner_database_url": with_pw})
    # Run only the child-process construction with a password-bearing URL; the real DB
    # connection ignores it (trust auth), so use the original URL for connections.
    monkeypatch.setattr(subprocess, "Popen", spy)
    backup_mod._spawn_pg_dump(settings, "00000003-00000002-1", tempfile_stub()).kill()
    with pytest.raises(Exception):  # noqa: B017 - scratch db does not exist; argv is what matters
        restore_mod._restore_into(
            settings, "no_such_db", result.path, restore_mod.load_identity(s.backup_identity_file)
        )
    assert {Path(a[0]).name for a, _ in captured} == {"pg_dump", "pg_restore"}
    for argv, env in captured:
        for element in argv:
            assert password not in element and quote(password, safe="") not in element
        assert env["PGPASSWORD"] == password


def tempfile_stub():
    import tempfile

    return tempfile.TemporaryFile()


def test_failure_output_does_not_contain_the_password(scratch_database):
    s = scratch_database
    owner = make_url(s.owner_database_url).set(password="s3cret-pw", database="nonexistent_db")
    settings = s.model_copy(
        update={"owner_database_url": owner.render_as_string(hide_password=False)}
    )
    with pytest.raises(Exception) as exc:
        create_backup(settings, now=NOW)
    assert "s3cret-pw" not in str(exc.value)
    r = CliRunner().invoke(app, ["backup"], env=cli_env(settings))
    assert r.exit_code == 1 and "s3cret-pw" not in r.output


def test_run_backup_never_prunes_the_backup_it_just_wrote(scratch_database, tmp_path):
    offsite = tmp_path / "offsite"
    s = scratch_database.model_copy(
        update={
            "offsite_target": f"file://{offsite}",
            "backup_keep_daily": 1,
            "backup_keep_weekly": 0,
        }
    )
    # Existing backups are NEWER than the clock of the run (clock jumped backwards).
    for day in (1, 2):
        run_backup(s, now=NOW + timedelta(days=day))
    result = run_backup(s, now=NOW)
    for root in (s.backup_dir, offsite):
        names = {p.name for p in root.iterdir()}
        assert result.path.name in names and result.manifest_path.name in names
    assert result.path.exists() and result.manifest_path.exists()


@pytest.mark.parametrize("manifest", [[], "x", None, 5, {}, {"sha256": 1}, {"created_at": ["x"]}])
def test_restore_check_never_raises_for_bad_manifests(scratch_database, manifest):
    result = create_backup(scratch_database, now=NOW)
    check = run_restore_check(scratch_database, result.path, manifest)
    assert not check.ok and check.problems
    assert leftover_scratch_databases() == []


def test_restore_check_is_not_blocked_by_a_leftover_scratch_database(scratch_database):
    result = create_backup(scratch_database, now=NOW)
    old_fixed_name = "sm_restore_check_2026_12_18t02_30_00_00_00"
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{old_fixed_name}" OWNER sm_owner'))
    try:
        for _ in range(2):
            assert run_restore_check(scratch_database, result.path, result.manifest).ok
        # The leftover is untouched by the checks.
        assert leftover_scratch_databases() == [old_fixed_name]
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{old_fixed_name}" WITH (FORCE)'))
        admin.dispose()


def test_scratch_name_is_unique_sanitised_and_short(scratch_database):
    names = {
        restore_mod._scratch_name({"created_at": "2026-12-18T02:30:00+00:00; DROP"}, Path("x"))
        for _ in range(5)
    }
    assert len(names) == 5
    for n in names:
        assert n.startswith("sm_restore_check_") and len(n) < 63
        assert all(c in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in n)
