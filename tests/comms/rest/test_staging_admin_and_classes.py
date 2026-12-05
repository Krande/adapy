"""Staging and the raw file listing are an admin's (403 for a member, 200 for an admin), and the
staging listing says what each group IS (``?classify=1``: publishable / orphaned / in_use) -- with
``DELETE ?only=orphaned`` taking the orphaned ones only.

Same harness as ``test_asset_publish_routes.py``: local-storage sandbox, auth disabled (the
synthetic caller is an admin), a member swapped in with ``dependency_overrides``.
"""

from __future__ import annotations

import gzip
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-staging-admin-"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ada.assets.keys import staging_prefix  # noqa: E402
from ada.comms.rest import auth as auth_module  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.auth import User  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)

SUB = "local-dev"
STAGING = "/api/scopes/user:me/assets/staging"
FILES = "/api/scopes/user:me/assets/files"


def _settings(tmp_path) -> Settings:
    return Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(tmp_path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(
            url=None,
            stream="ada",
            subject="ada.viewer.jobs.convert",
            kv_bucket="ada-viewer-jobs",
            durable="ada-viewer-worker",
        ),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )


def _write(tmp_path, key: str, data: bytes, *, age_s: float = 0.0) -> None:
    dest = tmp_path / "users" / SUB / key
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    if age_s:
        t = (datetime.now(timezone.utc) - timedelta(seconds=age_s)).timestamp()
        os.utime(dest, (t, t))


def _summary(tmp_path, name: str, doc: dict) -> None:
    _write(tmp_path, f"_derived/plugin_jobs/fixture-plugin/{name}.json", gzip.compress(json.dumps(doc).encode()))


MEMBER = User(sub=SUB, email="member@example.invalid", display_name="Member", groups=frozenset(), is_admin=False)


@pytest.fixture
def client(tmp_path):
    app = create_app(_settings(tmp_path))
    with TestClient(app) as c:
        yield c, tmp_path


@pytest.mark.parametrize(
    "method,url",
    [
        ("get", STAGING),
        ("delete", STAGING),
        ("delete", f"{STAGING}?only=orphaned"),
        ("get", FILES),
        ("delete", f"{FILES}?key=assets/_staging/x/a.bin"),
    ],
)
def test_staging_and_files_are_403_for_a_member_and_200_for_an_admin(client, method, url):
    c, tmp_path = client
    _write(tmp_path, f"{staging_prefix('x')}a.bin", b"bytes")
    c.app.dependency_overrides[auth_module.current_user] = lambda: MEMBER
    try:
        assert getattr(c, method)(url).status_code == 403
    finally:
        c.app.dependency_overrides.pop(auth_module.current_user, None)
    assert getattr(c, method)(url).status_code == 200


def test_classified_listing_and_discarding_only_the_orphaned(client):
    c, tmp_path = client
    hour = 3600.0
    old = 2 * hour
    # The newest export of ABC / tree names "fresh"; an older export of the same names "stale".
    _summary(tmp_path, "a", {"plugin": "p", "project": "ABC", "sweep_target": "tree", "status": "ok",
                             "produced_at": "2026-01-02T00:00:00Z", "asset_staging_id": "fresh"})  # fmt: skip
    _summary(tmp_path, "b", {"plugin": "p", "project": "ABC", "sweep_target": "tree", "status": "ok",
                             "produced_at": "2026-01-01T00:00:00Z", "asset_staging_id": "stale"})  # fmt: skip
    _write(tmp_path, f"{staging_prefix('fresh')}tree.db", b"x" * 10, age_s=old)
    _write(tmp_path, f"{staging_prefix('stale')}tree.db", b"x" * 20, age_s=old)
    _write(tmp_path, f"{staging_prefix('nobody')}tree.db", b"x" * 30, age_s=old)
    _write(tmp_path, f"{staging_prefix('justnow')}tree.db", b"x" * 40)

    r = c.get(STAGING, params={"classify": 1})
    assert r.status_code == 200, r.text
    body = r.json()
    cls = {g["staging_id"]: g["class"] for g in body["staged"]}
    assert cls == {"fresh": "publishable", "stale": "orphaned", "nobody": "orphaned", "justnow": "in_use"}
    assert body["totals"]["orphaned"] == {"groups": 2, "bytes": 50}
    fresh = next(g for g in body["staged"] if g["staging_id"] == "fresh")
    assert (fresh["collection"], fresh["target"]) == ("ABC", "tree")

    r = c.delete(STAGING, params={"only": "orphaned"})
    assert r.status_code == 200, r.text
    assert r.json()["groups"] == 2
    left = {g["staging_id"] for g in c.get(STAGING).json()["staged"]}
    assert left == {"fresh", "justnow"}

    assert c.delete(STAGING, params={"only": "everything"}).status_code == 400
