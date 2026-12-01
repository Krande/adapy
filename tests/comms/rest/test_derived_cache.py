"""The derived-product lookup a browser conversion makes (``GET /scopes/{scope}/derived``) and the
source-revision check on its upload (``PUT /scopes/{scope}/derived?source_etag=``)."""

from __future__ import annotations

import os
import pathlib
import tempfile

import pytest

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-derived-cache-"))

from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest.app import create_app  # noqa: E402

from .test_admin_move_to_folder import _put, _settings  # noqa: E402

SOURCE = "models/frame.step"
DERIVED = "_derived/models/frame.step.glb"


@pytest.fixture
def app_client(tmp_path):
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        yield client


def _age(tmp_path: pathlib.Path, key: str, seconds: float) -> None:
    """Move a stored object's modification time ``seconds`` into the past."""
    name = key.rsplit("/", 1)[-1]
    hits = [p for p in tmp_path.rglob(name) if p.as_posix().endswith(key)]
    assert len(hits) == 1, hits
    st = hits[0].stat()
    os.utime(hits[0], (st.st_atime - seconds, st.st_mtime - seconds))


def _status(client: TestClient, source: str = SOURCE, **params) -> dict:
    r = client.get("/api/scopes/shared/derived", params={"source": source, **params})
    assert r.status_code == 200, r.text
    return r.json()


def test_lookup_misses_until_a_copy_is_stored_then_hits(app_client: TestClient):
    _put(app_client, SOURCE, b"step")
    miss = _status(app_client)
    assert (miss["key"], miss["exists"], miss["valid"], miss["reason"]) == (DERIVED, False, False, "not stored")
    assert miss["source_exists"] is True

    r = app_client.put(
        "/api/scopes/shared/derived",
        params={"source": SOURCE, "target": "glb", "managed_audit": "1", "source_etag": miss["source_etag"] or ""},
        content=b"glTF-bytes",
    )
    assert r.status_code == 201, r.text
    assert r.json()["key"] == DERIVED

    hit = _status(app_client, target="glb")
    assert (hit["exists"], hit["valid"], hit["size"]) == (True, True, len(b"glTF-bytes"))


def test_a_copy_older_than_its_source_is_not_valid(app_client: TestClient, tmp_path: pathlib.Path):
    _put(app_client, SOURCE, b"step")
    _put(app_client, DERIVED, b"glb")
    _age(tmp_path, DERIVED, 3600)  # the source was written again after the conversion
    st = _status(app_client)
    assert (st["exists"], st["valid"], st["reason"]) == (True, False, "older than its source")


def test_lookup_of_a_missing_source_or_an_unknown_target(app_client: TestClient):
    st = _status(app_client, source="models/nothing.step")
    assert (st["source_exists"], st["valid"], st["reason"]) == (False, False, "source not found")
    assert app_client.get("/api/scopes/shared/derived", params={"source": SOURCE, "target": "nope"}).status_code == 415
    assert app_client.get("/api/scopes/shared/derived").status_code == 400


def test_upload_of_a_conversion_of_an_old_source_revision_is_refused(app_client: TestClient):
    _put(app_client, SOURCE, b"step")
    etag = _status(app_client)["source_etag"]
    if not etag:
        pytest.skip("this storage backend reports no ETag")
    _put(app_client, SOURCE, b"step, edited and uploaded again")
    r = app_client.put(
        "/api/scopes/shared/derived",
        params={"source": SOURCE, "managed_audit": "1", "source_etag": etag},
        content=b"glTF-of-the-old-source",
    )
    assert r.status_code == 409, r.text
    assert _status(app_client)["exists"] is False
