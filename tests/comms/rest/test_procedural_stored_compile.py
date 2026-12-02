"""ONE stored compile per procedural model (and variant), overwritten by every compile.

A compile used to land at a key stamped with what it was compiled from (``r{rev}.glb``,
``preview/{hash}.glb``, engine/detailing/option suffixes), so storage grew with every
revision, preview and knob change -- and a compile built in the BROWSER was never
stored at all, so a later server step that needs the stored compile found nothing.

These tests pin the replacement:

* every writer (worker, browser upload) overwrites ``_procedural/{id}/compiled….glb``;
* a ``.meta.json`` sidecar records the doc hash / revision / settings it was compiled
  from, and ``(revision, issued_at)`` orders writers so a late finisher never
  overwrites a newer compile;
* consumers detect a stale stored compile from that sidecar;
* the old per-revision objects are cleaned up.
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import tempfile
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-storage-"))

from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest import db as db_module  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)
from ada.comms.rest.procedural import (  # noqa: E402
    compile_fingerprint,
    compile_supersedes,
    compiled_current_for_revision,
    compiled_is_current,
    compiled_meta,
    doc_content_hash,
    is_legacy_compile_key,
    procedural_catalog_fp_key,
    procedural_compiled_glb_key,
    procedural_compiled_meta_key,
    procedural_compiled_variant_keys,
    procedural_glb_key,
    procedural_preview_glb_key,
    procedural_run_log_key,
    procedural_run_pointer_key,
    procedural_stats_key,
    procedural_structural_handoff_keys,
)
from ada.comms.rest.procedural_compiled import (  # noqa: E402
    STORED,
    SUPERSEDED,
    read_compiled_meta,
    store_compiled,
    sweep_legacy_compiles,
)

GLB = b"glTF" + b"\x02\x00\x00\x00" + b"\x00" * 16
DOC = {"spaces": [], "equipments": []}
# An edit of DOC (a different structural blueprint): a different document.
EDITED = {"spaces": [], "equipments": [], "blueprint_name": "none"}


# ── keys ──────────────────────────────────────────────────────────────


def test_one_key_per_model_and_variant():
    assert procedural_compiled_glb_key("m1") == "_procedural/m1/compiled.glb"
    assert procedural_compiled_glb_key("m1", "detail") == "_procedural/m1/compiled_detail.glb"
    assert procedural_compiled_glb_key("m1", "sim", detailed=True) == "_procedural/m1/compiled.det.glb"
    # The set is bounded: four variants, whatever revisions, previews or settings.
    assert len(set(procedural_compiled_variant_keys("m1"))) == 4
    assert procedural_compiled_meta_key("_procedural/m1/compiled.glb") == "_procedural/m1/compiled.meta.json"


def test_settings_are_in_the_fingerprint_not_the_key():
    h = doc_content_hash(DOC)
    base = compile_fingerprint(h)
    # adapy-default and "none" are spellings of the defaults.
    assert compile_fingerprint(h, engine="adapy-default", detailing="none") == base
    assert compile_fingerprint(h, engine="raw-box") != base
    assert compile_fingerprint(h, lod="detail") != base
    assert compile_fingerprint(h, detailing="adapy-default") != base
    a = compile_fingerprint(h, detailing="adapy-default", detailing_options={"x": {"overhang": 20}})
    b = compile_fingerprint(h, detailing="adapy-default", detailing_options={"x": {"overhang": 50}})
    assert a != b
    # Options without a detailing engine change nothing.
    assert compile_fingerprint(h, detailing_options={"x": {"overhang": 20}}) == base
    assert compile_fingerprint(doc_content_hash({"spaces": [{"NAME": "S"}]})) != base


def test_handoff_keys_are_per_compile():
    a = procedural_structural_handoff_keys("m1", "tok1")
    b = procedural_structural_handoff_keys("m1", "tok2")
    assert a != b
    assert a == ("_procedural/m1/structural/tok1.ifc", "_procedural/m1/structural/tok1.sections.json")
    assert procedural_structural_handoff_keys("m1", "../x")[0] == "_procedural/m1/structural/---x.ifc"


@pytest.mark.parametrize(
    "key",
    [
        procedural_glb_key("m1", 3),
        procedural_glb_key("m1", 3, "raw-box"),
        "_procedural/m1/r3_detail.glb",
        "_procedural/m1/r3.det-adapy-o1234abcd.glb",
        "_procedural/m1/r3.glb.catfp",
        "_procedural/m1/r3.glb.run",
        "_procedural/m1/r3.log",
        "_procedural/m1/r3.stats.json",
        "_procedural/m1/r3_detail.det-adapy.stats.xlsx",
        "_procedural/m1/r3.structural.ifc",
        "_procedural/m1/r3.raw-box.structural.sections.json",
        procedural_preview_glb_key("m1", "abcdef0123456789"),
        "_procedural/m1/preview/abcdef0123456789.stats.json",
    ],
)
def test_legacy_compile_keys_are_recognised(key):
    assert is_legacy_compile_key(key)


@pytest.mark.parametrize(
    "key",
    [
        "_procedural/m1/model.json",
        "_procedural/m1/source.xlsx",
        "_procedural/m1/compiled.glb",
        "_procedural/m1/compiled.meta.json",
        "_procedural/m1/compiled_detail.det.stats.json",
        "_procedural/m1/relocations.json",
        "_procedural/m1/r3.xlsx",  # an export, not a compile
        "_procedural/m1/r3.raw-box.xlsx",
        "_procedural/m1/r3.ifc",
        "_procedural/m1/r3_box.ifc",
        "_procedural/m1/r3.ifc.catfp",
        "_procedural/m1/r3.gxml",
        "_procedural/m1/runs/abc.log",
        "_procedural/_import/tok/source.xlsx",
        "_derived/a.step.glb",
    ],
)
def test_other_keys_are_never_legacy(key):
    assert not is_legacy_compile_key(key)


# ── ordering and staleness ────────────────────────────────────────────


def _meta(revision, issued_at, doc=DOC, **kw):
    return compiled_meta(doc_hash=doc_content_hash(doc), revision=revision, issued_at=issued_at, **kw)


def test_an_older_compile_never_overwrites_a_newer_one():
    stored = _meta(4, 100.0)
    assert compile_supersedes(stored, _meta(3, 500.0))  # older revision, however late
    assert compile_supersedes(stored, _meta(4, 50.0))  # same revision, asked for earlier
    assert not compile_supersedes(stored, _meta(4, 100.0))  # equal: last write wins
    assert not compile_supersedes(stored, _meta(4, 101.0))
    assert not compile_supersedes(stored, _meta(5, 1.0))
    assert not compile_supersedes(None, _meta(1, 1.0))


def test_consumers_detect_a_stale_compile():
    meta = _meta(2, 1.0)
    assert compiled_is_current(meta, doc_content_hash(DOC))
    assert not compiled_is_current(meta, doc_content_hash({"spaces": [{"NAME": "S"}]}))
    assert not compiled_is_current(None, doc_content_hash(DOC))
    # The listing's revision check: a compile of r2's committed doc is current at r2 only,
    # and a preview of an edited doc never is.
    assert compiled_current_for_revision(meta, 2)
    assert not compiled_current_for_revision(meta, 3)
    assert not compiled_current_for_revision(_meta(2, 1.0, preview=True), 2)


# ── store_compiled: overwrite, order, sidecars, cleanup ───────────────


class _Storage:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    async def exists(self, scope, key):
        return key in self.blobs

    async def get_bytes(self, scope, key):
        if key not in self.blobs:
            raise FileNotFoundError(key)
        return self.blobs[key]

    async def put_bytes(self, scope, key, data, content_encoding=None):
        self.blobs[key] = data

    async def delete(self, scope, key):
        if key not in self.blobs:
            raise FileNotFoundError(key)
        del self.blobs[key]

    async def delete_many(self, scope, keys):
        for k in keys:
            self.blobs.pop(k, None)
        return []

    async def list_prefix(self, scope, prefix):
        return [
            SimpleNamespace(key=k, size=len(v), last_modified=None)
            for k, v in self.blobs.items()
            if k.startswith(prefix)
        ]


def _run(coro):
    return asyncio.run(coro)


def test_every_compile_overwrites_the_one_key():
    s = _Storage()
    key = procedural_compiled_glb_key("m1")
    for rev in (1, 2, 3):
        assert _run(store_compiled(s, None, key, GLB + bytes([rev]), _meta(rev, float(rev)), model_id="m1")) == STORED
    glbs = [k for k in s.blobs if k.endswith(".glb")]
    assert glbs == [key]
    assert s.blobs[key] == GLB + bytes([3])
    assert _run(read_compiled_meta(s, None, key))["revision"] == 3


def test_store_refuses_an_older_compile():
    s = _Storage()
    key = procedural_compiled_glb_key("m1")
    _run(store_compiled(s, None, key, b"new", _meta(4, 100.0)))
    assert _run(store_compiled(s, None, key, b"old", _meta(3, 900.0))) == SUPERSEDED
    assert s.blobs[key] == b"new"
    assert _run(read_compiled_meta(s, None, key))["revision"] == 4


def test_store_drops_the_replaced_compiles_sidecars():
    s = _Storage()
    key = procedural_compiled_glb_key("m1")
    s.blobs[key] = b"old"
    s.blobs[procedural_stats_key(key)] = b"{}"
    s.blobs[procedural_catalog_fp_key(key)] = b"FP"
    s.blobs[procedural_run_pointer_key(key)] = b"run-old"
    _run(store_compiled(s, None, key, b"new", _meta(1, 1.0, source="browser"), clear_run_pointer=True))
    assert procedural_stats_key(key) not in s.blobs
    assert procedural_catalog_fp_key(key) not in s.blobs
    assert procedural_run_pointer_key(key) not in s.blobs


def test_storing_a_compile_cleans_up_the_models_old_objects():
    s = _Storage()
    keep = [
        "_procedural/m1/model.json",
        "_procedural/m1/source.xlsx",
        "_procedural/m1/r3.xlsx",
        "_procedural/m1/r3.ifc",
        procedural_run_log_key("m1", "run1"),
        procedural_glb_key("m2", 1),  # another model: its own compile cleans it
    ]
    old = [
        procedural_glb_key("m1", 1),
        procedural_glb_key("m1", 2),
        "_procedural/m1/r2.glb.catfp",
        "_procedural/m1/r2.stats.json",
        "_procedural/m1/r2_detail.det-adapy.glb",
        procedural_preview_glb_key("m1", "deadbeefdeadbeef"),
    ]
    for k in keep + old:
        s.blobs[k] = b"x"
    key = procedural_compiled_glb_key("m1")
    _run(store_compiled(s, None, key, GLB, _meta(3, 1.0), model_id="m1"))
    for k in old:
        assert k not in s.blobs, k
    for k in keep + [key, procedural_compiled_meta_key(key)]:
        assert k in s.blobs, k
    # The scope-wide sweep (the admin purge) catches models nobody compiles again.
    assert _run(sweep_legacy_compiles(s, None)) == [procedural_glb_key("m2", 1)]


# ── the worker writes through the same ordered store ──────────────────


def _worker_build(monkeypatch, storage, *, revision: int, issued_at: float, payload: bytes):
    from ada.comms.rest.formats.procedural_build import _run_procedural_build

    row = {"id": "m1", "revision": revision, "scope_kind": "shared", "scope_id": None, "engine": None, "name": "M"}
    row["doc"] = dict(DOC)

    async def _get_model(pool, model_id):
        return row

    async def _empty(pool, **kw):
        return {}

    monkeypatch.setattr(db_module, "get_procedural_model", _get_model)
    monkeypatch.setattr(db_module, "get_equipment_docs_by_scope", _empty)
    monkeypatch.setattr(db_module, "get_equipment_cad_keys_by_scope", _empty)
    monkeypatch.setattr(
        "ada.topo_model.compile.compile_procedural_doc_with_takeoff", lambda doc, **kw: (payload, {"mass": 1})
    )
    updates: list[dict] = []

    class _Queue:
        async def update(self, job_id, **kw):
            updates.append(kw)

    key = procedural_compiled_glb_key("m1")
    job = SimpleNamespace(
        job_id=f"run{revision}",
        derived_key=key,
        conversion_options={
            "model_id": "m1",
            "revision": revision,
            "lod": "sim",
            "engine": None,
            "doc_hash": doc_content_hash(DOC),
            "issued_at": issued_at,
            "fingerprint": compile_fingerprint(doc_content_hash(DOC)),
            "committed": True,
        },
    )
    _run(
        _run_procedural_build(
            job=job,
            scope=SimpleNamespace(kind="shared", id=None),
            storage=storage,
            queue=_Queue(),
            db_pool=object(),
            started_at=0.0,
            audit=False,
        )
    )
    return updates


def test_worker_stores_the_compile_with_its_sidecar(monkeypatch):
    s = _Storage()
    updates = _worker_build(monkeypatch, s, revision=2, issued_at=10.0, payload=b"glTF-r2")
    key = procedural_compiled_glb_key("m1")
    assert s.blobs[key] == b"glTF-r2"
    meta = _run(read_compiled_meta(s, None, key))
    assert meta["revision"] == 2 and meta["source"] == "worker" and meta["run"] == "run2"
    assert meta["fingerprint"] == compile_fingerprint(doc_content_hash(DOC))
    assert updates[-1]["stage"] == "ready"


def test_worker_compile_finishing_late_does_not_overwrite_a_newer_one(monkeypatch):
    s = _Storage()
    key = procedural_compiled_glb_key("m1")
    _run(store_compiled(s, None, key, b"glTF-browser-r2-late", _meta(2, 50.0, source="browser")))
    # The worker's compile was asked for at t=10, before the browser's at t=50.
    updates = _worker_build(monkeypatch, s, revision=2, issued_at=10.0, payload=b"glTF-worker")
    assert s.blobs[key] == b"glTF-browser-r2-late"
    assert updates[-1]["status"] == "done" and updates[-1]["stage"] == "superseded"


def test_worker_redelivery_is_cached_only_for_the_same_compile():
    from ada.comms.rest.formats.procedural_build import ProceduralBuildHandler

    s = _Storage()
    key = procedural_compiled_glb_key("m1")
    _run(store_compiled(s, None, key, GLB, _meta(2, 1.0)))
    job = SimpleNamespace(
        derived_key=key, conversion_options={"fingerprint": compile_fingerprint(doc_content_hash(DOC))}
    )
    assert _run(ProceduralBuildHandler().is_cached(s, None, job))
    other = SimpleNamespace(derived_key=key, conversion_options={"fingerprint": compile_fingerprint("ffff")})
    assert not _run(ProceduralBuildHandler().is_cached(s, None, other))


# ── the routes: a browser compile stores itself where every consumer looks ──


def _settings(tmp_path: pathlib.Path) -> Settings:
    return Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(tmp_path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(
            url=None, stream="ada", subject="ada.viewer.jobs.convert", kv_bucket="ada-viewer-jobs", durable="w"
        ),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )


@pytest.fixture
def api(monkeypatch, tmp_path: pathlib.Path):
    """The app over local storage with a stubbed model row (no Postgres, no NATS)."""
    row = {
        "id": "m1",
        "revision": 2,
        "scope_kind": "shared",
        "scope_id": None,
        "engine": None,
        "name": "M",
        "doc": dict(DOC),
    }

    async def _get_model(pool, model_id):
        return row if model_id == "m1" else None

    async def _list_models(pool, *, scope_kind, scope_id):
        return [{k: row[k] for k in ("id", "name", "revision", "engine")}]

    monkeypatch.setattr(db_module, "get_procedural_model", _get_model)
    monkeypatch.setattr(db_module, "list_procedural_models", _list_models)
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        client.app.state.db_pool = object()
        yield client, row


BASE = "/api/scopes/shared/procedural-models/m1"


def _ticket(client, doc=DOC, lod="sim"):
    r = client.post(f"{BASE}/compiled/ticket", params={"lod": lod}, json={"doc": doc})
    assert r.status_code == 200, r.text
    return r.json()


def _put(client, ticket, body=GLB, **over):
    params = {
        "lod": ticket["lod"],
        "revision": ticket["revision"],
        "doc_hash": ticket["doc_hash"],
        "issued_at": ticket["issued_at"],
        **over,
    }
    return client.put(f"{BASE}/compiled", params=params, content=body)


def test_a_browser_compile_is_stored_under_the_workers_key(api):
    client, row = api
    t = _ticket(client)
    assert t["key"] == procedural_compiled_glb_key("m1")
    assert t["revision"] == 2 and t["committed"] is True
    assert t["doc_hash"] == doc_content_hash(row["doc"])
    r = _put(client, t)
    assert r.status_code == 201, r.text
    assert r.json()["key"] == procedural_compiled_glb_key("m1")

    st = client.get(f"{BASE}/compiled").json()
    assert st["exists"] and st["current"]
    assert st["source"] == "browser" and st["revision"] == 2
    # The model listing offers it as the model's result.
    listed = client.get("/api/scopes/shared/procedural-models").json()["models"][0]
    assert listed["latest_glb_key"] == procedural_compiled_glb_key("m1")


def test_the_server_compile_finds_a_browser_first_compile(api, monkeypatch):
    # THE e2e BUG (a server step after a browser-first compile): the compile route
    # now finds the browser's stored compile as a cache hit instead of nothing.
    from ada.comms.rest.queue import JobQueue

    client, _ = api
    assert _put(client, _ticket(client)).status_code == 201
    monkeypatch.setattr(JobQueue, "enabled", property(lambda self: True))
    r = client.post(f"{BASE}/compile")
    assert r.status_code == 200, r.text
    assert r.json() == {"job_id": None, "derived_key": procedural_compiled_glb_key("m1"), "cached": True}


def test_a_second_browser_compile_overwrites_rather_than_adds(api, tmp_path):
    client, _ = api
    assert _put(client, _ticket(client)).status_code == 201
    edited = EDITED
    t2 = _ticket(client, doc=edited)
    assert _put(client, t2, body=GLB + b"v2").status_code == 201
    glbs = sorted(p.name for p in (tmp_path / "shared" / "_procedural" / "m1").glob("*.glb"))
    assert glbs == ["compiled.glb"]
    st = client.get(f"{BASE}/compiled").json()
    assert st["doc_hash"] == t2["doc_hash"]


def test_put_refuses_an_older_compile(api):
    client, row = api
    early = _ticket(client)
    time.sleep(0.01)
    late = _ticket(client)
    assert _put(client, late).status_code == 201
    # The compile asked for first finishes last: refused, the newer one stays.
    r = _put(client, early, body=GLB + b"stale")
    assert r.status_code == 409
    assert client.get(f"{BASE}/compiled").json()["issued_at"] == late["issued_at"]
    # A compile of a revision the model has moved past is refused too.
    row["revision"] = 3
    assert _put(client, _ticket(client), revision=2).status_code == 409


def test_put_validates_its_input(api):
    client, _ = api
    t = _ticket(client)
    assert _put(client, t, body=b"not a glb").status_code == 415
    assert _put(client, t, doc_hash="../x").status_code == 400
    assert _put(client, t, issued_at=time.time() + 3600).status_code == 400
    assert _put(client, t, revision=9).status_code == 400


def test_status_reports_a_stale_compile(api):
    client, row = api
    assert _put(client, _ticket(client)).status_code == 201
    # The model moves on: what is stored is a compile of the old doc.
    row["doc"] = {"spaces": [{"NAME": "S"}], "equipments": []}
    row["revision"] = 3
    st = client.get(f"{BASE}/compiled").json()
    assert st["exists"] and not st["current"]
    assert st["revision"] == 2 and st["model_revision"] == 3
    listed = client.get("/api/scopes/shared/procedural-models").json()["models"][0]
    assert listed["latest_glb_key"] is None and listed["latest_glb_stale"] is True


def test_a_preview_of_an_edited_doc_is_not_the_revisions_result(api):
    client, _ = api
    t = _ticket(client, doc=EDITED)
    assert t["committed"] is False
    assert _put(client, t).status_code == 201
    listed = client.get("/api/scopes/shared/procedural-models").json()["models"][0]
    assert listed["latest_glb_key"] is None


def test_an_unchanged_doc_in_another_spelling_is_the_revisions_compile(api):
    # The browser's doc is not normalised the way the stored one is (defaults left
    # out, the engine unstamped); the same content must still hash as the revision's.
    client, row = api
    t = _ticket(client, doc={"spaces": [], "equipments": [], "openings": [], "engine": "adapy-default"})
    assert t["committed"] is True
    assert t["doc_hash"] == doc_content_hash(row["doc"])


def test_commit_promotes_the_stored_compile_of_that_doc(api, tmp_path):
    from ada.comms.rest.routes.procedural_models import promote_stored_compiles
    from ada.comms.rest.scope import Scope
    from ada.comms.rest.storage import Storage

    client, _ = api
    edited = EDITED
    t = _ticket(client, doc=edited)
    assert _put(client, t).status_code == 201
    storage = Storage.from_settings(_settings(tmp_path))
    from ada.comms.rest.procedural import validate_doc

    assert _run(promote_stored_compiles(storage, Scope.shared(), "m1", validate_doc(edited), 3)) == 1
    meta = _run(read_compiled_meta(storage, Scope.shared(), procedural_compiled_glb_key("m1")))
    assert meta["revision"] == 3 and meta["preview"] is False


def test_the_legacy_result_still_shows_until_the_next_compile(api, tmp_path):
    client, _ = api
    legacy = tmp_path / "shared" / procedural_glb_key("m1", 2)
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_bytes(GLB)
    listed = client.get("/api/scopes/shared/procedural-models").json()["models"][0]
    assert listed["latest_glb_key"] == procedural_glb_key("m1", 2)
    # The next compile stores the one object and clears the old one away.
    assert _put(client, _ticket(client)).status_code == 201
    assert not legacy.exists()
