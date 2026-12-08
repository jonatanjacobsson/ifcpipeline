"""Upload helpers in ``shared.object_storage`` make exactly one PUT per call.

The MinIO→SeaweedFS shadow dual-write path (``S3_SHADOW_*``) was removed. A
stale ``S3_SHADOW_ENDPOINT_URL`` left in an old ``.env`` must be ignored, and
the results no longer carry a ``shadow`` key.
"""

from __future__ import annotations

import hashlib
import io

import pytest

from shared import object_storage as s3

DATA = b"hello ifcpipeline"
SHA = hashlib.sha256(DATA).hexdigest()


class FakeClient:
    def __init__(self) -> None:
        self.puts: list[tuple[str, str, bytes]] = []

    def upload_fileobj(self, fileobj, bucket, key, ExtraArgs=None, Config=None):
        self.puts.append((bucket, key, fileobj.read()))

    def upload_file(self, Filename=None, Bucket=None, Key=None, ExtraArgs=None, Config=None):
        with open(Filename, "rb") as f:
            self.puts.append((Bucket, Key, f.read()))


@pytest.fixture
def fake(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(s3, "get_client", lambda: client)
    monkeypatch.setattr(
        s3, "head_metadata",
        lambda key, bucket=None: {"sha256": SHA, "size_bytes": len(DATA), "version_id": "v1"},
    )
    monkeypatch.setenv("S3_SHADOW_ENDPOINT_URL", "http://stale-shadow:8333")
    return client


@pytest.mark.parametrize("mode", ["app", "native"])
def test_upload_fileobj_and_hash_single_put(fake, monkeypatch, mode):
    monkeypatch.setenv("S3_CHECKSUM_MODE", mode)
    out = s3.upload_fileobj_and_hash(io.BytesIO(DATA), "uploads/a.ifc", bucket="b")
    assert out == {"sha256": SHA, "size_bytes": len(DATA), "version_id": "v1"}
    assert fake.puts == [("b", "uploads/a.ifc", DATA)]


@pytest.mark.parametrize("mode", ["app", "native"])
def test_upload_from_path_single_put(fake, monkeypatch, tmp_path, mode):
    monkeypatch.setenv("S3_CHECKSUM_MODE", mode)
    p = tmp_path / "a.ifc"
    p.write_bytes(DATA)
    out = s3.upload_from_path(str(p), "output/a.ifc", bucket="b")
    assert set(out) == {"s3_uri", "bucket", "object_key", "sha256", "size_bytes", "version_id"}
    assert (out["sha256"], out["version_id"]) == (SHA, "v1")
    assert fake.puts == [("b", "output/a.ifc", DATA)]


def test_no_shadow_helpers_left():
    assert not [n for n in dir(s3) if "shadow" in n.lower()]
