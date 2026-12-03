"""Procedural cell models: API CRUD + revision concurrency + validation.

* No-DB path tests (always run): without a database (a local viewer) the models
  are storage files (``procedural_store``) and compile in-process; the doc
  validator and key conventions work standalone.
* Live-Postgres tests (skipped unless ``ADA_TEST_POSTGRES_URL`` is set):
  migration 022 applies, CRUD round-trips, optimistic concurrency conflicts.
"""

from __future__ import annotations

import os
import pathlib
import tempfile

import pytest

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-storage-"))

from fastapi.testclient import TestClient  # noqa: E402

import ada.comms.rest.db as dbm  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)
from ada.comms.rest.converter import is_hidden_key  # noqa: E402
from ada.comms.rest.procedural import (  # noqa: E402
    doc_content_hash,
    procedural_glb_key,
    procedural_log_key,
    procedural_preview_glb_key,
    validate_doc,
)

POSTGRES_URL = os.environ.get("ADA_TEST_POSTGRES_URL", "").strip()
needs_postgres = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="ADA_TEST_POSTGRES_URL not set; skipping live Postgres tests",
)


def _settings(tmp_path: pathlib.Path, database_url: str = "") -> Settings:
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
        auth=AuthConfig(
            enabled=False,
            issuer="",
            client_id="",
            audience="",
            admin_group="",
            cli_token_secret="",
        ),
        database_url=database_url,
    )


# ── standalone helpers ───────────────────────────────────────────────


def test_procedural_glb_key_shape():
    key = procedural_glb_key("abc-123", 4)
    assert key == "_procedural/abc-123/r4.glb"
    assert is_hidden_key(key)


def test_preview_glb_key_and_hash():
    # The preview key is content-hashed (not revision-stamped) and hidden.
    h = doc_content_hash({"spaces": [{"NAME": "C1"}], "engine": "adapy-default"})
    key = procedural_preview_glb_key("abc-123", h)
    assert key == f"_procedural/abc-123/preview/{h}.glb"
    assert is_hidden_key(key)
    # Stable across key order; changes with content; non-default engine + detail
    # get distinct keys so previews never collide.
    assert doc_content_hash({"a": 1, "b": 2}) == doc_content_hash({"b": 2, "a": 1})
    assert doc_content_hash({"a": 1}) != doc_content_hash({"a": 2})
    assert procedural_preview_glb_key("m", h, "raw-box") != procedural_preview_glb_key("m", h)
    assert procedural_preview_glb_key("m", h, None, "detail").endswith("_detail.glb")


def test_procedural_log_key_is_glb_sibling():
    # The log key is the GLB key with .log swapped for .glb, so it covers every
    # variant (committed / detail / engine-suffixed / preview) with one rule.
    assert procedural_log_key("_procedural/abc-123/r4.glb") == "_procedural/abc-123/r4.log"
    assert procedural_log_key(procedural_glb_key("m", 2, "raw-box")).endswith(".log")
    assert not procedural_log_key(procedural_glb_key("m", 2, "raw-box")).endswith(".glb")
    h = doc_content_hash({"spaces": []})
    assert procedural_log_key(procedural_preview_glb_key("m", h)) == f"_procedural/m/preview/{h}.log"
    # A non-.glb key (defensive) just gains the .log suffix.
    assert procedural_log_key("_procedural/m/weird") == "_procedural/m/weird.log"


def test_validate_doc_normalizes():
    doc = {"spaces": [{"NAME": "Cell1", "X": 0, "Y": 0, "Z": 0, "DX": 5, "DY": 5, "DZ": 3}]}
    out = validate_doc(doc)
    assert out["spaces"][0]["NAME"] == "Cell1"
    assert out["spaces"][0]["DX"] == 5.0
    assert out["equipments"] == []


def test_validate_doc_roundtrips_blueprint_options():
    out = validate_doc({"spaces": [], "blueprint": {"reinforce_internal_walls": True}})
    assert out["blueprint"] == {"reinforce_internal_walls": True}
    with pytest.raises(ValueError):
        validate_doc({"spaces": [], "blueprint": "nope"})


def test_validate_doc_rejects_bad_input():
    with pytest.raises(ValueError):
        validate_doc({"spaces": [{"X": 0}]})  # NAME missing
    with pytest.raises(ValueError):
        validate_doc({"spaces": "nope"})


def test_validate_doc_roundtrips_instance_metadata():
    # User-defined extended metadata on a topology instance survives commit
    # (so the DB holds it), untouched — the compiler ignores it.
    meta = {"owner": "ka", "criticality": 3, "tags": ["load-bearing"]}
    out = validate_doc(
        {"spaces": [{"NAME": "C1", "X": 0, "Y": 0, "Z": 0, "DX": 5, "DY": 5, "DZ": 3, "METADATA": meta}]}
    )
    assert out["spaces"][0]["METADATA"] == meta


# ── no-DB API path ───────────────────────────────────────────────────


@pytest.fixture
def app_client(tmp_path: pathlib.Path):
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        yield client


def test_models_are_storage_files_without_a_db(app_client: TestClient, tmp_path: pathlib.Path):
    """A local viewer (no DATABASE_URL) keeps each model as _procedural/<id>/model.json,
    with the same CRUD and optimistic concurrency as the postgres path."""
    base = "/api/scopes/shared/procedural-models"
    assert app_client.get(base).json() == {"models": []}
    r = app_client.post(base, json={"name": "decks/level-3"})
    assert r.status_code == 201, r.text
    model = r.json()
    model_id = model["id"]
    assert model["revision"] == 0 and model["doc"]["spaces"] == []
    assert model["engine"] == "adapy-default"
    stored = tmp_path / "shared" / "_procedural" / model_id / "model.json"
    assert stored.is_file()
    # Hidden from the file browser, like the model's artifacts.
    assert is_hidden_key(f"_procedural/{model_id}/model.json")
    files = app_client.get("/api/scopes/shared/files").json()
    assert not any("model.json" in str(f) for f in files.get("files", files))

    assert app_client.post(base, json={"name": "decks/level-3"}).status_code == 409
    assert [m["id"] for m in app_client.get(base).json()["models"]] == [model_id]

    doc = {"spaces": [{"NAME": "Cell1", "X": 0, "Y": 0, "Z": 0, "DX": 5, "DY": 5, "DZ": 3}], "engine": "raw-box"}
    r = app_client.put(f"{base}/{model_id}", json={"doc": doc, "base_revision": 0})
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == 1
    r = app_client.put(f"{base}/{model_id}", json={"doc": doc, "base_revision": 0})
    assert r.status_code == 409 and r.json()["detail"]["current_revision"] == 1
    assert (
        app_client.put(f"{base}/{model_id}", json={"doc": {"spaces": [{"X": 1}]}, "base_revision": 1}).status_code
        == 422
    )
    got = app_client.get(f"{base}/{model_id}").json()
    assert got["revision"] == 1 and got["doc"]["spaces"][0]["NAME"] == "Cell1"
    # The routing header is mirrored from the doc, as postgres does.
    assert app_client.get(base).json()["models"][0]["engine"] == "raw-box"

    other = app_client.post(base, json={"name": "other"}).json()
    assert app_client.patch(f"{base}/{model_id}/name", json={"name": "other"}).status_code == 409
    assert app_client.patch(f"{base}/{model_id}/name", json={"name": "decks/level-4"}).json()["name"] == "decks/level-4"
    # Malformed ids and other scopes are not found, never a 500.
    assert app_client.get(f"{base}/x").status_code == 404
    assert app_client.get(f"/api/scopes/user:me/procedural-models/{model_id}").status_code == 404

    log = f"{base}/{model_id}/compile-log"
    assert app_client.get(log).status_code == 400
    assert app_client.get(log, params={"key": f"_procedural/{model_id}/r1.glb"}).text == ""
    assert app_client.get(f"{base}/x/compile-log", params={"key": "_procedural/x/r1.glb"}).status_code == 404

    assert app_client.delete(f"{base}/{model_id}").status_code == 200
    assert app_client.get(f"{base}/{model_id}").status_code == 404
    assert [m["id"] for m in app_client.get(base).json()["models"]] == [other["id"]]


def _wait_job(client: TestClient, job_id: str, timeout: float = 120.0) -> dict:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = client.get(f"/api/convert/{job_id}").json()
        if status["status"] in ("done", "error", "cancelled"):
            return status
        time.sleep(0.2)
    raise AssertionError(f"job {job_id} did not finish: {status}")


def test_compile_runs_in_process_without_a_queue(app_client: TestClient, tmp_path: pathlib.Path, raw_box_engine):
    """No queue: the compile is the worker's procedural_build handler, run in this
    process on the model row the route read (local_jobs.start_procedural_build)."""
    base = "/api/scopes/shared/procedural-models"
    model_id = app_client.post(base, json={"name": "local-compile"}).json()["id"]
    doc = {"spaces": [{"NAME": "Cell1", "X": 0, "Y": 0, "Z": 0, "DX": 5, "DY": 5, "DZ": 3}]}
    app_client.put(f"{base}/{model_id}", json={"doc": doc, "base_revision": 0})

    r = app_client.post(f"{base}/{model_id}/compile", params={"engine": raw_box_engine})
    assert r.status_code == 200, r.text
    started = r.json()
    assert started["job_id"].startswith("local-") and started["cached"] is False
    status = _wait_job(app_client, started["job_id"])
    assert status["status"] == "done", status
    glb = tmp_path / "shared" / pathlib.PurePosixPath(started["derived_key"])
    assert glb.is_file() and glb.stat().st_size > 0
    # The run's log is there, under the run's id.
    log = app_client.get(f"{base}/{model_id}/compile-log", params={"run": started["job_id"]})
    assert "ok" in log.text
    # Compiled once: the next compile of the same revision is the cached artifact.
    again = app_client.post(f"{base}/{model_id}/compile", params={"engine": raw_box_engine}).json()
    assert again == {"job_id": None, "derived_key": started["derived_key"], "cached": True}

    # A preview (the uncommitted doc) compiles the same way, without a revision.
    preview_doc = {
        **doc,
        "spaces": [*doc["spaces"], {"NAME": "Cell2", "X": 5, "Y": 0, "Z": 0, "DX": 5, "DY": 5, "DZ": 3}],
    }
    r = app_client.post(
        f"{base}/{model_id}/compile-preview", params={"engine": raw_box_engine}, json={"doc": preview_doc}
    )
    assert r.status_code == 200, r.text
    assert _wait_job(app_client, r.json()["job_id"])["status"] == "done"
    assert app_client.get(f"{base}/{model_id}").json()["revision"] == 1


def test_a_local_compile_is_bound_to_the_file_catalogs_fingerprint(
    app_client: TestClient, tmp_path: pathlib.Path, monkeypatch, raw_box_engine
):
    """An in-process build with no pool resolves equipment from the scope's catalog FILES
    (catalog_store.py), so it binds its artifact to the fingerprint the route took of
    them: a catalog edit then makes the cached GLB stale, as with postgres."""
    from ada.comms.rest.procedural import procedural_catalog_fp_key
    from ada.comms.rest.routes import procedural_models as routes

    async def _fp(pool, scope_obj, doc, store=None):
        assert store is not None  # the file catalogs
        return "catalog-fp-1"

    monkeypatch.setattr(routes, "catalog_fingerprint_for", _fp)
    base = "/api/scopes/shared/procedural-models"
    model_id = app_client.post(base, json={"name": "catalog-fp"}).json()["id"]
    doc = {"spaces": [{"NAME": "Cell1", "X": 0, "Y": 0, "Z": 0, "DX": 5, "DY": 5, "DZ": 3}]}
    app_client.put(f"{base}/{model_id}", json={"doc": doc, "base_revision": 0})
    started = app_client.post(f"{base}/{model_id}/compile", params={"engine": raw_box_engine}).json()
    assert _wait_job(app_client, started["job_id"])["status"] == "done"
    assert (tmp_path / "shared" / pathlib.PurePosixPath(started["derived_key"])).is_file()
    sidecar = tmp_path / "shared" / pathlib.PurePosixPath(procedural_catalog_fp_key(started["derived_key"]))
    assert sidecar.read_text() == "catalog-fp-1"
    # The cached GLB is current for that catalog state...
    assert app_client.post(f"{base}/{model_id}/compile", params={"engine": raw_box_engine}).json()["cached"] is True

    async def _fp2(pool, scope_obj, doc, store=None):
        return "catalog-fp-2"

    # ...and stale once the catalog changed.
    monkeypatch.setattr(routes, "catalog_fingerprint_for", _fp2)
    assert app_client.post(f"{base}/{model_id}/compile", params={"engine": raw_box_engine}).json()["cached"] is False


def test_the_local_transport_compiles_with_the_routes_pool(monkeypatch):
    """A server with a database but no queue compiles in-process WITH its pool, so the
    build resolves the catalogs the route fingerprinted."""
    from ada.comms.rest import job_transport, local_jobs
    from ada.comms.rest.job_transport import JobRequest, LocalJobTransport
    from ada.comms.rest.scope import Scope

    seen: dict = {}

    def _start(**kwargs):
        seen.update(kwargs)
        return local_jobs.LocalJob(
            job_id="local-x", plugin_id="procedural_build", scope_kind="shared", scope_id=None, derived_key="k"
        )

    monkeypatch.setattr(job_transport.local_jobs, "start_procedural_build", _start)
    transport = LocalJobTransport(object())  # type: ignore[arg-type]
    pool = object()
    transport._submit_procedural_build(
        JobRequest(
            source_key="s",
            target_format="procedural_build",
            scope=Scope.shared(),
            feature="procedural_build",
            derived_key="k",
            inprocess_inputs={"model_row": {"id": "m"}, "db_pool": pool},
        )
    )
    assert seen["db_pool"] is pool and seen["model_row"] == {"id": "m"}


def test_a_queued_server_without_a_db_keeps_procedural_models_503(app_client: TestClient, monkeypatch):
    """The file store is for a server that also compiles what it stores. With a queue the
    workers read models from postgres, so without one the routes stay 503 as before."""
    from ada.comms.rest.procedural_store import FileProceduralStore, procedural_store
    from ada.comms.rest.queue import JobQueue

    assert procedural_store(None, object(), local=False) is None
    assert isinstance(procedural_store(None, object(), local=True), FileProceduralStore)
    monkeypatch.setattr(JobQueue, "enabled", property(lambda self: True))
    base = "/api/scopes/shared/procedural-models"
    assert app_client.get(base).status_code == 503
    assert app_client.post(base, json={"name": "x"}).status_code == 503


def test_a_failed_local_compile_says_why(app_client: TestClient):
    base = "/api/scopes/shared/procedural-models"
    model_id = app_client.post(base, json={"name": "no-engine"}).json()["id"]
    r = app_client.post(f"{base}/{model_id}/compile", params={"engine": "not-installed-here"})
    status = _wait_job(app_client, r.json()["job_id"])
    assert status["status"] == "error"
    assert "not-installed-here" in (status["error"] or "")


def test_procedural_stats_key_shape():
    from ada.comms.rest.procedural import (
        procedural_stats_key,
        procedural_stats_xlsx_key,
    )

    glb = procedural_glb_key("abc-123", 4)
    assert procedural_stats_key(glb) == "_procedural/abc-123/r4.stats.json"
    assert procedural_stats_xlsx_key(glb) == "_procedural/abc-123/r4.stats.xlsx"
    # Preview + engine-suffixed variants derive their sibling from whatever key was written.
    assert procedural_stats_key("_procedural/x/preview/deadbeef.glb") == "_procedural/x/preview/deadbeef.stats.json"


def test_compile_preview_validates_before_the_model(app_client: TestClient):
    # The preview endpoint validates the body up front (a preview carries the
    # doc inline), so a bad/missing doc fails fast; a valid doc for a model
    # that does not exist is then 404.
    base = "/api/scopes/shared/procedural-models/x/compile-preview"
    assert app_client.post(base, json={}).status_code == 400  # no doc
    assert app_client.post(base, json={"doc": {"spaces": "nope"}}).status_code == 422  # invalid
    good = {"doc": {"spaces": [{"NAME": "C1", "X": 0, "Y": 0, "Z": 0, "DX": 5, "DY": 5, "DZ": 3}]}}
    assert app_client.post(base, json=good).status_code == 404  # valid, but no such model


def test_templates_endpoint_needs_no_db(app_client: TestClient):
    # Templates are what the worker that would build them announces, not DB rows. A
    # queue-less server compiles in-process, so it announces its own: the built-ins.
    from ada.topo_model import procedural_template_specs

    r = app_client.get("/api/scopes/shared/procedural-templates")
    assert r.status_code == 200, r.text
    assert {t["id"] for t in r.json()["templates"]} == {s["slug"] for s in procedural_template_specs()}


def test_builtin_template_specs_are_announced():
    # The base worker advertises the adapy-default demos from this registry.
    from ada.topo_model import procedural_template_specs

    specs = {s["slug"]: s for s in procedural_template_specs()}
    assert "adapy:steel-demo" in specs
    assert "adapy:topside-jacket" in specs
    for s in specs.values():
        assert s["engine"] == "adapy-default"
        assert isinstance(s["doc"], dict) and s["doc"].get("spaces") is not None


def test_equipment_types_listed_without_queue(app_client: TestClient):
    """A local viewer is its own worker: the built-in archetypes are listed, and the
    scope's (seeded) file catalog over them - see test_local_catalogs.py."""
    r = app_client.get("/api/scopes/shared/procedural-models/equipment-types")
    assert r.status_code == 200
    slugs = {t["slug"] for t in r.json()["equipment_types"]}
    assert {"box", "pump", "tank"} <= slugs


# ── live-Postgres API path ───────────────────────────────────────────


@pytest.fixture
def pg_client(tmp_path: pathlib.Path):
    app = create_app(_settings(tmp_path, database_url=POSTGRES_URL))
    with TestClient(app) as client:
        yield client


@needs_postgres
def test_crud_roundtrip_and_revision_conflict(pg_client: TestClient):
    # create
    r = pg_client.post("/api/scopes/shared/procedural-models", json={"name": "crud-model"})
    assert r.status_code == 201, r.text
    model = r.json()
    model_id = model["id"]
    assert model["revision"] == 0
    try:
        # duplicate name -> 409
        assert pg_client.post("/api/scopes/shared/procedural-models", json={"name": "crud-model"}).status_code == 409

        # listed
        listing = pg_client.get("/api/scopes/shared/procedural-models").json()["models"]
        assert any(m["id"] == model_id for m in listing)

        # commit a doc
        doc = {"spaces": [{"NAME": "Cell1", "X": 0, "Y": 0, "Z": 0, "DX": 5, "DY": 5, "DZ": 3}]}
        r = pg_client.put(f"/api/scopes/shared/procedural-models/{model_id}", json={"doc": doc, "base_revision": 0})
        assert r.status_code == 200, r.text
        assert r.json()["revision"] == 1

        # stale base_revision -> 409 with current_revision
        r = pg_client.put(f"/api/scopes/shared/procedural-models/{model_id}", json={"doc": doc, "base_revision": 0})
        assert r.status_code == 409
        assert r.json()["detail"]["current_revision"] == 1

        # invalid doc -> 422
        r = pg_client.put(
            f"/api/scopes/shared/procedural-models/{model_id}",
            json={"doc": {"spaces": [{"X": 1}]}, "base_revision": 1},
        )
        assert r.status_code == 422

        # fetch carries the committed doc
        got = pg_client.get(f"/api/scopes/shared/procedural-models/{model_id}").json()
        assert got["revision"] == 1
        assert got["doc"]["spaces"][0]["NAME"] == "Cell1"

        # wrong scope -> 404
        assert pg_client.get(f"/api/scopes/user:me/procedural-models/{model_id}").status_code == 404

        # compile without NATS runs in-process from the row (local_jobs.start_procedural_build)
        r = pg_client.post(f"/api/scopes/shared/procedural-models/{model_id}/compile")
        assert r.status_code == 200, r.text
        assert r.json()["job_id"].startswith("local-")

        # compile-log: the key query param is required, must belong to the model's
        # hidden prefix, and a missing log returns an empty 200 (not an error).
        log_base = f"/api/scopes/shared/procedural-models/{model_id}/compile-log"
        assert pg_client.get(log_base).status_code == 400  # no key
        assert pg_client.get(log_base, params={"key": "_procedural/other/r1.glb"}).status_code == 400
        # A revision that is never compiled: the in-process compile started above may
        # already have persisted r1's log by now, so r1 cannot stand for "no log".
        r = pg_client.get(log_base, params={"key": f"_procedural/{model_id}/r999.glb"})
        assert r.status_code == 200, r.text
        assert r.headers["content-type"].startswith("text/plain")
        assert r.text == ""  # nothing compiled for that revision -> no log persisted
    finally:
        assert pg_client.delete(f"/api/scopes/shared/procedural-models/{model_id}").status_code == 200
    # archived models disappear from list + get
    assert pg_client.get(f"/api/scopes/shared/procedural-models/{model_id}").status_code == 404


@needs_postgres
def test_compile_cached_short_circuit(pg_client: TestClient, tmp_path: pathlib.Path):
    r = pg_client.post("/api/scopes/shared/procedural-models", json={"name": "cached-model"})
    assert r.status_code == 201, r.text
    model_id = r.json()["id"]
    try:
        # seed the model's stored compile of revision 0 (GLB + the sidecar naming the
        # doc it was compiled from) in the app's local storage root
        import json

        from ada.comms.rest.procedural import (
            compiled_meta,
            doc_content_hash,
            procedural_compiled_glb_key,
            procedural_compiled_meta_key,
        )

        doc = pg_client.get(f"/api/scopes/shared/procedural-models/{model_id}").json()["doc"]
        key = procedural_compiled_glb_key(model_id)
        target = tmp_path / "shared" / key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"glTF-fake")
        meta = compiled_meta(doc_hash=doc_content_hash(doc), revision=0, issued_at=1.0)
        (tmp_path / "shared" / procedural_compiled_meta_key(key)).write_text(json.dumps(meta))

        r = pg_client.post(f"/api/scopes/shared/procedural-models/{model_id}/compile")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["cached"] is True
        assert body["job_id"] is None
        assert body["derived_key"] == key
    finally:
        pg_client.delete(f"/api/scopes/shared/procedural-models/{model_id}")


@needs_postgres
@pytest.mark.asyncio
async def test_db_helpers_direct():
    pool = await dbm.init_pool(POSTGRES_URL)
    assert pool is not None
    try:
        row = await dbm.create_procedural_model(
            pool, scope_kind="user", scope_id="test-sub", name="direct-model", created_by="test-sub"
        )
        assert row is not None and row["revision"] == 0
        model_id = row["id"]

        # same name other scope is fine
        row2 = await dbm.create_procedural_model(
            pool, scope_kind="user", scope_id="other-sub", name="direct-model", created_by="other-sub"
        )
        assert row2 is not None

        new_rev = await dbm.update_procedural_model_doc(pool, model_id, {"spaces": []}, 0)
        assert new_rev == 1
        assert await dbm.update_procedural_model_doc(pool, model_id, {"spaces": []}, 0) is None

        assert await dbm.archive_procedural_model(pool, model_id) is True
        assert await dbm.archive_procedural_model(pool, model_id) is False
        assert await dbm.get_procedural_model(pool, model_id) is None
        await dbm.archive_procedural_model(pool, row2["id"])
    finally:
        await pool.close()


def test_validate_doc_strips_nulls_so_entities_reconstruct():
    """Regression: validate_doc must NOT re-inject explicit nulls. Topo* entities
    type several fields as ``float`` with a None DEFAULT (TopoOpening.X/Y/Z/... ,
    equipment coords); pydantic accepts None as a default but REJECTS an explicit
    None in the constructor. A null-injecting dump therefore made every downstream
    ``TopoOpening(**o)`` / ``TopoEquipment(**e)`` reconstruction on compile raise,
    silently dropping equipment/openings (cells rendered, equipment vanished)."""
    from ada.comms.rest.procedural import validate_doc
    from ada.topology.entities import TopoOpening

    op = TopoOpening(NAME="op1", SPACE_NAME="Cell1")
    # A raw dump carries explicit nulls for the None-default fields; sanity-check
    # that reconstructing from THAT would raise (the bug we are guarding against).
    with pytest.raises(Exception):
        TopoOpening(**op.model_dump(mode="json"))

    # A clean (import-shaped) doc goes in; validate_doc must NOT re-inject nulls
    # into what it returns for storage — else the next compile's reconstruction
    # of the stored doc raises and drops the entity.
    out = validate_doc({"spaces": [], "openings": [op.model_dump(mode="json", exclude_none=True)]})
    op_out = out["openings"][0]
    assert all(v is not None for v in op_out.values()), "validate_doc leaked a null"
    # Reconstructs cleanly (this is what the compile path does per entity).
    TopoOpening(**op_out)
