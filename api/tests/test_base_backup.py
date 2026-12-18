import gzip
import io
import json
import os
import stat
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyrage
import pytest

from supermarket.core.settings import Settings
from supermarket.ops import base_backup as bb
from supermarket.ops import jobs
from supermarket.ops.retention import (
    BASE_BACKUPS_KEPT,
    parse_start_wal_file,
    select_base_for_deletion,
    wal_files_to_delete,
)
from supermarket.ops.targets import LocalDirectoryTarget, check_name

LABEL = (
    "START WAL LOCATION: 0/DE000028 (file {file})\n"
    "CHECKPOINT LOCATION: 0/DE000080\nBACKUP METHOD: streamed\nBACKUP FROM: primary\n"
    "START TIME: 2026-12-18 21:59:12 UTC\nLABEL: pg_basebackup base backup\n"
    "START TIMELINE: 1\n"
)


def seg(n: int, tli: int = 1) -> str:
    return f"{tli:08X}{0:08X}{n:08X}"


def fake_base_tar(start_file: str, *, padding: int = 0) -> bytes:
    """A gzipped tar shaped like pg_basebackup's output: backup_label first."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        label = LABEL.format(file=start_file).encode()
        info = tarfile.TarInfo("backup_label")
        info.size = len(label)
        tar.addfile(info, io.BytesIO(label))
        data = os.urandom(padding)
        info = tarfile.TarInfo("base/1/1234")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return gzip.compress(raw.getvalue())


# ---- pure rules -------------------------------------------------------------------------


def test_parse_start_wal_file():
    assert parse_start_wal_file(LABEL.format(file=seg(3))) == seg(3)
    with pytest.raises(ValueError):
        parse_start_wal_file("CHECKPOINT LOCATION: 0/1\n")
    with pytest.raises(ValueError):
        parse_start_wal_file("START WAL LOCATION: 0/1 (file ../../etc/passwd)\n")


def test_select_base_for_deletion_keeps_newest_four():
    names = [f"base-2026120{d}T030000Z.tar.gz.age" for d in range(1, 8)]
    names += ["supermarket-20261201T000000Z.dump.age", "base-junk.tar.gz.age", "x.partial"]
    assert select_base_for_deletion(names, keep=BASE_BACKUPS_KEPT) == names[:3]
    assert select_base_for_deletion(names[:2], keep=4) == []
    assert select_base_for_deletion(names, keep=0) == names[:6]  # never reaches the newest
    assert BASE_BACKUPS_KEPT == 4


def test_wal_files_to_delete_follows_the_pg_archivecleanup_rule():
    names = [
        seg(1),
        seg(2),
        seg(3),
        seg(4),
        seg(5) + ".partial",  # unfinished: never touched
        seg(1) + ".partial",
        f"{seg(2)}.00000028.backup",  # backup history of an old base backup: deleted with it
        f"{seg(3)}.00000028.backup",  # the oldest kept base backup's own label: kept
        "00000002.history",  # timeline history: kept
        "README",
        "tmp-xyz",
        seg(1).lower(),
    ]
    assert sorted(wal_files_to_delete(names, seg(3))) == sorted(
        [seg(1), seg(2), f"{seg(2)}.00000028.backup"]
    )
    assert wal_files_to_delete([], seg(3)) == []
    # a later timeline sorts after earlier ones, exactly as pg_archivecleanup compares
    assert wal_files_to_delete([seg(9, 1), seg(1, 2)], seg(1, 2)) == [seg(9, 1)]


def test_wal_cleanup_with_no_kept_base_backup_deletes_nothing(tmp_path):
    (tmp_path / seg(1)).write_bytes(b"x")
    assert bb.cleanup_wal(tmp_path, None) == []
    assert (tmp_path / seg(1)).exists()


def test_cleanup_wal_deletes_only_older_segments_in_a_directory(tmp_path):
    for n in range(1, 6):
        (tmp_path / seg(n)).write_bytes(b"x")
    (tmp_path / (seg(2) + ".partial")).write_bytes(b"x")
    (tmp_path / "00000002.history").write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    assert sorted(bb.cleanup_wal(tmp_path, seg(4))) == [seg(1), seg(2), seg(3)]
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
        [seg(4), seg(5), seg(2) + ".partial", "00000002.history", "sub"]
    )


def test_cleanup_wal_does_not_follow_symlinks(tmp_path):
    outside = tmp_path / "outside"
    outside.write_bytes(b"precious")
    wal = tmp_path / "wal"
    wal.mkdir()
    (wal / seg(1)).symlink_to(outside)
    assert bb.cleanup_wal(wal, seg(5)) == []
    assert outside.read_bytes() == b"precious"


def test_check_name_accepts_base_and_wal_names_only():
    ok = [
        "base-20261218T030000Z.tar.gz.age",
        "base-20261218T030000Z.tar.gz.age.manifest.json",
        f"wal/{seg(3)}.age",
        f"wal/{seg(3)}.00000028.backup.age",
        "wal/00000002.history.age",
    ]
    for name in ok:
        assert check_name(name) == name
    for bad in [
        "wal/../x.age",
        "wal/" + seg(3),
        "wal/x/" + seg(3) + ".age",
        "/wal/" + seg(3) + ".age",
        f"wal/{seg(3)}.age.partial",
        "base-1.tar.gz.age",
        "../base-20261218T030000Z.tar.gz.age",
        "wal//" + seg(3) + ".age",
    ]:
        with pytest.raises(ValueError):
            check_name(bad)


# ---- label capture ---------------------------------------------------------------------


def test_label_reader_extracts_label_and_passes_every_byte_through():
    data = fake_base_tar(seg(7), padding=300_000)
    reader = bb.LabelCapture(io.BytesIO(data))
    out = b""
    while chunk := reader.read(8192):
        out += chunk
    assert out == data
    assert reader.start_wal_file() == seg(7)


def test_label_reader_fails_when_there_is_no_backup_label():
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        info = tarfile.TarInfo("PG_VERSION")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"18"))
    reader = bb.LabelCapture(io.BytesIO(gzip.compress(raw.getvalue())))
    while reader.read(4096):
        pass
    with pytest.raises(ValueError, match="backup_label"):
        reader.start_wal_file()


# ---- the job, with a fake pg_basebackup -------------------------------------------------


@pytest.fixture
def base_env(tmp_path, settings):
    identity = pyrage.x25519.Identity.generate()
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    tarfile_path = tmp_path / "next.tar.gz"
    argv_log = tmp_path / "argv.txt"
    script = fake_bin / "pg_basebackup"
    script.write_text(
        f'#!/usr/bin/env bash\nprintf "%s\\n" "$@" > {argv_log}\n'
        f'printf "%s" "${{PGPASSWORD-}}" > {argv_log}.pw\ncat {tarfile_path}\n'
    )
    script.chmod(0o755)
    wal = tmp_path / "wal"
    wal.mkdir()
    s = settings.model_copy(
        update={
            "pg_bin_dir": fake_bin,
            "backup_dir": tmp_path / "backups",
            "wal_archive_dir": wal,
            "offsite_target": f"file://{tmp_path / 'offsite'}",
            "backup_recipient": str(identity.to_public()),
            "owner_database_url": "postgresql+psycopg://sm_owner:s3cret-pw@127.0.0.1:1/db",
        }
    )

    class Env:
        pass

    env = Env()
    env.settings, env.identity, env.tmp = s, identity, tmp_path
    env.wal, env.tarfile, env.argv, env.offsite = wal, tarfile_path, argv_log, tmp_path / "offsite"
    return env


def run_base(env, when: datetime, start: int) -> dict:
    env.tarfile.write_bytes(fake_base_tar(seg(start), padding=1000))
    return jobs.job_base_backup(env.settings, FixedClockAt(when))


class FixedClockAt:
    def __init__(self, at):
        self.at = at

    def now(self):
        return self.at


T0 = datetime(2026, 12, 6, 3, 0, tzinfo=UTC)  # a Sunday


def test_base_backup_is_encrypted_recorded_offsite_and_private(base_env):
    for n in range(1, 8):
        (base_env.wal / seg(n)).write_bytes(b"w")
    detail = run_base(base_env, T0, 3)
    name = "base-20261206T030000Z.tar.gz.age"
    assert detail["file"] == name and detail["start_wal_file"] == seg(3)
    path = base_env.settings.backup_dir / name
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    plain = pyrage.decrypt(path.read_bytes(), [base_env.identity])
    assert tarfile.open(fileobj=io.BytesIO(plain), mode="r:gz").getnames()[0] == "backup_label"
    manifest = json.loads((path.parent / (name + ".manifest.json")).read_text())
    assert manifest["start_wal_file"] == seg(3)
    assert manifest["sha256"] and manifest["created_at"].startswith("2026-12-06T03:00:00")
    assert stat.S_IMODE((path.parent / (name + ".manifest.json")).stat().st_mode) == 0o600
    assert sorted(LocalDirectoryTarget(base_env.offsite).list()) == [name, name + ".manifest.json"]
    assert not list(base_env.settings.backup_dir.glob("*.partial"))
    # a single kept base backup: WAL older than its start is deleted, the rest is kept
    assert sorted(p.name for p in base_env.wal.iterdir()) == [seg(n) for n in range(3, 8)]


def test_base_backup_command_has_no_password_in_argv(base_env):
    run_base(base_env, T0, 1)
    argv = base_env.argv.read_text().split("\n")
    for flag in ("-D", "-", "-Ft", "-X", "none", "-z"):
        assert flag in argv
    assert "s3cret-pw" not in " ".join(argv)
    assert (Path(str(base_env.argv) + ".pw")).read_text() == "s3cret-pw"


def test_base_backup_keeps_four_and_cleans_wal_to_the_oldest_kept(base_env):
    for n in range(1, 30):
        (base_env.wal / seg(n)).write_bytes(b"w")
    (base_env.wal / (seg(20) + ".partial")).write_bytes(b"p")
    starts = [2, 5, 9, 12, 15, 18]
    for i, start in enumerate(starts):
        detail = run_base(base_env, T0 + timedelta(days=7 * i), start)
    kept = sorted(n for n in os.listdir(base_env.settings.backup_dir) if n.startswith("base-"))
    assert [k for k in kept if k.endswith(".age")] == [
        f"base-{(T0 + timedelta(days=7 * i)):%Y%m%dT%H%M%SZ}.tar.gz.age" for i in (2, 3, 4, 5)
    ]
    assert len(kept) == 8  # four backups + four manifests
    assert len(LocalDirectoryTarget(base_env.offsite).list()) == 8
    assert detail["start_wal_file"] == seg(18)
    # oldest kept base backup starts at segment 9: nothing older may remain, nothing newer lost
    remaining = sorted(p.name for p in base_env.wal.iterdir())
    assert remaining == sorted([seg(n) for n in range(9, 30)] + [seg(20) + ".partial"])


def test_new_base_backup_survives_a_clock_jump_backwards(base_env):
    for i in range(4):
        run_base(base_env, T0 + timedelta(days=7 * i), 2 + i)
    # the clock is now far in the past: the new backup sorts oldest but must be kept
    old = T0 - timedelta(days=400)
    detail = run_base(base_env, old, 20)
    assert detail["file"] in os.listdir(base_env.settings.backup_dir)
    assert (base_env.settings.backup_dir / (detail["file"] + ".manifest.json")).exists()
    assert detail["file"] in LocalDirectoryTarget(base_env.offsite).list()


def test_wal_is_not_cleaned_when_a_kept_base_backup_has_no_usable_manifest(base_env):
    for n in range(1, 10):
        (base_env.wal / seg(n)).write_bytes(b"w")
    run_base(base_env, T0, 8)
    first_manifest = next(base_env.settings.backup_dir.glob("base-*.manifest.json"))
    first_manifest.write_text("not json")
    for n in range(1, 4):
        (base_env.wal / seg(n)).write_bytes(b"w")
    detail = run_base(base_env, T0 + timedelta(days=7), 9)
    assert detail["wal_deleted"] == 0
    assert (base_env.wal / seg(1)).exists()


def test_failed_base_backup_leaves_nothing_and_deletes_no_wal(base_env):
    for n in range(1, 5):
        (base_env.wal / seg(n)).write_bytes(b"w")
    (base_env.settings.pg_bin_dir / "pg_basebackup").write_text(
        "#!/usr/bin/env bash\necho 'boom: no pg_hba entry' >&2\nexit 1\n"
    )
    with pytest.raises(RuntimeError, match="pg_basebackup failed .*boom"):
        jobs.job_base_backup(base_env.settings, FixedClockAt(T0))
    assert not list(base_env.settings.backup_dir.glob("base-*"))
    assert len(list(base_env.wal.iterdir())) == 4


def test_base_backup_without_backup_label_is_rejected_and_removed(base_env):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        info = tarfile.TarInfo("PG_VERSION")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"18"))
    base_env.tarfile.write_bytes(gzip.compress(raw.getvalue()))
    (base_env.wal / seg(1)).write_bytes(b"w")
    with pytest.raises(ValueError, match="backup_label"):
        jobs.job_base_backup(base_env.settings, FixedClockAt(T0))
    assert not list(base_env.settings.backup_dir.glob("base-*"))
    assert (base_env.wal / seg(1)).exists()


def test_base_backup_requires_recipient(base_env):
    s = base_env.settings.model_copy(update={"backup_recipient": None})
    with pytest.raises(RuntimeError, match="backup_recipient"):
        jobs.job_base_backup(s, FixedClockAt(T0))


@pytest.mark.slow
def test_real_pg_basebackup_when_replication_is_permitted(tmp_path, settings):
    """Against the dev database; skipped where pg_hba does not allow replication connections
    (the docker-published dev port arrives from the bridge address, which the default
    pg_hba.conf only trusts for ordinary connections)."""
    identity = pyrage.x25519.Identity.generate()
    s: Settings = settings.model_copy(
        update={
            "backup_dir": tmp_path / "b",
            "wal_archive_dir": tmp_path / "w",
            "offsite_target": None,
            "backup_recipient": str(identity.to_public()),
        }
    )
    (tmp_path / "w").mkdir()
    try:
        detail = jobs.job_base_backup(s, FixedClockAt(T0))
    except RuntimeError as exc:
        if "no pg_hba.conf entry for replication" in str(exc):
            pytest.skip("replication connections are not permitted by the dev database")
        raise
    plain = pyrage.decrypt((s.backup_dir / detail["file"]).read_bytes(), [identity])
    names = tarfile.open(fileobj=io.BytesIO(plain), mode="r:gz").getnames()
    assert "backup_label" in names and "PG_VERSION" in names
    assert len(detail["start_wal_file"]) == 24
