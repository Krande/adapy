"""Authorisation for deleting published assets and publish sources.

In the shared scope, only an administrator or the user who published an asset may unpublish it,
and only an administrator or a user who published every asset in a source may delete that source.
Personal and project scopes keep their existing access rules.
"""

from __future__ import annotations

import asyncio
import time
import uuid

import pytest

pytest.importorskip("fastapi")

from ada.assets.keys import asset_key, staging_prefix
from ada.assets.manifest import MANIFEST_FILENAME, ArtefactEntry, AssetManifest
from ada.assets.publishers import clear_asset_publishers
from ada.comms.rest import db as dbm
from ada.comms.rest import local_jobs
from ada.comms.rest.scope import Scope

from .report_share_site import POSTGRES_URL
from .upload_site import Uploads, ruled_site, sign_addresses, started

COLLECTION = "alpha"
PROVIDER = "mesh-provider"
REV = "20260921T143001Z"


def _manifest(
    subject: str,
    *,
    collection: str = COLLECTION,
    revision: str = REV,
    provider: str = PROVIDER,
    artefacts: tuple[ArtefactEntry, ...] = (),
) -> bytes:
    return AssetManifest(
        provider=provider,
        collection=collection,
        subject=subject,
        revision=revision,
        node=subject if subject != collection else None,
        produced_at="2026-09-21T14:29:00Z",
        published_at="2026-09-21T14:30:01Z",
        delivery="none",
        artefacts=artefacts,
    ).to_json()


def _upload_asset(
    site: Uploads,
    subject: str,
    *,
    collection: str = COLLECTION,
    revision: str = REV,
    provider: str = PROVIDER,
    blob: bytes = b"model-bytes",
    artefacts: tuple[ArtefactEntry, ...] | None = None,
) -> tuple[str, str]:
    """Upload one published subject-revision through the blob route as the current user."""
    blob_key = asset_key(collection, subject, revision, "model.glb")
    manifest_key = asset_key(collection, subject, revision, MANIFEST_FILENAME)
    assert site.put(blob, blob_key).status_code == 201
    arts = (
        artefacts
        if artefacts is not None
        else (ArtefactEntry(role="source", file="model.glb", sha256="a" * 64, size=len(blob)),)
    )
    assert (
        site.put(
            _manifest(subject, collection=collection, revision=revision, provider=provider, artefacts=arts),
            manifest_key,
        ).status_code
        == 201
    )
    return manifest_key, blob_key


def _seed_legacy_asset(
    site: Uploads,
    subject: str,
    *,
    collection: str = COLLECTION,
    revision: str = REV,
    provider: str = PROVIDER,
    blob: bytes = b"legacy-bytes",
) -> tuple[str, str]:
    """Write a published asset directly to storage with no recorded uploader."""
    blob_key = asset_key(collection, subject, revision, "model.glb")
    manifest_key = asset_key(collection, subject, revision, MANIFEST_FILENAME)
    site.job_writes(blob, blob_key)
    art = ArtefactEntry(role="source", file="model.glb", sha256="b" * 64, size=len(blob))
    site.job_writes(
        _manifest(subject, collection=collection, revision=revision, provider=provider, artefacts=(art,)),
        manifest_key,
    )
    return manifest_key, blob_key


def _seed_derived(
    site: Uploads,
    subject: str,
    *,
    collection: str = COLLECTION,
    revision: str = REV,
    provider: str = PROVIDER,
) -> str:
    key = f"_derived/assets/{provider}/{collection}/{subject}/{revision}/all/fp01/model.glb"
    site.job_writes(b"cached-build", key)
    return key


def _unpublish(site: Uploads, subject: str, *, collection: str = COLLECTION, revision: str = REV):
    return site.client.delete(site.url(f"assets/{collection}/{subject}/{revision}"))


def _delete_source(site: Uploads, *, collection: str = COLLECTION, revision: str = REV, provider: str = PROVIDER):
    return site.client.delete(site.url(f"assets/sources/{collection}/{revision}"), params={"provider": provider})


def _list_sources(site: Uploads) -> list[dict]:
    r = site.client.get(site.url("assets/sources"))
    assert r.status_code == 200, r.text
    return r.json()["sources"]


def _source_detail(
    site: Uploads, *, collection: str = COLLECTION, revision: str = REV, provider: str = PROVIDER
) -> dict:
    r = site.client.get(site.url(f"assets/sources/{collection}/{revision}"), params={"provider": provider})
    assert r.status_code == 200, r.text
    return r.json()


class _FakeUploadPool:
    """In-memory stand-in for ``stored_file_uploads`` so auth tests run even without PostgreSQL."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], tuple[str, str]] = {}
        self.admins: dict[str, bool | None] = {}

    async def fetchval(self, sql: str, *args):
        if "stored_file_uploads" in sql and len(args) == 3:
            scope, key, version = args
            row = self.rows.get((scope, key))
            return row[1] if row is not None and row[0] == version else None
        if "FROM users" in sql and len(args) == 1:
            return self.admins.get(args[0])
        return None

    async def execute(self, sql: str, *args) -> None:
        if "DELETE FROM stored_file_uploads" in sql and len(args) == 2:
            scope, keys = args
            for k in keys:
                self.rows.pop((scope, k), None)
        elif "stored_file_uploads" in sql and len(args) == 4:
            scope, key, version, user_sub = args
            self.rows[(scope, key)] = (version, user_sub)

    async def fetch(self, sql: str, *args) -> list[dict]:
        if "stored_file_uploads" in sql and len(args) == 2:
            scope, keys = args
            out = []
            for k in keys:
                row = self.rows.get((scope, k))
                if row is not None:
                    out.append({"key": k, "version": row[0], "user_sub": row[1]})
            return out
        return []


@pytest.fixture
def mem_shared(tmp_path, running_client, monkeypatch) -> Uploads:
    """Shared-scope site backed by an in-memory upload table (no PostgreSQL required)."""
    sign_addresses(monkeypatch)
    site = started(tmp_path, running_client, "")
    site.app.state.db_pool = _FakeUploadPool()
    return site.as_("first")


@pytest.fixture
def shared_pg(tmp_path, running_client, monkeypatch):
    """Shared-scope site backed by real PostgreSQL."""
    if not POSTGRES_URL:
        pytest.skip("ADA_TEST_POSTGRES_URL not set")
    sign_addresses(monkeypatch)
    yield from ruled_site(tmp_path, running_client, "shared")


@pytest.fixture
def project_pg(tmp_path, running_client, monkeypatch):
    """Project-scope site backed by real PostgreSQL."""
    if not POSTGRES_URL:
        pytest.skip("ADA_TEST_POSTGRES_URL not set")
    sign_addresses(monkeypatch)
    yield from ruled_site(tmp_path, running_client, "project")


# -- shared scope: unpublish and source delete (runs with in-memory DB and real PostgreSQL) ------


@pytest.mark.parametrize("fixture_name", ["mem_shared", "shared_pg"])
def test_non_publisher_is_refused_and_nothing_is_deleted(request, fixture_name):
    site: Uploads = request.getfixturevalue(fixture_name)
    m_key, b_key = _upload_asset(site.as_("first"), "part-a")
    d_key = _seed_derived(site, "part-a")

    r_unpub = _unpublish(site.as_("second"), "part-a")
    assert r_unpub.status_code == 403, r_unpub.text
    assert "first" not in r_unpub.text
    assert {m_key, b_key, d_key} <= set(site.stored(site.stored_in))

    r_src = _delete_source(site.as_("second"))
    assert r_src.status_code == 403, r_src.text
    assert "first" not in r_src.text
    assert {m_key, b_key, d_key} <= set(site.stored(site.stored_in))

    [src] = _list_sources(site.as_("second"))
    assert src["can_delete"] is False
    assert _source_detail(site.as_("second"))["can_delete"] is False


@pytest.mark.parametrize("fixture_name", ["mem_shared", "shared_pg"])
def test_publisher_may_unpublish_own_asset_and_delete_own_source(request, fixture_name):
    site: Uploads = request.getfixturevalue(fixture_name)
    m_a, b_a = _upload_asset(site.as_("first"), "part-a")
    m_b, b_b = _upload_asset(site.as_("first"), "part-b")
    d_b = _seed_derived(site, "part-b")

    [src] = _list_sources(site.as_("first"))
    assert src["can_delete"] is True
    assert _source_detail(site.as_("first"))["can_delete"] is True

    r_unpub = _unpublish(site.as_("first"), "part-a")
    assert r_unpub.status_code == 200, r_unpub.text
    stored = set(site.stored(site.stored_in))
    assert m_a not in stored and b_a not in stored
    assert {m_b, b_b, d_b} <= stored

    r_src = _delete_source(site.as_("first"))
    assert r_src.status_code == 200, r_src.text
    stored = set(site.stored(site.stored_in))
    assert m_b not in stored and b_b not in stored and d_b not in stored


@pytest.mark.parametrize("fixture_name", ["mem_shared", "shared_pg"])
def test_multi_publisher_source_refuses_non_admins_without_partial_delete_and_allows_admin(request, fixture_name):
    site: Uploads = request.getfixturevalue(fixture_name)
    m_a, b_a = _upload_asset(site.as_("first"), "part-a")
    m_b, b_b = _upload_asset(site.as_("second"), "part-b")
    d_a = _seed_derived(site, "part-a")
    d_b = _seed_derived(site, "part-b")
    all_keys = {m_a, b_a, m_b, b_b, d_a, d_b}

    for user_sub in ("first", "second", "third"):
        r = _delete_source(site.as_(user_sub))
        assert r.status_code == 403, f"{user_sub}: {r.status_code} {r.text}"
        assert all_keys <= set(site.stored(site.stored_in)), "nothing deleted in part"
        [src] = _list_sources(site.as_(user_sub))
        assert src["can_delete"] is False

    [admin_src] = _list_sources(site.as_("admin", admin=True))
    assert admin_src["can_delete"] is True
    r_admin = _delete_source(site.as_("admin", admin=True))
    assert r_admin.status_code == 200, r_admin.text
    assert not (all_keys & set(site.stored(site.stored_in)))


@pytest.mark.parametrize("fixture_name", ["mem_shared", "shared_pg"])
def test_admin_may_delete_legacy_and_others_assets_and_non_admin_cannot(request, fixture_name):
    site: Uploads = request.getfixturevalue(fixture_name)
    m_leg, b_leg = _seed_legacy_asset(site, "legacy-part")
    d_leg = _seed_derived(site, "legacy-part")

    assert _unpublish(site.as_("first"), "legacy-part").status_code == 403
    assert _delete_source(site.as_("first")).status_code == 403
    assert {m_leg, b_leg, d_leg} <= set(site.stored(site.stored_in))
    assert _list_sources(site.as_("first"))[0]["can_delete"] is False

    assert _list_sources(site.as_("admin", admin=True))[0]["can_delete"] is True
    assert _delete_source(site.as_("admin", admin=True)).status_code == 200
    assert not ({m_leg, b_leg, d_leg} & set(site.stored(site.stored_in)))


def test_uploading_a_manifest_beside_another_users_blob_cannot_delete_it(mem_shared: Uploads):
    """A non-admin cannot upload asset.json next to someone else's blob and unpublish the revision."""
    blob_key = asset_key(COLLECTION, "part-a", REV, "model.glb")
    manifest_key = asset_key(COLLECTION, "part-a", REV, MANIFEST_FILENAME)
    assert mem_shared.as_("first").put(b"first-bytes", blob_key).status_code == 201
    art = ArtefactEntry(role="source", file="model.glb", sha256="a" * 64, size=11)
    assert mem_shared.as_("second").put(_manifest("part-a", artefacts=(art,)), manifest_key).status_code == 201

    assert _unpublish(mem_shared.as_("second"), "part-a").status_code == 403
    assert _delete_source(mem_shared.as_("second")).status_code == 403
    assert {blob_key, manifest_key} <= set(mem_shared.stored(mem_shared.stored_in))


def test_refusal_runs_before_holder_check(mem_shared: Uploads):
    """An unauthorised caller gets 403 rather than a 409 revealing holder manifests."""
    source_key = asset_key(COLLECTION, COLLECTION, REV, "source.bin")
    assert mem_shared.as_("first").put(b"src", source_key).status_code == 201
    coll_art = ArtefactEntry(role="source", file="source.bin", sha256="a" * 64, size=3)
    assert (
        mem_shared.as_("first")
        .put(
            _manifest(COLLECTION, artefacts=(coll_art,)),
            asset_key(COLLECTION, COLLECTION, REV, MANIFEST_FILENAME),
        )
        .status_code
        == 201
    )
    holder_art = ArtefactEntry(role="source", key=source_key, sha256="a" * 64, size=3)
    assert (
        mem_shared.as_("first")
        .put(
            _manifest("child-a", artefacts=(holder_art,)),
            asset_key(COLLECTION, "child-a", REV, MANIFEST_FILENAME),
        )
        .status_code
        == 201
    )

    assert _unpublish(mem_shared.as_("second"), COLLECTION).status_code == 403
    assert _unpublish(mem_shared.as_("first"), COLLECTION).status_code == 409


def test_db_failure_refuses_delete_with_503_and_leaves_files_intact(mem_shared: Uploads, monkeypatch):
    m_key, b_key = _upload_asset(mem_shared.as_("first"), "part-a")

    async def broken(*_a, **_kw):
        raise ConnectionError("db unavailable")

    monkeypatch.setattr(dbm, "stored_files_uploaders", broken)
    assert _unpublish(mem_shared.as_("first"), "part-a").status_code == 503
    assert _delete_source(mem_shared.as_("first")).status_code == 503
    assert {m_key, b_key} <= set(mem_shared.stored(mem_shared.stored_in))
    assert _list_sources(mem_shared.as_("first"))[0]["can_delete"] is False


# -- without a database --------------------------------------------------------------------------


def test_without_db_shared_scope_allows_only_admin_and_personal_stays_open(plain: Uploads):
    m_key, b_key = _upload_asset(plain.as_("first"), "part-a")
    d_key = _seed_derived(plain, "part-a")

    # Without a database, uploaders cannot be verified in the shared scope: non-admins are refused.
    assert _unpublish(plain.as_("first"), "part-a").status_code == 403
    assert _unpublish(plain.as_("second"), "part-a").status_code == 403
    assert _delete_source(plain.as_("first")).status_code == 403
    assert _list_sources(plain.as_("first"))[0]["can_delete"] is False
    assert {m_key, b_key, d_key} <= set(plain.stored(plain.stored_in))

    # Administrators can still delete in the shared scope without a database.
    assert _list_sources(plain.as_("admin", admin=True))[0]["can_delete"] is True
    assert _delete_source(plain.as_("admin", admin=True)).status_code == 200
    assert not ({m_key, b_key, d_key} & set(plain.stored(plain.stored_in)))

    # Personal scope stays unchanged for its non-admin user even without a database.
    plain.as_("first").in_("user:me", Scope.user("first"))
    pm_a, pb_a = _seed_legacy_asset(plain, "own-a")
    pm_b, pb_b = _seed_legacy_asset(plain, "own-b")
    assert _list_sources(plain)[0]["can_delete"] is True
    assert _unpublish(plain, "own-a").status_code == 200
    assert _delete_source(plain).status_code == 200
    assert not ({pm_a, pb_a, pm_b, pb_b} & set(plain.stored(plain.stored_in)))


# -- project scope stays unchanged ---------------------------------------------------------------


def test_project_scope_member_may_unpublish_and_delete_source_without_db_fixture(tmp_path, running_client, monkeypatch):
    sign_addresses(monkeypatch)
    site = started(tmp_path, running_client, "")
    project_id = str(uuid.UUID(int=0x12345678))

    async def is_member(_pool, pid: str, sub: str) -> bool:
        return pid == project_id and sub in ("first", "second")

    monkeypatch.setattr(dbm, "is_project_member", is_member)
    site.app.state.db_pool = _FakeUploadPool()
    site.in_(f"project:{project_id}", Scope.project(project_id))

    _upload_asset(site.as_("first"), "part-a")
    _upload_asset(site.as_("first"), "part-b")

    assert _list_sources(site.as_("second"))[0]["can_delete"] is True
    assert _unpublish(site.as_("second"), "part-a").status_code == 200
    assert _delete_source(site.as_("second")).status_code == 200


def test_project_scope_with_postgres_keeps_member_delete(project_pg: Uploads):
    _upload_asset(project_pg.as_("first"), "part-a")
    _upload_asset(project_pg.as_("first"), "part-b")

    assert _list_sources(project_pg.as_("second"))[0]["can_delete"] is True
    assert _unpublish(project_pg.as_("second"), "part-a").status_code == 200
    assert _delete_source(project_pg.as_("second")).status_code == 200


# -- publish job records uploader so the publisher can unpublish/delete their own publish --------


def test_local_asset_publish_records_uploader_for_delete_auth(mem_shared: Uploads):
    from tests.core.assets.fixture_provider.provider import FIXTURE_PROVIDER_ID
    from tests.core.assets.fixture_provider.publisher import (
        fixture_source_bytes,
        register_fixture_publisher,
    )

    clear_asset_publishers()
    register_fixture_publisher()
    try:
        staging_id = "stage-auth-1"
        staged_key = f"{staging_prefix(staging_id)}source.jsonl"
        assert mem_shared.as_("first").put(fixture_source_bytes(), staged_key).status_code == 201

        r = mem_shared.as_("first").client.post(
            mem_shared.url("assets/publish"),
            json={"provider": FIXTURE_PROVIDER_ID, "staging_id": staging_id, "collection": "pub-coll"},
        )
        assert r.status_code == 200, r.text
        job_id = r.json()["job_id"]
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            st = mem_shared.as_("first").client.get(f"/api/convert/{job_id}").json()
            if st.get("status") not in local_jobs.ACTIVE_STATUSES:
                assert st["status"] == "done", st
                break
            time.sleep(0.02)
        else:
            raise AssertionError("publish job timed out")

        sources_first = _list_sources(mem_shared.as_("first"))
        sources_second = _list_sources(mem_shared.as_("second"))
        assert len(sources_first) == 1
        assert sources_first[0]["can_delete"] is True
        assert sources_second[0]["can_delete"] is False

        rev = sources_first[0]["revision"]
        # Second user cannot delete first's published source.
        assert (
            _delete_source(
                mem_shared.as_("second"), collection="pub-coll", revision=rev, provider=FIXTURE_PROVIDER_ID
            ).status_code
            == 403
        )
        # First user (the publisher) can delete their own published source.
        assert (
            _delete_source(
                mem_shared.as_("first"), collection="pub-coll", revision=rev, provider=FIXTURE_PROVIDER_ID
            ).status_code
            == 200
        )
    finally:
        clear_asset_publishers()


def test_worker_asset_publish_records_user_uploader_and_skips_service_publish(mem_shared: Uploads):
    from tests.core.assets.fixture_provider.provider import FIXTURE_PROVIDER_ID
    from tests.core.assets.fixture_provider.publisher import (
        fixture_source_bytes,
        register_fixture_publisher,
    )

    from ada.comms.rest.formats.asset_publish import _run_asset_publish
    from ada.comms.rest.queue import Job

    class _FakeQueue:
        async def update(self, *_a, **_kw):
            return None

    def _job(job_id: str, opts: dict) -> Job:
        return Job(
            job_id=job_id,
            status="running",
            source_key=f"_synthetic/asset_publish/{FIXTURE_PROVIDER_ID}/{job_id}",
            target_format="asset_publish",
            derived_key=f"_derived/assets/_publish/{FIXTURE_PROVIDER_ID}/{job_id}/summary.json",
            scope_kind="shared",
            scope_id=None,
            conversion_options=opts,
        )

    clear_asset_publishers()
    register_fixture_publisher()
    try:
        storage = mem_shared.ctx.storage
        pool = mem_shared.app.state.db_pool
        scope = Scope.shared()

        # 1. User publish via worker records uploader.
        s1 = f"{staging_prefix('w-user')}source.jsonl"
        mem_shared.job_writes(fixture_source_bytes(), s1)
        asyncio.run(
            _run_asset_publish(
                job=_job(
                    "job-user",
                    {
                        "provider": FIXTURE_PROVIDER_ID,
                        "staged": {"source.jsonl": s1},
                        "collection": "w-user-coll",
                        "published_by_id": "first",
                        "published_via": "user",
                    },
                ),
                scope=scope,
                storage=storage,
                queue=_FakeQueue(),
                db_pool=pool,
                started_at=time.monotonic(),
            )
        )
        [user_src] = [s for s in _list_sources(mem_shared.as_("first")) if s["collection"] == "w-user-coll"]
        assert user_src["can_delete"] is True
        assert (
            _delete_source(
                mem_shared.as_("second"),
                collection="w-user-coll",
                revision=user_src["revision"],
                provider=FIXTURE_PROVIDER_ID,
            ).status_code
            == 403
        )
        assert (
            _delete_source(
                mem_shared.as_("first"),
                collection="w-user-coll",
                revision=user_src["revision"],
                provider=FIXTURE_PROVIDER_ID,
            ).status_code
            == 200
        )

        # 2. Service publish via worker leaves uploader unrecorded (admin-only delete).
        s2 = f"{staging_prefix('w-svc')}source.jsonl"
        mem_shared.job_writes(fixture_source_bytes(), s2)
        asyncio.run(
            _run_asset_publish(
                job=_job(
                    "job-svc",
                    {
                        "provider": FIXTURE_PROVIDER_ID,
                        "staged": {"source.jsonl": s2},
                        "collection": "w-svc-coll",
                        "published_by_id": "system",
                        "published_via": "service",
                    },
                ),
                scope=scope,
                storage=storage,
                queue=_FakeQueue(),
                db_pool=pool,
                started_at=time.monotonic(),
            )
        )
        [svc_src] = [s for s in _list_sources(mem_shared.as_("first")) if s["collection"] == "w-svc-coll"]
        assert svc_src["can_delete"] is False
        assert (
            _delete_source(
                mem_shared.as_("first"),
                collection="w-svc-coll",
                revision=svc_src["revision"],
                provider=FIXTURE_PROVIDER_ID,
            ).status_code
            == 403
        )
        assert (
            _delete_source(
                mem_shared.as_("admin", admin=True),
                collection="w-svc-coll",
                revision=svc_src["revision"],
                provider=FIXTURE_PROVIDER_ID,
            ).status_code
            == 200
        )
    finally:
        clear_asset_publishers()


def _poll_local_job(site: Uploads, job_id: str, timeout_s: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        st = site.client.get(f"/api/convert/{job_id}").json()
        if st.get("status") not in local_jobs.ACTIVE_STATUSES:
            return st
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} timed out")


def test_local_publish_replace_blocks_non_owner_and_allows_owner_and_admin(mem_shared: Uploads):
    from tests.core.assets.fixture_provider.provider import FIXTURE_PROVIDER_ID
    from tests.core.assets.fixture_provider.publisher import (
        fixture_source_bytes,
        register_fixture_publisher,
    )

    def _stage_and_publish(site: Uploads, staging_id: str, *, replace: bool) -> dict:
        key = f"{staging_prefix(staging_id)}source.jsonl"
        assert site.put(fixture_source_bytes(), key).status_code == 201
        r = site.client.post(
            site.url("assets/publish"),
            json={
                "provider": FIXTURE_PROVIDER_ID,
                "staging_id": staging_id,
                "collection": "rep-coll",
                "replace": replace,
            },
        )
        assert r.status_code == 200, r.text
        return _poll_local_job(site, r.json()["job_id"])

    clear_asset_publishers()
    register_fixture_publisher()
    try:
        # 1. First user publishes the revision.
        st1 = _stage_and_publish(mem_shared.as_("first"), "rep-1", replace=False)
        assert st1["status"] == "done", st1
        [src] = [s for s in _list_sources(mem_shared.as_("first")) if s["collection"] == "rep-coll"]
        rev = src["revision"]
        manifest_key = asset_key("rep-coll", "rep-coll", rev, MANIFEST_FILENAME)
        before_bytes = mem_shared.bytes(manifest_key)

        # 2. Second user cannot hijack ownership via publish(replace=True).
        st2 = _stage_and_publish(mem_shared.as_("second"), "rep-2", replace=True)
        assert st2["status"] == "error", st2
        assert mem_shared.bytes(manifest_key) == before_bytes
        assert _list_sources(mem_shared.as_("second"))[0]["can_delete"] is False
        assert _list_sources(mem_shared.as_("first"))[0]["can_delete"] is True
        assert (
            _delete_source(
                mem_shared.as_("second"), collection="rep-coll", revision=rev, provider=FIXTURE_PROVIDER_ID
            ).status_code
            == 403
        )

        # 3. Original publisher may replace their own revision.
        st3 = _stage_and_publish(mem_shared.as_("first"), "rep-3", replace=True)
        assert st3["status"] == "done", st3
        assert _list_sources(mem_shared.as_("first"))[0]["can_delete"] is True

        # 4. Administrator may replace another user's revision.
        st4 = _stage_and_publish(mem_shared.as_("admin", admin=True), "rep-4", replace=True)
        assert st4["status"] == "done", st4
        assert (
            _delete_source(
                mem_shared.as_("first"), collection="rep-coll", revision=rev, provider=FIXTURE_PROVIDER_ID
            ).status_code
            == 403
        )
        assert (
            _delete_source(
                mem_shared.as_("admin", admin=True), collection="rep-coll", revision=rev, provider=FIXTURE_PROVIDER_ID
            ).status_code
            == 200
        )
    finally:
        clear_asset_publishers()


def test_worker_publish_replace_blocks_non_owner_and_allows_owner_and_admin(mem_shared: Uploads):
    from tests.core.assets.fixture_provider.provider import FIXTURE_PROVIDER_ID
    from tests.core.assets.fixture_provider.publisher import (
        fixture_source_bytes,
        register_fixture_publisher,
    )

    from ada.comms.rest.formats.asset_publish import _run_asset_publish
    from ada.comms.rest.queue import Job

    class _RecordingQueue:
        def __init__(self) -> None:
            self.updates: list[dict] = []

        async def update(self, _job_id: str, **kw):
            self.updates.append(kw)

    def _run_pub(job_id: str, staging_id: str, *, sub: str, is_admin: bool, replace: bool) -> list[dict]:
        staged_key = f"{staging_prefix(staging_id)}source.jsonl"
        mem_shared.job_writes(fixture_source_bytes(), staged_key)
        q = _RecordingQueue()
        asyncio.run(
            _run_asset_publish(
                job=Job(
                    job_id=job_id,
                    status="running",
                    source_key=f"_synthetic/asset_publish/{FIXTURE_PROVIDER_ID}/{job_id}",
                    target_format="asset_publish",
                    derived_key=f"_derived/assets/_publish/{FIXTURE_PROVIDER_ID}/{job_id}/summary.json",
                    scope_kind="shared",
                    scope_id=None,
                    conversion_options={
                        "provider": FIXTURE_PROVIDER_ID,
                        "staged": {"source.jsonl": staged_key},
                        "collection": "w-rep-coll",
                        "replace": replace,
                        "published_by_id": sub,
                        "published_by_is_admin": is_admin,
                        "published_via": "user",
                    },
                ),
                scope=Scope.shared(),
                storage=mem_shared.ctx.storage,
                queue=q,
                db_pool=mem_shared.app.state.db_pool,
                started_at=time.monotonic(),
            )
        )
        return q.updates

    clear_asset_publishers()
    register_fixture_publisher()
    try:
        # 1. First user publishes the revision.
        u1 = _run_pub("w-rep-1", "wr-1", sub="first", is_admin=False, replace=False)
        assert u1[-1].get("status") == "done", u1
        [src] = [s for s in _list_sources(mem_shared.as_("first")) if s["collection"] == "w-rep-coll"]
        rev = src["revision"]
        manifest_key = asset_key("w-rep-coll", "w-rep-coll", rev, MANIFEST_FILENAME)
        before_bytes = mem_shared.bytes(manifest_key)

        # 2. Second user cannot overwrite or steal ownership via replace=True.
        u2 = _run_pub("w-rep-2", "wr-2", sub="second", is_admin=False, replace=True)
        assert u2[-1].get("status") == "error", u2
        assert mem_shared.bytes(manifest_key) == before_bytes
        assert _list_sources(mem_shared.as_("second"))[0]["can_delete"] is False
        assert _list_sources(mem_shared.as_("first"))[0]["can_delete"] is True
        assert (
            _delete_source(
                mem_shared.as_("second"), collection="w-rep-coll", revision=rev, provider=FIXTURE_PROVIDER_ID
            ).status_code
            == 403
        )

        # 3. Original publisher may replace their own revision.
        u3 = _run_pub("w-rep-3", "wr-3", sub="first", is_admin=False, replace=True)
        assert u3[-1].get("status") == "done", u3
        assert _list_sources(mem_shared.as_("first"))[0]["can_delete"] is True

        # 4. Administrator may replace another user's revision.
        u4 = _run_pub("w-rep-4", "wr-4", sub="admin", is_admin=True, replace=True)
        assert u4[-1].get("status") == "done", u4
        assert (
            _delete_source(
                mem_shared.as_("first"), collection="w-rep-coll", revision=rev, provider=FIXTURE_PROVIDER_ID
            ).status_code
            == 403
        )
        assert (
            _delete_source(
                mem_shared.as_("admin", admin=True), collection="w-rep-coll", revision=rev, provider=FIXTURE_PROVIDER_ID
            ).status_code
            == 200
        )
    finally:
        clear_asset_publishers()


def test_partial_publish_failure_records_written_files_so_publisher_can_retry_or_delete(
    mem_shared: Uploads, monkeypatch
):
    """If a publish fails partway through writing its files, already-written files are already recorded
    in stored_file_uploads so the publisher can retry with replace=True or clean them up."""
    from tests.core.assets.fixture_provider.provider import FIXTURE_PROVIDER_ID
    from tests.core.assets.fixture_provider.publisher import (
        fixture_source_bytes,
        register_fixture_publisher,
    )

    from ada.comms.rest.formats.asset_publish import _run_asset_publish
    from ada.comms.rest.queue import Job
    from ada.comms.rest.storage import Storage

    class _RecordingQueue:
        def __init__(self) -> None:
            self.updates: list[dict] = []

        async def update(self, _job_id: str, **kw):
            self.updates.append(kw)

    clear_asset_publishers()
    register_fixture_publisher()
    try:
        staged_key = f"{staging_prefix('partial-1')}source.jsonl"
        mem_shared.job_writes(fixture_source_bytes(), staged_key)

        orig_put = Storage.put_bytes
        written_asset_keys: list[str] = []

        async def fail_on_second_asset(self, scope, key, data, **kw):
            if key.startswith("assets/partial-coll/"):
                if len(written_asset_keys) == 1:
                    raise RuntimeError("transient object store error")
                written_asset_keys.append(key)
            return await orig_put(self, scope, key, data, **kw)

        monkeypatch.setattr(Storage, "put_bytes", fail_on_second_asset)
        q1 = _RecordingQueue()
        asyncio.run(
            _run_asset_publish(
                job=Job(
                    job_id="partial-fail",
                    status="running",
                    source_key=f"_synthetic/asset_publish/{FIXTURE_PROVIDER_ID}/partial-fail",
                    target_format="asset_publish",
                    derived_key=f"_derived/assets/_publish/{FIXTURE_PROVIDER_ID}/partial-fail/summary.json",
                    scope_kind="shared",
                    scope_id=None,
                    conversion_options={
                        "provider": FIXTURE_PROVIDER_ID,
                        "staged": {"source.jsonl": staged_key},
                        "collection": "partial-coll",
                        "replace": False,
                        "published_by_id": "first",
                        "published_by_is_admin": False,
                        "published_via": "user",
                    },
                ),
                scope=Scope.shared(),
                storage=mem_shared.ctx.storage,
                queue=q1,
                db_pool=mem_shared.app.state.db_pool,
                started_at=time.monotonic(),
            )
        )
        assert q1.updates[-1].get("status") == "error"
        assert len(written_asset_keys) == 1
        first_key = written_asset_keys[0]
        assert ("shared", first_key) in mem_shared.app.state.db_pool.rows
        assert mem_shared.app.state.db_pool.rows[("shared", first_key)][1] == "first"

        # Restore storage and retry as the same publisher with replace=True: must succeed.
        monkeypatch.setattr(Storage, "put_bytes", orig_put)
        q2 = _RecordingQueue()
        asyncio.run(
            _run_asset_publish(
                job=Job(
                    job_id="partial-retry",
                    status="running",
                    source_key=f"_synthetic/asset_publish/{FIXTURE_PROVIDER_ID}/partial-retry",
                    target_format="asset_publish",
                    derived_key=f"_derived/assets/_publish/{FIXTURE_PROVIDER_ID}/partial-retry/summary.json",
                    scope_kind="shared",
                    scope_id=None,
                    conversion_options={
                        "provider": FIXTURE_PROVIDER_ID,
                        "staged": {"source.jsonl": staged_key},
                        "collection": "partial-coll",
                        "replace": True,
                        "published_by_id": "first",
                        "published_by_is_admin": False,
                        "published_via": "user",
                    },
                ),
                scope=Scope.shared(),
                storage=mem_shared.ctx.storage,
                queue=q2,
                db_pool=mem_shared.app.state.db_pool,
                started_at=time.monotonic(),
            )
        )
        assert q2.updates[-1].get("status") == "done", q2.updates
        [src] = [s for s in _list_sources(mem_shared.as_("first")) if s["collection"] == "partial-coll"]
        assert src["can_delete"] is True
        assert (
            _delete_source(
                mem_shared.as_("first"),
                collection="partial-coll",
                revision=src["revision"],
                provider=FIXTURE_PROVIDER_ID,
            ).status_code
            == 200
        )
    finally:
        clear_asset_publishers()


def test_concurrent_write_race_during_publish_is_refused_without_overwriting(mem_shared: Uploads, monkeypatch):
    """If another user writes a target key after occupancy list_prefix but before _write runs,
    may_write refuses the publish without overwriting their bytes or taking ownership."""
    from tests.core.assets.fixture_provider.provider import FIXTURE_PROVIDER_ID
    from tests.core.assets.fixture_provider.publisher import (
        fixture_source_bytes,
        register_fixture_publisher,
    )

    from ada.comms.rest import replacing as replacing_mod
    from ada.comms.rest.formats.asset_publish import _run_asset_publish
    from ada.comms.rest.queue import Job

    class _RecordingQueue:
        def __init__(self) -> None:
            self.updates: list[dict] = []

        async def update(self, _job_id: str, **kw):
            self.updates.append(kw)

    clear_asset_publishers()
    register_fixture_publisher()
    try:
        staged_key = f"{staging_prefix('race-1')}source.jsonl"
        mem_shared.job_writes(fixture_source_bytes(), staged_key)

        orig_write_key = replacing_mod.write_published_key
        raced_key: list[str] = []

        async def race_before_first_write(storage, pool, actor, scope, key, data, **kw):
            if not raced_key:
                raced_key.append(key)
                # Another user concurrently uploads the exact same key after occupancy scan.
                written = await storage.put_bytes(scope, key, b"first-users-bytes")
                await replacing_mod.record_upload(storage, pool, "first", scope, key, written)
            return await orig_write_key(storage, pool, actor, scope, key, data, **kw)

        monkeypatch.setattr(replacing_mod, "write_published_key", race_before_first_write)
        q = _RecordingQueue()
        asyncio.run(
            _run_asset_publish(
                job=Job(
                    job_id="race-job",
                    status="running",
                    source_key=f"_synthetic/asset_publish/{FIXTURE_PROVIDER_ID}/race-job",
                    target_format="asset_publish",
                    derived_key=f"_derived/assets/_publish/{FIXTURE_PROVIDER_ID}/race-job/summary.json",
                    scope_kind="shared",
                    scope_id=None,
                    conversion_options={
                        "provider": FIXTURE_PROVIDER_ID,
                        "staged": {"source.jsonl": staged_key},
                        "collection": "race-coll",
                        "replace": False,
                        "published_by_id": "second",
                        "published_by_is_admin": False,
                        "published_via": "user",
                    },
                ),
                scope=Scope.shared(),
                storage=mem_shared.ctx.storage,
                queue=q,
                db_pool=mem_shared.app.state.db_pool,
                started_at=time.monotonic(),
            )
        )
        assert q.updates[-1].get("status") == "error", q.updates
        assert len(raced_key) == 1
        target_key = raced_key[0]
        assert mem_shared.bytes(target_key) == b"first-users-bytes"
        assert mem_shared.app.state.db_pool.rows[("shared", target_key)][1] == "first"

        # Parse collection/subject/revision from target_key and verify second cannot delete it.
        _, coll, subj, rev, _ = target_key.split("/", 4)
        assert _unpublish(mem_shared.as_("second"), subj, collection=coll, revision=rev).status_code == 403
    finally:
        clear_asset_publishers()


def test_worker_without_db_pool_warns_on_fresh_publish_and_refuses_non_admin_replace(plain: Uploads):
    """A worker running without a DB pool warns explicitly on a fresh user publish and refuses
    non-admin replace=True with a clear message naming the missing database pool."""
    import gzip
    import json

    from tests.core.assets.fixture_provider.provider import FIXTURE_PROVIDER_ID
    from tests.core.assets.fixture_provider.publisher import (
        fixture_source_bytes,
        register_fixture_publisher,
    )

    from ada.comms.rest.formats.asset_publish import _run_asset_publish
    from ada.comms.rest.queue import Job

    class _RecordingQueue:
        def __init__(self) -> None:
            self.updates: list[dict] = []

        async def update(self, _job_id: str, **kw):
            self.updates.append(kw)

    clear_asset_publishers()
    register_fixture_publisher()
    try:
        s1 = f"{staging_prefix('nodb-1')}source.jsonl"
        plain.job_writes(fixture_source_bytes(), s1)
        summary_key = f"_derived/assets/_publish/{FIXTURE_PROVIDER_ID}/nodb-1/summary.json"
        q1 = _RecordingQueue()
        asyncio.run(
            _run_asset_publish(
                job=Job(
                    job_id="nodb-1",
                    status="running",
                    source_key=f"_synthetic/asset_publish/{FIXTURE_PROVIDER_ID}/nodb-1",
                    target_format="asset_publish",
                    derived_key=summary_key,
                    scope_kind="shared",
                    scope_id=None,
                    conversion_options={
                        "provider": FIXTURE_PROVIDER_ID,
                        "staged": {"source.jsonl": s1},
                        "collection": "nodb-coll",
                        "replace": False,
                        "published_by_id": "first",
                        "published_by_is_admin": False,
                        "published_via": "user",
                    },
                ),
                scope=Scope.shared(),
                storage=plain.ctx.storage,
                queue=q1,
                db_pool=None,
                started_at=time.monotonic(),
            )
        )
        assert q1.updates[-1].get("status") == "done", q1.updates
        raw_summary = plain.bytes(summary_key)
        summary = json.loads(gzip.decompress(raw_summary) if raw_summary[:2] == b"\x1f\x8b" else raw_summary)
        assert any(
            "DATABASE_URL" in w and "uploader was not recorded" in w for w in summary.get("warnings", [])
        ), summary

        # Non-admin replace=True without DB pool is refused with a clear database-pool reason.
        s2 = f"{staging_prefix('nodb-2')}source.jsonl"
        plain.job_writes(fixture_source_bytes(), s2)
        q2 = _RecordingQueue()
        asyncio.run(
            _run_asset_publish(
                job=Job(
                    job_id="nodb-2",
                    status="running",
                    source_key=f"_synthetic/asset_publish/{FIXTURE_PROVIDER_ID}/nodb-2",
                    target_format="asset_publish",
                    derived_key=f"_derived/assets/_publish/{FIXTURE_PROVIDER_ID}/nodb-2/summary.json",
                    scope_kind="shared",
                    scope_id=None,
                    conversion_options={
                        "provider": FIXTURE_PROVIDER_ID,
                        "staged": {"source.jsonl": s2},
                        "collection": "nodb-coll",
                        "replace": True,
                        "published_by_id": "first",
                        "published_by_is_admin": False,
                        "published_via": "user",
                    },
                ),
                scope=Scope.shared(),
                storage=plain.ctx.storage,
                queue=q2,
                db_pool=None,
                started_at=time.monotonic(),
            )
        )
        assert q2.updates[-1].get("status") == "error", q2.updates
        assert "database" in (q2.updates[-1].get("error") or "").lower()
    finally:
        clear_asset_publishers()


@pytest.mark.parametrize("fixture_name", ["mem_shared", "shared_pg"])
def test_deleting_asset_or_source_forgets_upload_rows_so_same_etag_restore_stays_unowned(
    request, fixture_name, monkeypatch
):
    """Deleting a published asset or source removes its stored_file_uploads rows so a subsequent
    unrecorded/service restore with identical content-hash ETags cannot match stale rows."""
    site: Uploads = request.getfixturevalue(fixture_name)

    # Simulate content-MD5 ETags (as on S3/Garage): identical bytes produce the identical ETag.
    import hashlib

    orig_head = site.ctx.storage.head
    orig_list_prefix = site.ctx.storage.list_prefix
    orig_put_bytes = site.ctx.storage.put_bytes

    async def md5_put(scope, key, data, **kw):
        await orig_put_bytes(scope, key, data, **kw)
        return {"e_tag": f'"{hashlib.md5(data).hexdigest()}"'}

    async def md5_head(scope, key):
        res = await orig_head(scope, key)
        if res is None:
            return None
        data = await site.ctx.storage.get_bytes(scope, key)
        return {**res, "e_tag": f'"{hashlib.md5(data).hexdigest()}"'}

    async def md5_list_prefix(scope, prefix):
        from dataclasses import replace

        entries = await orig_list_prefix(scope, prefix)
        out = []
        for e in entries:
            data = await site.ctx.storage.get_bytes(scope, e.key)
            out.append(replace(e, e_tag=f'"{hashlib.md5(data).hexdigest()}"'))
        return out

    monkeypatch.setattr(site.ctx.storage, "put_bytes", md5_put)
    monkeypatch.setattr(site.ctx.storage, "head", md5_head)
    monkeypatch.setattr(site.ctx.storage, "list_prefix", md5_list_prefix)

    # 1. Upload & unpublish one asset, then restore identical bytes via unrecorded job write.
    _upload_asset(site.as_("first"), "part-a", blob=b"identical-a")
    assert _unpublish(site.as_("first"), "part-a").status_code == 200
    _seed_legacy_asset(site, "part-a", blob=b"identical-a")
    assert _list_sources(site.as_("first"))[0]["can_delete"] is False
    assert _unpublish(site.as_("first"), "part-a").status_code == 403
    assert _unpublish(site.as_("admin", admin=True), "part-a").status_code == 200

    # 2. Upload & delete a whole source, then restore identical bytes via unrecorded job write.
    _upload_asset(site.as_("first"), "part-b", blob=b"identical-b")
    assert _delete_source(site.as_("first")).status_code == 200
    _seed_legacy_asset(site, "part-b", blob=b"identical-b")
    assert _list_sources(site.as_("first"))[0]["can_delete"] is False
    assert _delete_source(site.as_("first")).status_code == 403


@pytest.mark.parametrize("fixture_name", ["mem_shared", "shared_pg"])
def test_worker_replace_falls_back_to_users_table_when_is_admin_flag_is_absent(request, fixture_name):
    """During a rolling upgrade where an older API pod omits published_by_is_admin, the worker
    checks users.is_admin: True allows admin replace, False or missing fails closed."""
    from tests.core.assets.fixture_provider.provider import FIXTURE_PROVIDER_ID
    from tests.core.assets.fixture_provider.publisher import (
        fixture_source_bytes,
        register_fixture_publisher,
    )

    from ada.comms.rest.formats.asset_publish import _run_asset_publish
    from ada.comms.rest.queue import Job

    site: Uploads = request.getfixturevalue(fixture_name)
    pool = site.app.state.db_pool

    class _RecordingQueue:
        def __init__(self) -> None:
            self.updates: list[dict] = []

        async def update(self, _job_id: str, **kw):
            self.updates.append(kw)

    def _set_user_admin(sub: str, is_admin: bool) -> None:
        if isinstance(pool, _FakeUploadPool):
            pool.admins[sub] = is_admin
        else:
            site.run(dbm.upsert_user, pool, sub, f"{sub}@example.invalid", sub, is_admin=is_admin)

    def _run_legacy_replace(job_id: str, staging_id: str, sub: str) -> list[dict]:
        staged_key = f"{staging_prefix(staging_id)}source.jsonl"
        site.job_writes(fixture_source_bytes(), staged_key)
        q = _RecordingQueue()
        site.run(
            _run_asset_publish,
            job=Job(
                job_id=job_id,
                status="running",
                source_key=f"_synthetic/asset_publish/{FIXTURE_PROVIDER_ID}/{job_id}",
                target_format="asset_publish",
                derived_key=f"_derived/assets/_publish/{FIXTURE_PROVIDER_ID}/{job_id}/summary.json",
                scope_kind="shared",
                scope_id=None,
                conversion_options={
                    "provider": FIXTURE_PROVIDER_ID,
                    "staged": {"source.jsonl": staged_key},
                    "collection": "roll-coll",
                    "replace": True,
                    "published_by_id": sub,
                    "published_via": "user",
                    # Deliberately omit published_by_is_admin to simulate an older API pod.
                },
            ),
            scope=Scope.shared(),
            storage=site.ctx.storage,
            queue=q,
            db_pool=pool,
            started_at=time.monotonic(),
        )
        return q.updates

    clear_asset_publishers()
    register_fixture_publisher()
    try:
        # Initial publish by first.
        s0 = f"{staging_prefix('roll-0')}source.jsonl"
        site.job_writes(fixture_source_bytes(), s0)
        q0 = _RecordingQueue()
        site.run(
            _run_asset_publish,
            job=Job(
                job_id="roll-0",
                status="running",
                source_key=f"_synthetic/asset_publish/{FIXTURE_PROVIDER_ID}/roll-0",
                target_format="asset_publish",
                derived_key=f"_derived/assets/_publish/{FIXTURE_PROVIDER_ID}/roll-0/summary.json",
                scope_kind="shared",
                scope_id=None,
                conversion_options={
                    "provider": FIXTURE_PROVIDER_ID,
                    "staged": {"source.jsonl": s0},
                    "collection": "roll-coll",
                    "replace": False,
                    "published_by_id": "first",
                    "published_by_is_admin": False,
                    "published_via": "user",
                },
            ),
            scope=Scope.shared(),
            storage=site.ctx.storage,
            queue=q0,
            db_pool=pool,
            started_at=time.monotonic(),
        )
        assert q0.updates[-1].get("status") == "done", q0.updates

        # Missing user row -> fails closed.
        assert _run_legacy_replace("roll-missing", "rm-1", "ghost")[-1].get("status") == "error"

        # Non-admin user row -> fails closed.
        _set_user_admin("second", False)
        assert _run_legacy_replace("roll-nonadmin", "rm-2", "second")[-1].get("status") == "error"

        # Admin user row -> succeeds during rolling upgrade.
        _set_user_admin("boss", True)
        u_admin = _run_legacy_replace("roll-admin", "rm-3", "boss")
        assert u_admin[-1].get("status") == "done", u_admin
    finally:
        clear_asset_publishers()
