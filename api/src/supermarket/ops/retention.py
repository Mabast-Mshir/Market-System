"""Backup retention: which backup files to delete. Pure: names in, names out."""

import re
from datetime import UTC, datetime

# Dump names only. Manifests (`<name>.manifest.json`) and partial files do not match.
BACKUP_NAME_RE = re.compile(r"supermarket-(\d{8}T\d{6}Z)\.dump\.age")
MANIFEST_SUFFIX = ".manifest.json"


def backup_timestamp(name: str) -> datetime | None:
    """The UTC time encoded in a backup name, or None if it is not a backup name."""
    match = BACKUP_NAME_RE.fullmatch(name)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def select_for_deletion(names: list[str], *, keep_daily: int, keep_weekly: int) -> list[str]:
    """Return the backup names to delete.

    Kept: the newest ``keep_daily`` backups, plus the newest backup of each of the newest
    ``keep_weekly`` ISO weeks. The very newest backup is always kept, even with
    ``keep_daily=0``, so retention can never delete the last good copy. Names that are not
    backup names are ignored (never returned). The result is oldest first.
    """
    dated = sorted(
        ((ts, name) for name in set(names) if (ts := backup_timestamp(name)) is not None),
        reverse=True,
    )  # newest first
    keep: set[str] = {name for _, name in dated[: max(keep_daily, 1)]}
    seen_weeks: list[tuple[int, int]] = []
    for ts, name in dated:
        iso = ts.isocalendar()
        week = (iso.year, iso.week)
        if week in seen_weeks:
            continue  # not the newest backup of this week
        seen_weeks.append(week)
        if len(seen_weeks) <= keep_weekly:
            keep.add(name)
    return [name for _, name in reversed(dated) if name not in keep]


# ---- base backups and the WAL archive ---------------------------------------------------

BASE_NAME_RE = re.compile(r"base-(\d{8}T\d{6}Z)\.tar\.gz\.age")
BASE_BACKUPS_KEPT = 4

# A finished WAL segment: timeline, log id and segment, 8 hex digits each (upper case).
WAL_SEGMENT_RE = re.compile(r"[0-9A-F]{24}")
# The history file pg_basebackup leaves next to the segment its backup started in.
WAL_BACKUP_LABEL_RE = re.compile(r"([0-9A-F]{24})\.[0-9A-F]{8}\.backup")
WAL_HISTORY_RE = re.compile(r"[0-9A-F]{8}\.history")
_START_WAL_RE = re.compile(r"^START WAL LOCATION: \S+ \(file ([0-9A-F]{24})\)$", re.MULTILINE)


def parse_start_wal_file(backup_label: str) -> str:
    """The WAL segment file name a base backup starts in, from its `backup_label` text."""
    match = _START_WAL_RE.search(backup_label)
    if match is None:
        raise ValueError("backup_label has no valid START WAL LOCATION line")
    return match.group(1)


def select_base_for_deletion(names: list[str], *, keep: int) -> list[str]:
    """Base backup names to delete: all but the newest ``keep``. Oldest first.

    Other names are ignored. Newest is by the UTC timestamp in the name.
    """
    bases = sorted(n for n in set(names) if BASE_NAME_RE.fullmatch(n))  # fixed-width timestamp
    return bases[: max(len(bases) - max(keep, 1), 0)]


def wal_segment_precedes(segment: str, start_file: str) -> bool:
    """Whether WAL segment `segment` comes before `start_file`, so a base backup starting in
    `start_file` does not need it. Full 24-character names are compared, timeline first
    (the rule `wal_files_to_delete`, and so WAL cleanup, uses)."""
    return segment < start_file


def wal_files_to_delete(names: list[str], oldest_start_file: str) -> list[str]:
    """WAL archive file names no kept base backup needs: the `pg_archivecleanup` rule.

    Segments (and base backup history files) that sort before ``oldest_start_file`` are
    deletable. `.partial`, `.history` and any other name are never returned.
    """
    deletable = []
    for name in sorted(set(names)):
        label = WAL_BACKUP_LABEL_RE.fullmatch(name)
        segment = name if WAL_SEGMENT_RE.fullmatch(name) else label.group(1) if label else None
        if segment is not None and wal_segment_precedes(segment, oldest_start_file):
            deletable.append(name)
    return deletable
