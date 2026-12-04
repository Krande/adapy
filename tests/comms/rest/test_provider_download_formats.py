"""A provider's OWN download format for its published nodes (``ada.assets.download_formats``):
advertised beside core's STEP and IFC, started through ``export-selection`` with the format's id,
written by the provider on a worker that advertised it, behind the same gates as core's formats.

The provider here is a fixture: one member per line of a text file, a format core has no reader or
writer for. Its download format writes the selected lines back out, so the file that comes back can
only have been written by the provider.

Pinned:

* the registry: ids core owns are refused, a second origin cannot take a format over, availability
  is asked of the writer;
* the heartbeat advertises the formats with the pools that can write them;
* ``GET .../export-selection/formats`` lists them; ``POST .../export-selection`` with the id writes
  the selection, answers a repeat from the store, and refuses what cannot be written before anything
  is queued;
* the GATES: the manifest is read through the scope's provider grants (an ungranted scope is told
  the node is provider data), the transport's ``export_selection`` feature must be available, and
  the job is routed to a pool that advertised the format;
* the worker's ``asset_download`` handler writes the file and the provider's report.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-provider-download-"))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ada.assets.download_formats import (  # noqa: E402
    AssetDownloadError,
    clear_asset_download_formats,
    download_formats,
    register_asset_download_format,
    write_asset_download,
)
from ada.comms.rest.app import create_app  # noqa: E402

from .test_export_selection_routes import (  # noqa: E402
    LINES_COLLECTION,
    LINES_PROVIDER,
    LINES_SOURCE,
    LINES_SUBJECT,
    SCOPE,
    _download,
    _publish,
    _settings,
    _wait_done,
)

FORMAT = "lines-text"


class _LinesWriter:
    """The provider's writer: the selected member's line (or every line) of its own source."""

    def write(self, manifest, *, storage, out_path, node, element, path):
        raw = storage.get_bytes(manifest.build.options["source_key"]).decode()
        lines = [ln for ln in raw.splitlines() if ln.strip()]
        if element is not None:
            lines = [ln for ln in lines if ln.split()[0] == element]
            if not lines:
                raise AssetDownloadError(f"no member named {element!r} in node {node!r}")
        Path(out_path).write_bytes("\n".join(lines).encode())
        return {"lines": len(lines), "node": node}


@pytest.fixture(autouse=True)
def _clean_registry():
    clear_asset_download_formats()
    yield
    clear_asset_download_formats()


def _register(available=None):
    return register_asset_download_format(
        LINES_PROVIDER,
        FORMAT,
        _LinesWriter,
        label="Lines (.lines.txt)",
        extension=".lines.txt",
        media_type="text/plain",
        description="The member lines of the selection",
        available=available,
    )


# ── the registry ──────────────────────────────────────────────────────────


def test_a_registered_format_is_listed_with_its_availability():
    _register()
    register_asset_download_format(
        "other", "broken", _LinesWriter, label="Broken", extension=".x", available=lambda: 1 / 0
    )
    rows = {r["slug"]: r for r in download_formats()}
    assert rows[f"{LINES_PROVIDER}/{FORMAT}"] == {
        "provider": LINES_PROVIDER,
        "id": FORMAT,
        "label": "Lines (.lines.txt)",
        "extension": ".lines.txt",
        "media_type": "text/plain",
        "description": "The member lines of the selection",
        "slug": f"{LINES_PROVIDER}/{FORMAT}",
        "available": True,
    }
    assert rows["other/broken"]["available"] is False
    assert "ZeroDivisionError" in rows["other/broken"]["error"]


@pytest.mark.parametrize(
    "kwargs,fragment",
    [
        ({"format_id": "ifc"}, "core's own formats"),
        ({"format_id": "step"}, "core's own formats"),
        ({"format_id": "Bad Id"}, "must be 1-64 characters"),
        ({"extension": "db"}, "must start with '.'"),
        ({"label": " "}, "needs a label"),
        ({"media_type": "text"}, "is not a media type"),
    ],
)
def test_a_format_core_cannot_offer_is_refused(kwargs, fragment):
    args = {"format_id": FORMAT, "label": "L", "extension": ".txt", "media_type": "text/plain", **kwargs}
    with pytest.raises(AssetDownloadError, match=fragment):
        register_asset_download_format(LINES_PROVIDER, args.pop("format_id"), _LinesWriter, **args)


def test_another_origin_cannot_take_a_format_over_and_the_same_one_may_register_again():
    _register()
    _register()  # an entry point loaded twice

    class _Other(_LinesWriter):
        pass

    with pytest.raises(AssetDownloadError, match="may not take it over"):
        register_asset_download_format(LINES_PROVIDER, FORMAT, _Other, label="L", extension=".txt")


def test_a_format_is_written_only_by_the_provider_that_published_the_node(tmp_path):
    _register()
    manifest = SimpleNamespace(provider="someone-else", collection="c", subject="s", node="s")
    with pytest.raises(AssetDownloadError, match="offers no download format"):
        write_asset_download(manifest, FORMAT, storage=None, out_path=tmp_path / "x")


def test_an_unavailable_writer_says_so(tmp_path):
    _register(available=lambda: False)
    manifest = SimpleNamespace(provider=LINES_PROVIDER, collection="c", subject="s", node="s")
    with pytest.raises(AssetDownloadError, match="unavailable here"):
        write_asset_download(manifest, FORMAT, storage=None, out_path=tmp_path / "x")


def test_the_heartbeat_advertises_the_formats_and_the_pools_that_write_them():
    from ada.comms.rest.worker.registration import _asset_download_formats_for_heartbeat

    _register()
    register_asset_download_format("other", "off", _LinesWriter, label="Off", extension=".x", available=lambda: False)
    rows = {r["slug"]: r for r in _asset_download_formats_for_heartbeat(["base", "asset-build-lines"])}
    on = rows[f"{LINES_PROVIDER}/{FORMAT}"]
    assert on["writable_pools"] == [None, "asset-build-lines"]
    assert on["capability"] == "asset-build-lines"
    assert set(on["union_fields"]) == {"writable_pools", "licensed_pools"}
    assert rows["other/off"]["writable_pools"] == []


# ── the routes, on the local transport ─────────────────────────────────────


@pytest.fixture
def client_and_scope(tmp_path):
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        yield client, tmp_path / "users/local-dev"


@pytest.fixture
def lines_node(client_and_scope):
    _, scope_dir = client_and_scope
    _publish(scope_dir, LINES_SUBJECT, delivery="build")
    _register()


def _post(client, body):
    return client.post(f"/api/scopes/{SCOPE}/export-selection", json=body)


def _node_body(**extra):
    return {"collection": LINES_COLLECTION, "subject": LINES_SUBJECT, "format": FORMAT, **extra}


def test_the_formats_route_lists_what_providers_offer(client_and_scope, lines_node):
    client, _ = client_and_scope
    r = client.get(f"/api/scopes/{SCOPE}/export-selection/formats")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "formats": [
            {
                "provider": LINES_PROVIDER,
                "id": FORMAT,
                "label": "Lines (.lines.txt)",
                "extension": ".lines.txt",
                "media_type": "text/plain",
                "description": "The member lines of the selection",
                "job_kind": "asset_download",
                "available": True,
            }
        ]
    }


def test_a_selection_downloads_in_the_providers_format(client_and_scope, lines_node):
    client, _ = client_and_scope
    r = _post(client, _node_body(element="bm1", path=["bm1"]))
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["filename"] == "bm1.lines.txt"
    assert out["media_type"] == "text/plain"
    assert _wait_done(client, out["job_id"])["status"] == "done"
    assert _download(client, out["derived_key"]) == b"bm1 4 0 0 4 4 0"
    assert json.loads(_download(client, out["derived_key"] + ".log.json")) == {"lines": 1, "node": LINES_SUBJECT}

    # The same request again is the stored file, with no job.
    again = _post(client, _node_body(element="bm1", path=["bm1"])).json()
    assert again == {**out, "job_id": None, "cached": True}


def test_the_whole_node_downloads_whole(client_and_scope, lines_node):
    client, _ = client_and_scope
    out = _post(client, _node_body(label="unit")).json()
    assert out["filename"] == "unit.lines.txt"
    assert _wait_done(client, out["job_id"])["status"] == "done"
    assert _download(client, out["derived_key"]) == LINES_SOURCE


def test_the_providers_own_problem_fails_the_job_with_its_sentence(client_and_scope, lines_node):
    client, _ = client_and_scope
    out = _post(client, _node_body(element="zz", path=["zz"])).json()
    status = _wait_done(client, out["job_id"])
    assert status["status"] == "error"
    assert status["error"] == f"no member named 'zz' in node {LINES_SUBJECT!r}"


@pytest.mark.parametrize(
    "body,status,fragment",
    [
        # A provider's format is for a published node only.
        ({"source_key": "models/a.ifc", "format": FORMAT}, 400, "'format' must be one of"),
        ({"group": {"name": "g", "members": []}, "format": FORMAT}, 400, "'format' must be one of"),
        ({"collection": LINES_COLLECTION, "format": FORMAT}, 400, "are required"),
        # Nobody offers it for this node's provider.
        (_node_body(format="nobody-offers-this"), 409, "offers no download format 'nobody-offers-this'"),
        # The caller's view of the node is stale.
        (_node_body(provider="someone-else"), 409, "not 'someone-else'"),
        # A node that was never published.
        ({"collection": LINES_COLLECTION, "subject": "gone", "format": FORMAT}, 404, "no published revision"),
    ],
)
def test_what_cannot_be_written_is_refused_before_anything_is_queued(
    client_and_scope, lines_node, body, status, fragment
):
    client, _ = client_and_scope
    r = _post(client, body)
    assert r.status_code == status, r.text
    assert fragment in r.json()["detail"]


def test_a_format_no_worker_can_write_is_refused(client_and_scope):
    client, scope_dir = client_and_scope
    _publish(scope_dir, LINES_SUBJECT, delivery="build")
    _register(available=lambda: False)
    listed = client.get(f"/api/scopes/{SCOPE}/export-selection/formats").json()["formats"]
    assert [f["available"] for f in listed] == [False]
    r = _post(client, _node_body())
    assert r.status_code == 409
    assert "no live worker can write it" in r.json()["detail"]


# ── the gates, at the route function ───────────────────────────────────────


class _Jobs:
    """A queue transport's surface: what a worker advertised, and what was submitted."""

    kind = "queue"

    def __init__(self, advertised: dict, *, available: bool = True):
        self.advertised = advertised
        self.available = available
        self.submitted: list = []
        self.required: list[str] = []

    def require(self, feature):
        self.required.append(feature)
        if not self.available:
            raise HTTPException(status_code=503, detail="selection export disabled (no NATS configured)")

    async def advertised_specs(self, field, fallback_field=None):
        return self.advertised if field == "asset_download_formats" else {}

    async def submit(self, req, *, before_dispatch=None):
        self.submitted.append(req)
        sub = SimpleNamespace(job_id="job-1", run_on=None, payload={})
        if before_dispatch is not None:
            await before_dispatch(sub)
        return sub


def _advertised(provider, pools):
    return {
        f"{provider}/{FORMAT}": {
            "provider": provider,
            "id": FORMAT,
            "label": "Lines",
            "extension": ".lines.txt",
            "media_type": "text/plain",
            "writable_pools": pools,
            "licensed_pools": [],
        }
    }


@pytest.fixture
def store_world(tmp_path):
    """The node published to the PROVIDER STORE only: a scope reads it through a grant or not at all."""
    from obstore.store import LocalStore

    from ada.comms.rest.routes import provider_store as ps
    from ada.comms.rest.scope import Scope
    from ada.comms.rest.storage import Storage

    from .test_clash_provider_store_members import NODES
    from .test_clash_provider_store_members import SCOPE as MEMBER_SCOPE
    from .test_clash_provider_store_members import _publish as publish_to_store

    ps.clear_store_cache()
    for subject, lines in NODES.items():
        publish_to_store(tmp_path / Scope.providers().prefix(), subject, lines)
    (tmp_path / MEMBER_SCOPE.prefix()).mkdir(parents=True)
    yield Storage(LocalStore(str(tmp_path)), prefix=""), MEMBER_SCOPE
    ps.clear_store_cache()


async def _call(storage, scope, jobs, body):
    from ada.comms.rest.routes.export_selection import api_export_selection

    audits: list = []

    async def audit(*a, **kw):
        audits.append(kw)

    ctx = SimpleNamespace(storage=storage, jobs=jobs, audit=audit)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db_pool=object())))
    user = SimpleNamespace(sub="u1", email=None, display_name="U")
    response = await api_export_selection(body, request, scope, ctx, user)
    return json.loads(response.body), audits


@pytest.mark.asyncio
async def test_a_granted_scope_queues_the_download_on_the_pool_that_advertised_it(store_world, monkeypatch):
    from .test_clash_provider_store_members import (
        COLLECTION,
        GEOMETRY_GRANT,
        PROVIDER,
        REV,
        _grants,
    )

    storage, scope = store_world
    _grants(monkeypatch, [GEOMETRY_GRANT])
    jobs = _Jobs(_advertised(PROVIDER, ["asset-build-lines"]))
    out, audits = await _call(
        storage, scope, jobs, {"collection": COLLECTION, "subject": "zone-a", "format": FORMAT, "label": "zone a"}
    )

    assert out["job_id"] == "job-1" and out["filename"] == "zone_a.lines.txt"
    assert jobs.required == ["export_selection"]
    (req,) = jobs.submitted
    assert req.feature == "export_selection"
    assert req.target_format == "asset_download"
    assert req.target_capability == "asset-build-lines"
    assert req.conversion_options["revision"] == REV
    assert req.conversion_options["provider"] == PROVIDER
    assert req.conversion_options["format"] == FORMAT
    assert audits and audits[0]["target_format"] == "asset_download"


@pytest.mark.asyncio
async def test_an_ungranted_scope_is_told_the_node_is_provider_data(store_world, monkeypatch):
    from .test_clash_provider_store_members import (
        COLLECTION,
        GEOMETRY_GRANT,
        PROVIDER,
        REV,
        _grants,
    )

    storage, scope = store_world
    _grants(monkeypatch, [{**GEOMETRY_GRANT, "target_scope": "users/someone-else"}])
    jobs = _Jobs(_advertised(PROVIDER, [None]))
    # Not even listed to it: no revision is found.
    with pytest.raises(HTTPException) as err:
        await _call(storage, scope, jobs, {"collection": COLLECTION, "subject": "zone-a", "format": FORMAT})
    assert err.value.status_code == 404
    # And named by revision, the reason is the grant.
    with pytest.raises(HTTPException) as err:
        await _call(
            storage, scope, jobs, {"collection": COLLECTION, "subject": "zone-a", "revision": REV, "format": FORMAT}
        )
    assert err.value.status_code == 404
    assert "provider data" in err.value.detail
    assert jobs.submitted == []


@pytest.mark.asyncio
async def test_a_deployment_without_the_export_feature_refuses_it(store_world, monkeypatch):
    from .test_clash_provider_store_members import (
        COLLECTION,
        GEOMETRY_GRANT,
        PROVIDER,
        _grants,
    )

    storage, scope = store_world
    _grants(monkeypatch, [GEOMETRY_GRANT])
    jobs = _Jobs(_advertised(PROVIDER, [None]), available=False)
    with pytest.raises(HTTPException) as err:
        await _call(storage, scope, jobs, {"collection": COLLECTION, "subject": "zone-a", "format": FORMAT})
    assert err.value.status_code == 503
    assert jobs.submitted == []


@pytest.mark.asyncio
async def test_another_providers_format_is_not_offered_for_this_node(store_world, monkeypatch):
    from .test_clash_provider_store_members import COLLECTION, GEOMETRY_GRANT, _grants

    storage, scope = store_world
    _grants(monkeypatch, [GEOMETRY_GRANT])
    jobs = _Jobs(_advertised("another-provider", [None]))
    with pytest.raises(HTTPException) as err:
        await _call(storage, scope, jobs, {"collection": COLLECTION, "subject": "zone-a", "format": FORMAT})
    assert err.value.status_code == 409
    assert jobs.submitted == []


# ── the worker's handler ───────────────────────────────────────────────────


class _FakeQueue:
    def __init__(self, job) -> None:
        self.job = job
        self.updates: list[dict] = []

    async def get(self, job_id):
        return self.job if job_id == self.job.job_id else None

    async def update(self, job_id, **kw):
        self.updates.append(kw)


@pytest.mark.asyncio
async def test_the_worker_writes_the_download_and_the_providers_report(tmp_path):
    from obstore.store import LocalStore

    from ada.comms.rest.queue import Job
    from ada.comms.rest.scope import Scope
    from ada.comms.rest.storage import Storage
    from ada.comms.rest.worker import _process_one

    store_dir = tmp_path / "store"
    shared = store_dir / Scope.shared().prefix()
    shared.mkdir(parents=True)
    _publish(shared, LINES_SUBJECT, delivery="build")
    _register()
    storage = Storage(LocalStore(str(store_dir)), prefix="")

    job = Job(
        job_id="job-download",
        source_key="assets/x",
        derived_key="_derived/export/t/s/bm0.lines.txt",
        status="queued",
        target_format="asset_download",
        conversion_options={
            "collection": LINES_COLLECTION,
            "subject": LINES_SUBJECT,
            "node": LINES_SUBJECT,
            "format": FORMAT,
            "extension": ".lines.txt",
            "element": "bm0",
            "path": ["bm0"],
        },
    )
    queue = _FakeQueue(job)
    await _process_one(job.job_id, queue, storage, None, None)
    assert queue.updates[-1] == {"status": "done", "stage": "ready", "progress": 1.0, "error": None}
    assert await storage.get_bytes(Scope.shared(), job.derived_key) == b"bm0 0 0 0 4 0 0"
    log = json.loads(await storage.get_bytes(Scope.shared(), job.derived_key + ".log.json"))
    assert log == {"lines": 1, "node": LINES_SUBJECT}


@pytest.mark.asyncio
async def test_the_worker_refuses_a_download_job_without_its_node(tmp_path):
    from obstore.store import LocalStore

    from ada.comms.rest.queue import Job
    from ada.comms.rest.storage import Storage
    from ada.comms.rest.worker import _process_one

    job = Job(
        job_id="job-download-bad",
        source_key="assets/x",
        derived_key="_derived/export/t/s/x.bin",
        status="queued",
        target_format="asset_download",
        conversion_options={"format": FORMAT},
    )
    queue = _FakeQueue(job)
    await _process_one(job.job_id, queue, Storage(LocalStore(str(tmp_path)), prefix=""), None, None)
    assert queue.updates[-1]["status"] == "error"
    assert "needs 'collection', 'subject' and 'format'" in queue.updates[-1]["error"]
