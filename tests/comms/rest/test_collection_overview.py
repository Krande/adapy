"""The overview of a published collection (its geometry roll-up and whether it is a source) is made when
its files are written or removed, and stored; the routes only compute what is missing."""

import asyncio
import gzip
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-overview-"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from tests.core.assets.fixture_provider.provider import (  # noqa: E402
    FIXTURE_PROVIDER_ID,
)
from tests.core.assets.fixture_provider.publisher import (  # noqa: E402
    fixture_source_bytes,
    register_fixture_publisher,
)

from ada.assets.keys import asset_key  # noqa: E402
from ada.assets.manifest import AssetManifest, BuildSpec  # noqa: E402
from ada.assets.projection import build_hierarchy  # noqa: E402
from ada.assets.publishers import clear_asset_publishers  # noqa: E402
from ada.comms.rest import collection_overview as co  # noqa: E402
from ada.comms.rest import overview_requests  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.formats import asset_overview, asset_publish  # noqa: E402
from ada.comms.rest.load_budget import ASSET_BUDGET, MemoryBudget  # noqa: E402
from ada.comms.rest.queue import Job  # noqa: E402
from ada.comms.rest.routes import assets as routes  # noqa: E402
from ada.comms.rest.scope import Scope  # noqa: E402
from ada.comms.rest.storage import Storage  # noqa: E402
from ada.comms.rest.worker import overviews as worker_overviews  # noqa: E402
from ada.comms.rest.worker.pools import _JobSlots  # noqa: E402

from .test_asset_routes import _settings  # noqa: E402

SCOPE = Scope.user("local-dev")
PLANT = "plant"
R1, R2, R3 = "20260901T100000Z", "20260902T100000Z", "20260903T100000Z"
MB = 1024 * 1024


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    routes.clear_asset_spine_cache()
    monkeypatch.setattr(worker_overviews, "_maker", None)
    clear_asset_publishers()
    register_fixture_publisher()
    yield
    clear_asset_publishers()
    routes.clear_asset_spine_cache()


class _Files:
    """The files of one scope in a local store, written as a publish leaves them."""

    def __init__(self, root) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.storage = Storage.from_settings(_settings(root))
        self.home = root / SCOPE.prefix()

    def put(self, key: str, data: bytes) -> None:
        dest = self.home / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)

    def publish(self, subject, revision, provider="tree-maker", delivery="none", nodes=None, collection=PLANT):
        if nodes is not None:
            rows = [{"id": i, "parent": p, "label": i, "kind": "x", "leaf": False, "delivery": ""} for i, p in nodes]
            doc = build_hierarchy(
                provider=provider, collection=collection, produced_at="t", nodes=rows, root=nodes[0][0], depth=99
            )
            self.put(asset_key(collection, subject, revision, "hierarchy.json"), doc.to_json())
        manifest = AssetManifest(
            provider=provider,
            collection=collection,
            subject=subject,
            revision=revision,
            node=None if subject == collection else subject,
            produced_at="t",
            published_at="t",
            delivery=delivery,
            build=BuildSpec(capability="member-build") if delivery == "build" else None,
        )
        self.put(asset_key(collection, subject, revision, "asset.json"), manifest.to_json())

    def patch(self, n: int, delete=(), upsert=(), collection=PLANT) -> None:
        self.put(
            f"assets/{collection}/_patches/hierarchy/20260905T1000{n:02d}000000Z-ab12.json",
            json.dumps(_patch_doc(delete, upsert, collection, at=f"20260905T1000{n:02d}Z", applies_over={})).encode(),
        )

    def stored(self, collection=PLANT) -> dict[str, dict]:
        """The stored overview by kind of file, its times left out."""
        out = {}
        for path in sorted((self.home / co.ROLLUP_PREFIX / collection).glob("*")):
            # The server may be at work: the local store writes <name>#<n> and renames it, and an
            # outdated overview is deleted, so what was listed need not be a whole file or still there.
            if re.search(r"#\d+$", path.name):
                continue
            try:
                raw = path.read_bytes()
            except FileNotFoundError:
                continue
            doc = json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)
            doc.get("stats", {}).pop("computed_ms", None)
            out[path.name.partition(".")[2]] = doc | {"file": path.name}
        return out


def _patch_doc(delete=(), upsert=(), collection=PLANT, **more) -> dict:
    return {
        "schema": "ada.assets/hierarchy-patch@1",
        "provider": "tree-maker",
        "collection": collection,
        "cols": ["id", "parent", "label", "kind", "leaf", "delivery"],
        "upsert": [[i, p, i, "x", 1, ""] for i, p in upsert],
        "delete": list(delete),
        **more,
    }


@pytest.fixture
def files(tmp_path):
    return _Files(tmp_path / "a")


def _tree(files: _Files) -> None:
    files.publish(PLANT, R1, nodes=[("top", None), ("east", "top"), ("west", "top"), ("room", "east")])


def _geometry(files: _Files) -> None:
    files.publish("east", R2, "mesh-maker", "mesh", nodes=[("east", None), ("room", "east"), ("desk", "room")])


class _Queue:
    def __init__(self) -> None:
        self.last: dict = {}

    async def update(self, job_id, **fields):
        self.last.update(fields)


def _run_job(handler, storage, kind, options, scope=SCOPE) -> dict:
    """One job of a worker, by its handler; the last state it reported."""
    queue = _Queue()
    job = Job(
        job_id="j1",
        source_key=f"_synthetic/{kind}",
        derived_key="_derived/assets/_publish/x/1/summary.json",
        status="queued",
        target_format=kind,
        conversion_options=options,
        scope_kind=scope.kind,
        scope_id=scope.id,
    )
    ctx = SimpleNamespace(scope=scope, storage=storage, queue=queue, db_pool=None, started_at=time.monotonic())
    asyncio.run(handler.run(job, ctx))
    return queue.last


def _overview_job(files: _Files, collection=PLANT) -> dict:
    options = {"collection": collection}
    return _run_job(asset_overview.AssetOverviewHandler(), files.storage, "asset_overview", options)


def _publish_job(files: _Files, staged: dict[str, bytes], **options) -> tuple[dict, dict]:
    """``(job state, summary)`` of an ``asset_publish`` of ``staged``."""
    keys = {role: f"assets/_staging/s1/{role}" for role in staged}
    for role, data in staged.items():
        files.put(keys[role], data)
    options = {"provider": FIXTURE_PROVIDER_ID, "staged": keys, **options}
    state = _run_job(asset_publish.AssetPublishHandler(), files.storage, "asset_publish", options)
    summary = files.home / "_derived/assets/_publish/x/1/summary.json"
    return state, json.loads(gzip.decompress(summary.read_bytes())) if summary.exists() else {}


@pytest.fixture
def reads(monkeypatch):
    """The keys read from the store, by any way of reading."""
    seen: list[str] = []
    for name in ("iter_raw", "get_range", "get_bytes", "open_stream"):
        real = getattr(Storage, name)

        def counting(self, scope, key, *args, _real=real, **kw):
            seen.append(key)
            return _real(self, scope, key, *args, **kw)

        monkeypatch.setattr(Storage, name, counting)
    return seen


def _documents(keys) -> list[str]:
    """Hierarchy documents and manifests among ``keys``: what only making an overview reads."""
    return [k for k in keys if k.endswith(("/hierarchy.json", "/asset.json"))]


def _first_reads(files: _Files, collection=PLANT) -> tuple[dict, dict]:
    """``(verdict, roll-up)`` as a server that has just started answers them."""
    routes.clear_asset_spine_cache()
    with TestClient(create_app(_settings(files.root))) as client:
        listed = client.get("/api/scopes/user:me/assets/collections", params={"sources": True}).json()
        rollup = client.get(f"/api/scopes/user:me/assets/geometry/{collection}")
        assert rollup.status_code == 200, rollup.text
        return listed["sources"][collection], rollup.json()


def test_stored_leaves_out_what_is_being_written_or_deleted(files, monkeypatch):
    for name, data in {"t1.json": b"{}", "t1.listed.json": b"{}", "t2.json#1": b'{"half'}.items():
        files.put(f"{co.ROLLUP_PREFIX}/{PLANT}/{name}", data)
    real = Path.read_bytes

    def deleted_first(path):
        if path.name == "t1.listed.json":
            path.unlink()
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", deleted_first)
    assert files.stored() == {"json": {"file": "t1.json"}}
    files.put(f"{co.ROLLUP_PREFIX}/{PLANT}/t1.json", b'{"half')
    with pytest.raises(json.JSONDecodeError):
        files.stored()


# -- the same answer, whoever makes it ------------------------------------------------------------


def _index_documents(files):
    _tree(files)
    files.publish(PLANT, R2, nodes=[("top", None), ("north", "top")])
    files.publish("north", R2, "mesh-maker", "mesh")


def _spines(files):
    _tree(files)
    _geometry(files)
    files.publish("desk", R3, "part-maker", "build")
    files.publish("nowhere", R3, "part-maker", "mesh")


def _patched(files):
    _spines(files)
    files.patch(1, upsert=[("room", "west"), ("shelf", "room")])
    files.patch(2, delete=["desk"])
    files.publish("shelf", R3, "part-maker", "mesh")


def _several_providers(files):
    _spines(files)
    files.publish("east", R3, "other-maker", "build")
    files.publish("east", "20260904T100000Z", "mesh-maker")  # tree only: the older mesh still speaks
    files.publish("west", R3, "other-maker", "mesh")


def _unreadable_document(files):
    _spines(files)
    files.put(asset_key(PLANT, PLANT, R2, "hierarchy.json"), b'{"rows": [[')
    files.publish(PLANT, R2)
    files.put(asset_key(PLANT, "west", R3, "asset.json"), b"{")


def _no_tree(files):
    files.publish("east", R1, "mesh-maker", "mesh")


def _no_tree_and_deleted(files):
    _no_tree(files)
    files.patch(1, delete=["east"])


def _nothing_to_show(files):
    files.publish("east", R1)


@pytest.mark.parametrize(
    "publish, by, listed",
    [
        (_index_documents, "tree", True),
        (_spines, "tree", True),
        (_patched, "tree", True),
        (_several_providers, "tree", True),
        (_unreadable_document, "tree", True),
        (_no_tree, "geometry", True),
        (_no_tree_and_deleted, "rollup", False),
        (_nothing_to_show, "none", False),
    ],
)
def test_a_worker_makes_what_the_server_answers(tmp_path, files, publish, by, listed):
    publish(files)
    shutil.copytree(files.root, tmp_path / "b")
    other = _Files(tmp_path / "b")  # the same files, times included

    assert _overview_job(files)["stage"] == "made"
    verdict, rollup = _first_reads(other)

    assert verdict == {"listed": listed, "by": by}
    made = files.stored()
    assert made == other.stored() and set(made) == {"json", "listed.json"}
    assert {k: made["listed.json"][k] for k in ("listed", "by")} == verdict
    assert rollup["cached"] is (by == "rollup")  # the server made it, for the list in one case
    rollup["stats"].pop("computed_ms")
    assert {k: v for k, v in made["json"].items() if k != "file"} == {k: v for k, v in rollup.items() if k != "cached"}


# -- the first read after a change ----------------------------------------------------------------


def test_after_a_publish_the_first_read_opens_no_document(files, reads):
    state, summary = _publish_job(files, {"source.jsonl": fixture_source_bytes()}, collection="lines")
    assert state["status"] == "done"
    assert summary["overviews"] == {"lines": "made"} and "warnings" not in summary
    assert "overview_ms" in summary["timings"]
    reads.clear()
    verdict, rollup = _first_reads(files, "lines")
    assert verdict["listed"] and rollup["cached"] and rollup["any"]["here"]
    assert _documents(reads) == []


def test_after_a_patch_the_first_read_opens_no_document(files, reads):
    _tree(files)
    _geometry(files)
    doc = _patch_doc(delete=["east"], applies_over={})
    state, summary = _publish_job(files, {"hierarchy-patch.json": json.dumps(doc).encode()}, provider="tree-maker")
    assert state["status"] == "done" and summary["overviews"] == {PLANT: "made"}, summary
    reads.clear()
    verdict, rollup = _first_reads(files)
    assert verdict == {"listed": True, "by": "tree"}
    assert rollup["cached"] and rollup["any"] == {"here": [], "below": [], "unplaced": [], "top": []}
    assert _documents(reads) == []


def test_a_dry_run_makes_none(files):
    _, summary = _publish_job(files, {"source.jsonl": fixture_source_bytes()}, collection="lines", dry_run=True)
    assert "overviews" not in summary and files.stored("lines") == {}


def test_without_a_stored_overview_the_server_answers_as_before(files, reads):
    _tree(files)
    _geometry(files)
    verdict, rollup = _first_reads(files)
    assert verdict == {"listed": True, "by": "tree"}
    assert rollup["cached"] is False and rollup["any"]["here"] == ["east"]
    assert _documents(reads)
    reads.clear()
    assert _first_reads(files)[1]["cached"] is True
    assert _documents(reads) == []


@pytest.mark.parametrize("stored", [b"{", b"[]", b'{"schema":"x"}', b'{"listed":"no"}'])
def test_a_stored_verdict_that_is_not_one_is_not_served(files, stored):
    _tree(files)
    _overview_job(files)
    [path] = (files.home / co.ROLLUP_PREFIX / PLANT).glob("*.listed.json")
    path.write_bytes(stored)
    assert _first_reads(files)[0] == {"listed": True, "by": "tree"}


# -- a failure is the overview's alone ------------------------------------------------------------


@pytest.mark.parametrize("why", ["error", "memory", "store"])
def test_a_failure_leaves_the_publish_done_and_warns(files, monkeypatch, why):
    logged = []
    monkeypatch.setattr(co.logger, "warning", lambda text, *args: logged.append(text % args))
    if why == "error":

        async def broken(self, held):
            raise RuntimeError("it broke")

        monkeypatch.setattr(co.CollectionOverview, "make", broken)
        said = "it broke"
    elif why == "memory":
        monkeypatch.setattr(worker_overviews, "overview_budget", lambda: MemoryBudget(2000))
        said = "too large"
    else:
        real = Storage.put_bytes

        async def refuse(self, scope, key, data, **kw):
            if key.startswith(co.ROLLUP_PREFIX):
                raise OSError("no room")
            await real(self, scope, key, data, **kw)

        monkeypatch.setattr(Storage, "put_bytes", refuse)
        said = "no room"
    state, summary = _publish_job(files, {"source.jsonl": fixture_source_bytes()}, collection="lines")
    assert state["status"] == "done" and state["error"] is None
    assert summary["overviews"] == {"lines": "failed"} and summary["written"]
    [warning] = summary["warnings"]
    assert "'lines'" in warning and said in warning
    assert warning in logged
    monkeypatch.undo()
    assert _first_reads(files, "lines")[1]["any"]["here"]


# -- two at once, and one that is late ------------------------------------------------------------


def test_a_late_one_neither_replaces_nor_deletes_the_newer(files):
    _tree(files)
    _geometry(files)

    async def run():
        late = co.CollectionOverview(files.storage, SCOPE, PLANT, MemoryBudget(64 * MB))
        async with late.budget.reserve(32 * MB) as held:
            made = await late.make(held)
        files.publish("west", R3, "mesh-maker", "mesh")
        assert (await co.OverviewMaker(files.storage, lambda: MemoryBudget(64 * MB)).written(SCOPE, PLANT))[
            "status"
        ] == "made"
        newer = files.stored()
        assert await late.store(made) is False
        return newer

    newer = asyncio.run(run())
    assert files.stored() == newer and newer["json"]["any"]["here"] == ["east", "west"]


def test_one_overtaken_while_it_writes_removes_itself_and_not_the_newer(files, monkeypatch):
    """The other publish comes between its last look at the listing and its write."""
    _tree(files)
    real = Storage.put_bytes
    budget = MemoryBudget(64 * MB)

    async def run():
        slow = co.CollectionOverview(files.storage, SCOPE, PLANT, budget)
        async with budget.reserve(16 * MB) as held:
            made = await slow.make(held)
        newer = {}

        async def put(self, scope, key, data, **kw):
            if not newer:
                newer["there"] = True
                files.publish("west", R3, "mesh-maker", "mesh")
                await co.OverviewMaker(files.storage, lambda: MemoryBudget(64 * MB)).written(SCOPE, PLANT)
                newer.update(files.stored())
            await real(self, scope, key, data, **kw)

        monkeypatch.setattr(Storage, "put_bytes", put)
        await slow.store(made)
        del newer["there"]
        return newer

    newer = asyncio.run(run())
    assert newer["json"]["any"]["here"] == ["west"]
    assert files.stored() == newer


def test_one_made_while_a_publish_still_writes_is_not_taken_for_the_finished_one(files, reads):
    """A publish writes its manifests last."""
    _tree(files)
    files.put(asset_key(PLANT, "west", R3, "mesh.glb"), b"glb")
    assert _overview_job(files)["stage"] == "made"
    between = files.stored()["json"]
    assert between["any"]["here"] == []
    files.publish("west", R3, "mesh-maker", "mesh")
    rollup = _first_reads(files)[1]
    assert rollup["cached"] is False and rollup["any"]["here"] == ["west"]
    assert files.stored()["json"]["file"] != between["file"]


# -- many shortly after each other ----------------------------------------------------------------


def test_fifty_patches_in_a_row_read_the_trees_twice(files, reads, monkeypatch):
    monkeypatch.setattr(co.OverviewMaker, "GAP_S", 3.0)
    _tree(files)
    _geometry(files)
    for n in range(50):
        doc = _patch_doc(upsert=[(f"new{n}", "west")], applies_over={})
        _, summary = _publish_job(files, {"hierarchy-patch.json": json.dumps(doc).encode()}, provider="tree-maker")
        assert summary["overviews"] == {PLANT: "made" if n == 0 else "later"}
    maker = worker_overviews.overview_maker(files.storage)
    assert maker.waiting == 1

    async def idle_worker():
        slots = _JobSlots(1)
        while maker.waiting:
            worker_overviews.start_due_overview(maker, slots, idle=True)
            await asyncio.sleep(0.05)
            await slots.drain()

    asyncio.run(idle_worker())
    whole = [k for k in reads if k.endswith("/hierarchy.json")]
    assert 0 < len(set(whole)) <= 2 and len(whole) <= 2 * 2 * 2  # two documents, each looked at and read, twice
    reads.clear()
    assert _first_reads(files)[1]["cached"] is True
    assert _documents(reads) == []


def test_one_that_fails_is_not_tried_again_at_once(files, monkeypatch):
    _tree(files)
    tries = []

    async def broken(self, held):
        tries.append(1)
        raise RuntimeError("it broke")

    monkeypatch.setattr(co.CollectionOverview, "make", broken)
    assert _overview_job(files)["status"] == "error"
    files.patch(1, delete=["room"])
    assert _overview_job(files)["stage"] == "later"
    assert len(tries) == 1


def test_what_was_put_off_waits_for_an_idle_worker_but_not_for_ever(files):
    _tree(files)

    async def run():
        maker = co.OverviewMaker(files.storage, lambda: MemoryBudget(64 * MB))
        maker.GAP_S = 0.2
        await maker.written(SCOPE, PLANT)
        files.publish("west", R3, "mesh-maker", "mesh")
        assert (await maker.written(SCOPE, PLANT))["status"] == "later"
        slots = _JobSlots(1)
        assert not worker_overviews.start_due_overview(maker, slots, idle=True)  # not yet
        await asyncio.sleep(0.25)
        assert not worker_overviews.start_due_overview(maker, slots, idle=False)  # a job waits
        busy = asyncio.Event()
        slots.start(busy.wait())
        assert not worker_overviews.start_due_overview(maker, slots, idle=True)  # no slot
        busy.set()
        await slots.drain()
        maker.OVERDUE_S = 0.01
        assert worker_overviews.start_due_overview(maker, slots, idle=False)
        await slots.drain()
        assert not maker.waiting

    asyncio.run(run())
    assert files.stored()["json"]["any"]["here"] == ["west"]


# -- the memory of a worker -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "limit, used, cache, jobs, total",
    [
        (6144, 1024, 0, "1", 512),  # what the server may use, no more
        (1024, 600, 0, "1", 212),  # half of what is free
        (1024, 1000, 400, "1", 212),  # the page cache is free
        (6144, 1024, 0, "4", 307),  # beside other jobs
        (1024, 1024, 0, "1", 0),
    ],
)
def test_a_worker_uses_what_its_own_limit_leaves(tmp_path, monkeypatch, limit, used, cache, jobs, total):
    monkeypatch.setattr(ASSET_BUDGET, "total", 512 * MB)
    monkeypatch.setattr(worker_overviews, "_CGROUP", tmp_path)
    monkeypatch.setenv("ADA_WORKER_MAX_CONCURRENT_JOBS", jobs)
    (tmp_path / "memory.max").write_text(f"{limit * MB}\n")
    (tmp_path / "memory.current").write_text(f"{used * MB}\n")
    (tmp_path / "memory.stat").write_text(f"anon 1\ninactive_file {cache * MB}\n")
    assert worker_overviews.overview_budget().total // MB == total


def test_without_a_limit_a_worker_goes_by_what_the_machine_has(tmp_path, monkeypatch):
    monkeypatch.setattr(ASSET_BUDGET, "total", 512 * MB)
    monkeypatch.setattr(worker_overviews, "_CGROUP", tmp_path)
    monkeypatch.setattr(worker_overviews, "_MEMINFO", tmp_path / "meminfo")
    (tmp_path / "memory.max").write_text("max\n")
    assert worker_overviews.overview_budget().total == 512 * MB
    (tmp_path / "meminfo").write_text("MemTotal: 999999 kB\nMemAvailable: 204800 kB\n")
    assert worker_overviews.overview_budget().total == 100 * MB


# -- removals -------------------------------------------------------------------------------------


def _until(true, timeout_s=10.0) -> None:
    end = time.monotonic() + timeout_s
    while not true():
        assert time.monotonic() < end, "it did not happen"
        time.sleep(0.02)


_PATH = f"assets/{PLANT}/east/{R2}"


@pytest.mark.parametrize(
    "remove",
    [
        lambda c: c.delete(f"/api/scopes/user:me/assets/{PLANT}/east/{R2}"),
        lambda c: c.delete(f"/api/scopes/user:me/assets/sources/{PLANT}/{R2}", params={"provider": "mesh-maker"}),
        lambda c: c.delete(f"/api/scopes/user:me/blobs/{_PATH}/asset.json"),
        lambda c: c.post(
            "/api/scopes/user:me/keys/rename", json={"old_key": f"{_PATH}/asset.json", "new_key": "old/asset.json"}
        ),
        lambda c: c.post(
            "/api/scopes/user:me/keys/move-to-folder", json={"keys": [f"{_PATH}/asset.json"], "folder": "old"}
        ),
        lambda c: c.delete(f"/api/admin/scopes/user:me/blobs/{_PATH}/asset.json"),
        lambda c: c.post(
            "/api/admin/scopes/user:me/keys/rename",
            json={"old_key": f"{_PATH}/asset.json", "new_key": "old/asset.json"},
        ),
        lambda c: c.post(
            "/api/admin/scopes/user:me/keys/move-to-folder",
            json={"keys": [f"{_PATH}/asset.json"], "folder": "old"},
        ),
    ],
    ids=["unpublish", "source", "blob", "rename", "move", "admin-blob", "admin-rename", "admin-move"],
)
def test_after_a_removal_the_first_read_opens_no_document(files, reads, monkeypatch, remove):
    monkeypatch.setattr(overview_requests, "ASK_AFTER_S", 0.05)
    _tree(files)
    _geometry(files)
    with TestClient(create_app(_settings(files.root))) as client:
        answer = remove(client)
        assert answer.status_code == 200, answer.text
        _until(lambda: "json" in files.stored())
    reads.clear()
    verdict, rollup = _first_reads(files)
    assert verdict == {"listed": True, "by": "tree"}
    assert rollup["cached"] and rollup["any"]["here"] == []
    assert _documents(reads) == []


def test_a_purge_of_old_revisions_asks_for_each_collection_once(files, monkeypatch):
    from ada.comms.rest.routes import admin_db

    asked = []
    monkeypatch.setattr(admin_db, "ask_for_overviews", lambda ctx, scope, names: asked.append((scope, *names)))
    monkeypatch.setattr(admin_db, "require_pool", lambda request: None)

    async def confirm(*args, **kw):
        row = {"scope": "providers", "provider": None}
        return {"collections": [{**row, "kind": k, "collection": c} for k, c in _PURGED]}

    monkeypatch.setattr(admin_db.dp, "confirm", confirm)
    with TestClient(create_app(_settings(files.root))) as client:
        body = {"kinds": ["asset_revisions"], "dry_run": False, "token": "t"}
        answer = client.post("/api/admin/db/purge", json=body)
        assert answer.status_code == 200, answer.text
    assert asked == [(Scope.providers(), "a"), (Scope.providers(), "b")]


_PURGED = [("asset_revisions", "a"), ("unlisted", "c"), ("asset_revisions", "b")]


def test_when_a_collection_is_gone_its_overview_goes_too(files, monkeypatch):
    monkeypatch.setattr(overview_requests, "ASK_AFTER_S", 0.05)
    _tree(files)
    _overview_job(files)
    assert files.stored()
    with TestClient(create_app(_settings(files.root))) as client:
        monkeypatch.setattr(client.app.state.rest.jobs, "submit", None)  # there is nothing left to read
        assert client.delete(f"/api/scopes/user:me/assets/{PLANT}/{PLANT}/{R1}").json()["ok"]
        _until(lambda: not files.stored())
    _tree(files)
    _overview_job(files)
    shutil.rmtree(files.home / "assets")
    assert _overview_job(files)["stage"] == "gone"  # a worker leaves none either
    assert files.stored() == {}


def test_many_removals_are_one_job_whoever_removed(files, monkeypatch):
    """And one the server asks for: the rights of the user who removed something do not count."""
    from ada.comms.rest.auth import get_request_user

    monkeypatch.setattr(overview_requests, "ASK_AFTER_S", 0.3)
    _tree(files)
    for i in range(6):
        files.put(f"assets/{PLANT}/_patches/other/{i}.json", b"{}")
    asked = []

    async def submit(req, **kw):
        asked.append((req, get_request_user()))

    with TestClient(create_app(_settings(files.root))) as client:
        monkeypatch.setattr(client.app.state.rest.jobs, "submit", submit)
        for i in range(6):
            assert client.delete(f"/api/scopes/user:me/blobs/assets/{PLANT}/_patches/other/{i}.json").status_code == 200
        client.delete("/api/scopes/user:me/blobs/assets/_staging/s1/x")  # no collection
        _until(lambda: asked)
        time.sleep(0.4)
    [(req, user)] = asked
    assert user is None
    assert (req.target_format, req.scope, req.conversion_options) == ("asset_overview", SCOPE, {"collection": PLANT})


def test_a_worker_that_does_not_know_the_job_refuses_it(monkeypatch):
    """Its kind is then no synthetic one, and its key has no extension, so nothing takes it."""
    from ada.comms.rest.worker import routing

    monkeypatch.setattr(routing, "synthetic_kinds", lambda: frozenset({"asset_publish"}))
    key = "_synthetic/asset_overview/plant.ifc/overview"
    said = routing.misroute_reason("asset_overview", key, cap="base", source_ext_set={".ifc"}, ext_allow_set=None)
    assert said.startswith("misrouted")


# -- a server without a queue ---------------------------------------------------------------------


def _job_done(client, job_id: str) -> dict:
    out = {}

    def ended() -> bool:
        out.update(client.get(f"/api/convert/{job_id}").json())
        return out["status"] in ("done", "error")

    _until(ended)
    return out


def test_without_a_queue_a_publish_makes_it_and_a_second_one_soon_after(files, reads, monkeypatch):
    monkeypatch.setattr(co.OverviewMaker, "GAP_S", 1.0)
    _tree(files)
    body = {"provider": FIXTURE_PROVIDER_ID, "staging_id": "s1", "collection": "lines", "replace": True}
    with TestClient(create_app(_settings(files.root))) as client:
        for status in ("made", "later"):
            files.put("assets/_staging/s1/source.jsonl", fixture_source_bytes())
            answer = client.post("/api/scopes/user:me/assets/publish", json=body).json()
            job = _job_done(client, answer["job_id"])
            assert job["status"] == "done", job
            summary = (files.home / answer["derived_key"]).read_bytes()
            assert json.loads(gzip.decompress(summary))["overviews"] == {"lines": status}
            if status == "made":  # nothing is put off yet, so nothing replaces it while it is read
                before = files.stored("lines")["json"]["file"]
        _until(lambda: files.stored("lines").get("json", {}).get("file") not in (None, before))
        _until(lambda: "listed.json" in files.stored("lines"))
    reads.clear()
    assert _first_reads(files, "lines")[1]["cached"] is True
    assert _documents([k for k in reads if "/lines/" in k]) == []


# -- who may read it ------------------------------------------------------------------------------


@pytest.mark.parametrize("granted", [True, False])
def test_the_overview_is_the_holding_scopes_and_the_grants_decide(files, monkeypatch, reads, granted):
    from ada.comms.rest.routes import provider_store as ps

    from .test_provider_store_reads import _as_member, _grants

    ps.clear_store_cache()
    _tree(files)
    _geometry(files)
    files.root.joinpath("providers").mkdir(parents=True)
    shutil.move(files.home / "assets", files.root / "providers" / "assets")
    options = {"collection": PLANT}
    handler = asset_overview.AssetOverviewHandler()
    assert _run_job(handler, files.storage, "asset_overview", options, Scope.providers())["stage"] == "made"
    row = {"target_scope": "shared", "provider": "tree-maker", "collection": PLANT}
    _grants(monkeypatch, [{**row, "attributes": True, "geometry": granted}])
    reads.clear()
    with TestClient(create_app(_settings(files.root))) as client:
        client.app.state.db_pool = object()
        _as_member(client)
        rollup = client.get(f"/api/scopes/shared/assets/geometry/{PLANT}")
        listed = client.get("/api/scopes/shared/assets/collections", params={"sources": True}).json()
        assert client.get(f"/api/scopes/providers/assets/geometry/{PLANT}").status_code == 403
    if granted:
        assert rollup.status_code == 200 and rollup.json()["cached"] is True
        assert listed["sources"] == {PLANT: {"listed": True, "by": "tree"}}
        assert _documents(reads) == []
    else:
        assert rollup.status_code == 404 and listed == {"collections": [], "sources": {}}
    ps.clear_store_cache()
