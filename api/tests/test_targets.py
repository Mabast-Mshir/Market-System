from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from supermarket.ops.targets import LocalDirectoryTarget, S3Target, target_from_url

DUMP = "supermarket-20261218T023000Z.dump.age"
MANIFEST = DUMP + ".manifest.json"


def exercise(target, tmp_path: Path) -> None:
    src = tmp_path / "src.bin"
    src.write_bytes(b"payload-1")
    manifest_src = tmp_path / "m.json"
    manifest_src.write_text("{}")
    assert target.list() == []
    target.put(src, DUMP)
    target.put(manifest_src, MANIFEST)
    assert sorted(target.list()) == [DUMP, MANIFEST]
    assert target.list("supermarket-2026") == sorted([DUMP, MANIFEST])
    assert target.list("nothing") == []
    dest = tmp_path / "out.bin"
    target.get(DUMP, dest)
    assert dest.read_bytes() == b"payload-1"
    src.write_bytes(b"payload-2")  # overwriting is allowed
    target.put(src, DUMP)
    target.get(DUMP, dest)
    assert dest.read_bytes() == b"payload-2"
    target.delete(DUMP)
    target.delete(DUMP)  # deleting a missing object is not an error
    assert target.list() == [MANIFEST]


def test_local_target_put_list_get_delete(tmp_path):
    root = tmp_path / "offsite"
    exercise(LocalDirectoryTarget(root), tmp_path)
    assert not list(root.glob("*.partial"))


def test_local_target_files_are_private(tmp_path):
    src = tmp_path / "s"
    src.write_bytes(b"x")
    target = LocalDirectoryTarget(tmp_path / "offsite")
    target.put(src, DUMP)
    assert ((tmp_path / "offsite" / DUMP).stat().st_mode & 0o777) == 0o600


@pytest.fixture
def aws_env(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


def test_s3_target_with_moto(tmp_path, aws_env):
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket="bkt")
        target = S3Target("bkt", "shop/backups", None)
        exercise(target, tmp_path)
        keys = [o["Key"] for o in boto3.client("s3").list_objects_v2(Bucket="bkt")["Contents"]]
        assert keys == ["shop/backups/" + MANIFEST]


def test_s3_target_without_prefix_and_prefix_isolation(tmp_path, aws_env):
    with mock_aws():
        s3 = boto3.client("s3")
        s3.create_bucket(Bucket="bkt")
        s3.put_object(Bucket="bkt", Key="other/" + DUMP, Body=b"x")
        target = S3Target("bkt", "", None)
        assert target.list() == []  # no keys at the root
        scoped = S3Target("bkt", "other", None)
        assert scoped.list() == [DUMP]


@pytest.mark.parametrize(
    "bad",
    [
        "../x",
        "a/b",
        "supermarket-20261218T023000Z.dump.age/../x",
        "notes.txt",
        "",
        "/etc/passwd",
        "supermarket-20261218T023000Z.dump.age.partial",
        "..",
    ],
)
def test_names_are_validated(tmp_path, bad):
    target = LocalDirectoryTarget(tmp_path / "t")
    src = tmp_path / "s"
    src.write_bytes(b"x")
    with pytest.raises(ValueError):
        target.put(src, bad)
    with pytest.raises(ValueError):
        target.get(bad, tmp_path / "d")
    with pytest.raises(ValueError):
        target.delete(bad)


def test_s3_names_are_validated(tmp_path, aws_env):
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket="bkt")
        target = S3Target("bkt", "p", None)
        with pytest.raises(ValueError):
            target.delete("../x")
        with pytest.raises(ValueError):
            target.get("a/b", tmp_path / "d")


def test_target_from_url(tmp_path, aws_env):
    assert isinstance(
        target_from_url(f"file://{tmp_path}/x", s3_endpoint_url=None), LocalDirectoryTarget
    )
    with mock_aws():
        t = target_from_url("s3://bkt/some/prefix/", s3_endpoint_url="http://localhost:9000")
        assert isinstance(t, S3Target)
        assert (t.bucket, t.prefix) == ("bkt", "some/prefix")


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/x",
        "ftp://host/x",
        "/just/a/path",
        "gs://bucket/x",
        "file://remote-host/x",
        "file://",
        "s3:///prefix",
        "",
    ],
)
def test_target_from_url_rejects_everything_else(url):
    with pytest.raises(ValueError):
        target_from_url(url, s3_endpoint_url=None)


def test_target_error_does_not_echo_credentials():
    with pytest.raises(ValueError) as exc:
        target_from_url("https://user:hunter2@example.com/x", s3_endpoint_url=None)
    assert "hunter2" not in str(exc.value)
