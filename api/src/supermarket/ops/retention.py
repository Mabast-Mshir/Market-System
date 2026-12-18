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
