"""Where backups are copied to: a local directory or an S3 bucket."""

import os
import re
import shutil
from pathlib import Path
from typing import Protocol
from urllib.parse import unquote, urlparse

import boto3

from supermarket.ops.retention import (
    BACKUP_NAME_RE,
    BASE_NAME_RE,
    MANIFEST_SUFFIX,
    WAL_BACKUP_LABEL_RE,
    WAL_HISTORY_RE,
    WAL_SEGMENT_RE,
)

WAL_PREFIX = "wal/"
_MANIFEST_RE = re.compile(
    f"(?:{BACKUP_NAME_RE.pattern}|{BASE_NAME_RE.pattern})" + re.escape(MANIFEST_SUFFIX)
)
# An encrypted WAL file: `wal/` plus the archive file name plus `.age`. Fixed character
# classes only, so no name can contain `/` (beyond the one prefix) or `..`.
_WAL_RE = re.compile(
    f"{re.escape(WAL_PREFIX)}(?:{WAL_SEGMENT_RE.pattern}|{WAL_BACKUP_LABEL_RE.pattern}"
    f"|{WAL_HISTORY_RE.pattern})\\.age"
)


def is_target_name(name: str) -> bool:
    return bool(
        BACKUP_NAME_RE.fullmatch(name)
        or BASE_NAME_RE.fullmatch(name)
        or _MANIFEST_RE.fullmatch(name)
        or _WAL_RE.fullmatch(name)
    )


def check_name(name: str) -> str:
    """Accept only a backup, base backup, manifest or `wal/` file name; nothing else."""
    if not is_target_name(name):
        raise ValueError(f"not a backup file name: {name!r}")
    return name


class BackupTarget(Protocol):
    def put(self, local: Path, name: str) -> None: ...
    def list(self, prefix: str = "") -> list[str]: ...
    def get(self, name: str, dest: Path) -> None: ...
    def delete(self, name: str) -> None: ...


class LocalDirectoryTarget:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def put(self, local: Path, name: str) -> None:
        check_name(name)
        final = self.root / name
        final.parent.mkdir(parents=True, exist_ok=True)
        partial = self.root / (name + ".partial")
        try:
            fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as out, open(local, "rb") as src:
                shutil.copyfileobj(src, out)
                out.flush()
                os.fsync(out.fileno())
            os.chmod(partial, 0o600)  # an older partial may have had other permissions
            partial.replace(final)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise

    def list(self, prefix: str = "") -> list[str]:
        names: list[str] = []
        for directory, base in ((self.root, ""), (self.root / "wal", WAL_PREFIX)):
            if directory.is_dir():
                names.extend(base + p.name for p in directory.iterdir() if p.is_file())
        return sorted(n for n in names if n.startswith(prefix) and is_target_name(n))

    def get(self, name: str, dest: Path) -> None:
        check_name(name)
        shutil.copyfile(self.root / name, dest)

    def delete(self, name: str) -> None:
        check_name(name)
        (self.root / name).unlink(missing_ok=True)


class S3Target:
    def __init__(self, bucket: str, prefix: str, endpoint_url: str | None) -> None:
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self._client = boto3.client("s3", endpoint_url=endpoint_url)

    def _key(self, name: str) -> str:
        return f"{self.prefix}/{name}" if self.prefix else name

    def put(self, local: Path, name: str) -> None:
        check_name(name)
        self._client.upload_file(str(local), self.bucket, self._key(name))

    def list(self, prefix: str = "") -> list[str]:
        base = f"{self.prefix}/" if self.prefix else ""
        names: list[str] = []
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=base + prefix):
            for obj in page.get("Contents", []):
                name = obj["Key"][len(base) :]
                if is_target_name(name):
                    names.append(name)
        return sorted(names)

    def get(self, name: str, dest: Path) -> None:
        check_name(name)
        self._client.download_file(self.bucket, self._key(name), str(dest))

    def delete(self, name: str) -> None:
        check_name(name)
        self._client.delete_object(Bucket=self.bucket, Key=self._key(name))


def target_from_url(url: str, *, s3_endpoint_url: str | None) -> BackupTarget:
    """Build a target from ``file:///dir`` or ``s3://bucket/prefix``; reject anything else."""
    try:
        parsed = urlparse(url)
    except ValueError:
        parsed = None
    # Errors name only the scheme, never the URL: it could carry credentials.
    if parsed is not None and parsed.scheme == "file":
        if parsed.netloc not in ("", "localhost") or not parsed.path.strip("/"):
            raise ValueError("file:// target needs an absolute local path: file:///dir")
        return LocalDirectoryTarget(Path(unquote(parsed.path)))
    if parsed is not None and parsed.scheme == "s3":
        if not parsed.hostname:
            raise ValueError("s3:// target needs a bucket: s3://bucket/prefix")
        return S3Target(parsed.hostname, unquote(parsed.path), s3_endpoint_url)
    scheme = parsed.scheme if parsed is not None else ""
    raise ValueError(f"unsupported offsite target (scheme {scheme!r}): use file:// or s3://")
