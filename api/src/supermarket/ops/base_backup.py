"""Physical base backups (`pg_basebackup`) and WAL archive cleanup.

A base backup is streamed as a gzipped tar straight into age encryption, the same way
`create_backup` streams `pg_dump`. While it streams, the tar's `backup_label` is read so
the WAL segment the backup starts in lands in a small companion manifest: cleanup then
never needs to decrypt an old base backup, and never deletes WAL a kept one needs.
"""

import hashlib
import io
import json
import subprocess
import tarfile
import tempfile
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

import pyrage

from supermarket.core.settings import Settings
from supermarket.ops.backup import (
    _fsync_dir,
    _write_private,
    encrypt_process_output,
    libpq_args,
    pg_tool,
)
from supermarket.ops.retention import (
    BASE_BACKUPS_KEPT,
    BASE_NAME_RE,
    MANIFEST_SUFFIX,
    WAL_SEGMENT_RE,
    parse_start_wal_file,
    select_base_for_deletion,
    wal_files_to_delete,
)
from supermarket.ops.targets import BackupTarget, LocalDirectoryTarget, target_from_url

# `backup_label` is the first member pg_basebackup writes; a megabyte of the decompressed
# stream is far more than needed to reach it.
_CAPTURE_LIMIT = 1024 * 1024


def base_backup_name(now: datetime) -> str:
    return f"base-{now.astimezone(UTC):%Y%m%dT%H%M%SZ}.tar.gz.age"


class LabelCapture:
    """Wraps the gzipped tar stream: every byte passes through unchanged while the start
    of the decompressed stream is kept, so `backup_label` can be read afterwards."""

    def __init__(self, source: IO[bytes]) -> None:
        self._source = source
        self._gunzip = zlib.decompressobj(wbits=31)
        self._head = bytearray()
        self._done = False

    def read(self, size: int = -1) -> bytes:
        chunk = self._source.read(size)
        if chunk and not self._done:
            try:
                self._head += self._gunzip.decompress(chunk, _CAPTURE_LIMIT - len(self._head))
            except zlib.error:
                self._done = True  # not gzip: start_wal_file() will report it
            if len(self._head) >= _CAPTURE_LIMIT or self._gunzip.eof:
                self._done = True
        return chunk

    def start_wal_file(self) -> str:
        label: bytes | None = None
        try:
            with tarfile.open(fileobj=io.BytesIO(bytes(self._head)), mode="r|") as tar:
                for member in tar:
                    if member.name.removeprefix("./") == "backup_label":
                        extracted = tar.extractfile(member)
                        if extracted is not None:
                            label = extracted.read()
                        break
        except tarfile.TarError:
            pass  # a truncated capture: whatever was found before it is all there is
        if label is None:
            raise ValueError("backup_label not found in the base backup")
        return parse_start_wal_file(label.decode("utf-8", "replace"))


def cleanup_wal(wal_dir: Path, oldest_start_file: str | None) -> list[str]:
    """Delete archived WAL no kept base backup needs; return the names deleted.

    This is the `pg_archivecleanup` rule implemented directly (see `wal_files_to_delete`):
    the tool works on a directory, which a containerised wrapper cannot see, and the rule
    is a name comparison. With no kept base backup (`None`) nothing is deleted. Symbolic
    links and subdirectories are left alone.
    """
    if oldest_start_file is None or not WAL_SEGMENT_RE.fullmatch(oldest_start_file):
        return []
    if not wal_dir.is_dir():
        return []
    regular = [p.name for p in wal_dir.iterdir() if p.is_file() and not p.is_symlink()]
    deleted = wal_files_to_delete(regular, oldest_start_file)
    for name in deleted:
        (wal_dir / name).unlink(missing_ok=True)
    return deleted


@dataclass(frozen=True)
class BaseBackupResult:
    path: Path
    manifest_path: Path
    manifest: dict[str, Any]


def create_base_backup(settings: Settings, *, now: datetime) -> BaseBackupResult:
    if not settings.backup_recipient:
        raise RuntimeError("backup_recipient not configured")
    recipient = pyrage.x25519.Recipient.from_str(settings.backup_recipient)
    name = base_backup_name(now)
    backup_dir = settings.backup_dir
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = backup_dir / name
    url, env = libpq_args(settings.owner_url)
    capture: LabelCapture | None = None

    def tee(stdout: IO[bytes]) -> LabelCapture:
        nonlocal capture
        capture = LabelCapture(stdout)
        return capture

    with tempfile.TemporaryFile() as stderr:
        proc = subprocess.Popen(
            [
                pg_tool(settings, "pg_basebackup"),
                f"--dbname={url}",
                "-D",
                "-",
                "-Ft",
                "-X",
                "none",
                "-z",
                "--checkpoint=fast",
            ],
            stdout=subprocess.PIPE,
            stderr=stderr,
            env=env,
        )
        encrypt_process_output(proc, path, recipient, stderr, what="pg_basebackup", reader=tee)
    try:
        assert capture is not None
        start_file = capture.start_wal_file()
    except BaseException:
        path.unlink(missing_ok=True)  # a base backup we cannot place in the WAL is unusable
        raise
    manifest = {
        "created_at": now.astimezone(UTC).isoformat(),
        "start_wal_file": start_file,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }
    manifest_path = path.with_name(name + MANIFEST_SUFFIX)
    _write_private(manifest_path, json.dumps(manifest, indent=2, sort_keys=True).encode())
    _fsync_dir(backup_dir)
    return BaseBackupResult(path=path, manifest_path=manifest_path, manifest=manifest)


def _prune_base_backups(target: BackupTarget, protect: str) -> list[str]:
    # `protect` is the backup just written: never pruned, whatever the clock says.
    pruned = [
        n for n in select_base_for_deletion(target.list(), keep=BASE_BACKUPS_KEPT) if n != protect
    ]
    for name in pruned:
        target.delete(name)
        target.delete(name + MANIFEST_SUFFIX)
    return pruned


def _manifest_start_file(backup_dir: Path, name: str) -> str | None:
    """The `start_wal_file` in base backup `name`'s manifest, or None if it can't be read."""
    try:
        manifest = json.loads((backup_dir / (name + MANIFEST_SUFFIX)).read_text())
        start = manifest["start_wal_file"]
    except OSError, ValueError, KeyError, TypeError:
        return None
    if not isinstance(start, str) or not WAL_SEGMENT_RE.fullmatch(start):
        return None
    return start


def _local_base_names(backup_dir: Path) -> list[str]:
    """Local base backup names, oldest first (the timestamp in the name is fixed-width)."""
    return sorted(n for n in LocalDirectoryTarget(backup_dir).list() if BASE_NAME_RE.fullmatch(n))


def _oldest_kept_start_file(backup_dir: Path) -> str | None:
    """The earliest WAL file any kept local base backup needs, or None if it can't be told
    for even one of them (a missing or unreadable manifest must stop cleanup, not skew it)."""
    starts: list[str] = []
    for name in _local_base_names(backup_dir):
        start = _manifest_start_file(backup_dir, name)
        if start is None:
            return None
        starts.append(start)
    return min(starts) if starts else None


def newest_base_start_file(backup_dir: Path) -> str | None:
    """The start WAL file of the newest local base backup whose manifest can be read, or None
    if there is none. An unreadable newest manifest falls back to an older one: an older
    start file is earlier, so less of the archive counts as no longer needed."""
    for name in reversed(_local_base_names(backup_dir)):
        start = _manifest_start_file(backup_dir, name)
        if start is not None:
            return start
    return None


def run_base_backup(settings: Settings, *, now: datetime) -> dict[str, Any]:
    """Take a base backup, copy it offsite, keep the newest four, clean the WAL archive.

    Pruning and WAL cleanup run only after everything else succeeded.
    """
    result = create_base_backup(settings, now=now)
    offsite = (
        target_from_url(settings.offsite_target, s3_endpoint_url=settings.s3_endpoint_url)
        if settings.offsite_target
        else None
    )
    if offsite is not None:
        offsite.put(result.path, result.path.name)
        offsite.put(result.manifest_path, result.manifest_path.name)
    pruned = _prune_base_backups(LocalDirectoryTarget(settings.backup_dir), result.path.name)
    if offsite is not None:
        _prune_base_backups(offsite, result.path.name)
    deleted = cleanup_wal(settings.wal_archive_dir, _oldest_kept_start_file(settings.backup_dir))
    return {
        "file": result.path.name,
        "start_wal_file": result.manifest["start_wal_file"],
        "pruned": pruned,
        "wal_deleted": len(deleted),
    }
