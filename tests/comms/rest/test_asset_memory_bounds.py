"""What the asset routes hold of large documents is bounded for the PROCESS, in bytes.

One document can be tens of MB, so the limit that matters is the one every request, scope and cache
shares (``load_budget.ASSET_BUDGET``). Driven with small documents and a small budget."""

import asyncio
import gc
import gzip
import json
import os
import tempfile
import time
import tracemalloc
from types import SimpleNamespace

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-assets-"))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ada.assets.keys import asset_key  # noqa: E402
from ada.assets.manifest import AssetManifest  # noqa: E402
from ada.assets.projection import (  # noqa: E402
    HierarchyReader,
    build_hierarchy,
    head_has_rows,
)
from ada.comms.rest import collection_overview as overview  # noqa: E402
from ada.comms.rest import hierarchy_patches as hp  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.load_budget import (  # noqa: E402
    ASSET_BUDGET,
    MemoryBudget,
    Overloaded,
    SharedWork,
    TooLarge,
    Underestimated,
    in_thread,
    while_connected,
)
from ada.comms.rest.routes import assets as routes  # noqa: E402
from ada.comms.rest.scope import Scope  # noqa: E402
from ada.comms.rest.storage import FileEntry  # noqa: E402

from .test_asset_routes import _settings  # noqa: E402

R1, R2 = "20260901T100000Z", "20260902T100000Z"
SCOPE = Scope.shared()
MB = 1024 * 1024


def _hierarchy(collection: str, n: int, prefix: str = "n", root: str | None = None) -> bytes:
    ids = [root or f"{prefix}0", *(f"{prefix}{i}" for i in range(1, n))][:n]
    nodes = [
        {"id": x, "parent": None if i == 0 else ids[(i - 1) // 4], "label": f"Item {i}", "kind": "x"}
        for i, x in enumerate(ids)
    ]
    return build_hierarchy(provider="maker", collection=collection, produced_at="t", nodes=nodes).to_json()


def _manifest(collection: str, subject: str, revision: str = R1, delivery: str = "none") -> bytes:
    return AssetManifest(
        provider="maker",
        collection=collection,
        subject=subject,
        revision=revision,
        node=None if subject == collection else subject,
        produced_at="t",
        published_at="t",
        delivery=delivery,
    ).to_json()


def _patch(collection: str, delete=(), upsert=()) -> bytes:
    return json.dumps(
        {
            "schema": "ada.assets/hierarchy-patch@1",
            "provider": "maker",
            "collection": collection,
            "cols": ["id", "parent", "label", "kind", "leaf", "delivery"],
            "upsert": [list(u) for u in upsert],
            "delete": list(delete),
            "at": "20260905T100000Z",
            "applies_over": {},
        }
    ).encode()


class _Store:
    """An in-memory store that records what is read, and how much of it at once."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.hierarchies = 0  # whole hierarchy documents read
        self.ranges = 0
        self.manifests = 0
        self.held: asyncio.Event | None = None  # set: hierarchy reads wait for it

    def tree(self, collection: str, n: int, revision: str = R1) -> None:
        self.blobs[asset_key(collection, collection, revision, "hierarchy.json")] = _hierarchy(collection, n)
        self.blobs[asset_key(collection, collection, revision, "asset.json")] = _manifest(
            collection, collection, revision
        )

    async def list_prefix(self, scope, prefix):
        return [FileEntry(key=k, size=len(v), last_modified="t") for k, v in self.blobs.items() if k.startswith(prefix)]

    async def list_child_names(self, scope, prefix):
        return sorted({k[len(prefix) :].split("/")[0] for k in self.blobs if k.startswith(prefix)})

    async def head(self, scope, key):
        return {"size": len(self.blobs[key])} if key in self.blobs else None

    async def get_range(self, scope, key, start, length):
        self.ranges += 1
        if key not in self.blobs:
            raise FileNotFoundError(key)
        return self.blobs[key][start : start + length]

    async def get_bytes(self, scope, key):
        if key not in self.blobs:
            raise FileNotFoundError(key)
        self.manifests += key.endswith("/asset.json")
        await asyncio.sleep(0)
        raw = self.blobs[key]
        return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw

    async def iter_raw(self, scope, key):
        if key not in self.blobs:
            raise FileNotFoundError(key)
        if key.endswith("/hierarchy.json"):
            self.hierarchies += 1
            if self.held is not None:
                await self.held.wait()
        for at in range(0, len(self.blobs[key]), 5000):
            await asyncio.sleep(0)
            yield self.blobs[key][at : at + 5000]

    async def put_bytes(self, scope, key, data, **_kw):
        self.blobs[key] = data

    async def delete(self, scope, key):
        self.blobs.pop(key, None)


@pytest.fixture(autouse=True)
def _fresh():
    routes.clear_asset_spine_cache()
    routes.clear_asset_attributes_cache()
    gc.collect()  # what the test before left in a traceback is charged until then
    yield
    routes.clear_asset_spine_cache()
    routes.clear_asset_attributes_cache()


@pytest.fixture
def budget(monkeypatch):
    """The asset budget, made ``total`` bytes large and to take every request in turn."""

    def set_budget(total: int, *, max_waiting=None, max_wait_s=None, small=0) -> MemoryBudget:
        for name, value in {"total": total, "max_waiting": max_waiting, "max_wait_s": max_wait_s, "peak": 0}.items():
            monkeypatch.setattr(ASSET_BUDGET, name, value)
        monkeypatch.setattr(ASSET_BUDGET, "SMALL", small, raising=False)
        return ASSET_BUDGET

    return set_budget


def _only_kept_is_left(budget: MemoryBudget) -> None:
    """Every reservation and answer was given back: what is counted goes with what is kept."""
    gc.collect()
    budget.forget(lambda key: True)
    gc.collect()
    assert (budget.in_use, budget.waiting) == (0, 0)


class _Request:
    """The part of a request the routes read; ``gone`` is set when its caller hangs up."""

    def __init__(self) -> None:
        self.headers = {"accept-encoding": "gzip"}
        self.app = SimpleNamespace(state=SimpleNamespace(db_pool=None))
        self.gone = asyncio.Event()

    async def receive(self) -> dict:
        await self.gone.wait()
        return {"type": "http.disconnect"}


def _ctx(store: _Store):
    return SimpleNamespace(storage=store)


def _rollup(store: _Store, collection: str, request=None):
    return routes.api_asset_geometry(collection, request or _Request(), scope_obj=SCOPE, ctx=_ctx(store))


def _tree(store: _Store, collection: str, parent=None, revision: str = R1):
    return routes.api_asset_tree(
        "published",
        collection,
        _Request(),
        root=None,
        depth=1,
        revision=revision,
        parent=parent,
        scope_obj=SCOPE,
        ctx=_ctx(store),
    )


# -- one limit for the process -------------------------------------------------------------------


def _rollup_cost(store: _Store, collection: str) -> int:
    """What the roll-up of a collection that is one small tree reserves."""
    size = len(store.blobs[asset_key(collection, collection, R1, "hierarchy.json")]) * overview.ASSUMED_GZIP_RATIO
    return overview.load_cost(size) + overview.EDGES_COST * size + overview.rollup_base(2)


def _status(answers) -> list[int]:
    return [a.status_code for a in answers]


@pytest.mark.parametrize("users", [1, 6])
def test_what_is_held_stays_within_the_budget_over_all_requests(budget, users):
    """Collections of several sizes, some patched, several users, every route, more than fits."""
    store = _Store()
    names = [f"area{i:02d}" for i in range(18)]
    for i, name in enumerate(names):
        store.tree(name, (20, 1500, 6000)[i % 3])
        if i % 4 == 0:
            store.blobs[f"assets/{name}/_patches/hierarchy/20260905T100000000000Z-ab12.json"] = _patch(
                name, delete=["n3"], upsert=[("new", "n1", "New", "x", 1, "")]
            )
    raw = sum(len(v) for k, v in store.blobs.items() if k.endswith("/hierarchy.json"))
    shared = budget(8 * MB)
    readers, most = [], 0
    real = routes.HierarchyReader

    class Counted(real):
        def feed(self, stored):
            nonlocal most
            super().feed(stored)
            most = max(most, sum(r.held_bytes for r in readers))

        def __init__(self, **kw):
            super().__init__(**kw)
            readers.append(self)

        def close(self):
            readers.remove(self)
            super().close()

    async def run():
        calls = []
        for user in range(users):
            for name in names[user:] + names[:user]:
                calls += [_tree(store, name), _tree(store, name, parent="n0"), _rollup(store, name)]
        return await asyncio.gather(*calls)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(routes, "HierarchyReader", Counted)
        patched.setattr(overview, "HierarchyReader", Counted)
        answers = asyncio.run(asyncio.wait_for(run(), 15))
    assert set(_status(answers)) == {200}
    del answers
    assert shared.peak <= shared.total + 64 * 1024 * len(names)  # answers of a few KB
    assert 0 < most < shared.total
    assert store.hierarchies < 3 * len(names) * (2 + users)
    assert raw * 5 > shared.total  # parsed, they would not have fitted
    _only_kept_is_left(shared)


def test_answers_do_not_depend_on_the_room_there_is(budget):
    store = _Store()
    store.tree("plant", 900)
    store.blobs["assets/plant/_patches/hierarchy/20260905T100000000000Z-ab12.json"] = _patch(
        "plant", delete=["n3"], upsert=[("n7", "n2", "Moved", "x", 1, ""), ("new", "n7", "New", "x", 1, "")]
    )

    def bodies() -> list:
        routes.clear_asset_spine_cache()
        out = [asyncio.run(_tree(store, "plant", parent=p)).body for p in (None, "plant", "n0", "n2", "n7", "nowhere")]
        return [json.loads(gzip.decompress(b) if b[:2] == b"\x1f\x8b" else b) for b in out]

    budget(512 * MB)
    roomy = bodies()
    budget(4 * MB)
    assert bodies() == roomy
    whole, top, _, below_n2, below_n7, nowhere = roomy
    ids = [r[0] for r in whole["rows"]]
    assert "n3" not in ids and "n13" not in ids and ids[-1] == "new"  # n13 hangs under n3
    assert [r[0] for r in top["rows"]] == ["n0"]
    assert [r[-1] for r in below_n2["rows"] if r[0] == "n7"] == [5]  # its four, and the new one
    assert [r[0] for r in below_n7["rows"]] == ["n29", "n30", "n31", "n32", "new"]
    assert nowhere["rows"] == []


def test_a_document_too_large_for_the_budget_is_a_413_and_the_rest_goes_on(budget):
    store = _Store()
    store.tree("huge", 40_000)
    store.tree("small", 30)
    shared = budget(4 * MB)

    async def run():
        calls = [_tree(store, "huge"), _tree(store, "huge", parent="n0"), _rollup(store, "huge")]
        others = [_tree(store, "small"), _tree(store, "small", parent="n0"), _rollup(store, "small")]
        return await asyncio.gather(*calls, *others, return_exceptions=True)

    answers = asyncio.run(asyncio.wait_for(run(), 15))
    assert _status(answers) == [413, 413, 413, 200, 200, 200]
    assert "'huge'" in answers[0].detail and "too large for this server" in answers[0].detail
    assert "Retry-After" not in (answers[0].headers or {})
    assert {n: v["by"] for n, v in _sources(store).items()} == {"huge": "tree", "small": "tree"}
    del answers
    _only_kept_is_left(shared)


@pytest.mark.parametrize("trailer", ["true", "false"])
def test_a_small_object_that_holds_a_very_large_document_is_not_read_to_its_end(budget, trailer):
    """What a gzipped object unpacks to is counted while it is read, whatever its size promised."""
    store = _Store()
    store.tree("plant", 1)
    row = json.dumps(["n", "n0", "x" * 300, "x", 1, ""]).encode()
    raw = _hierarchy("plant", 1)
    at = raw.index(b'"rows":[') + len(b'"rows":[')
    raw = raw[:at] + (row + b",") * 60_000 + raw[at:]
    packed = gzip.compress(raw)
    if trailer == "false":
        packed = packed[:-4] + (1000).to_bytes(4, "little")
    store.blobs[asset_key("plant", "plant", R1, "hierarchy.json")] = packed
    assert len(raw) > 16 * MB and len(packed) < 200_000
    shared = budget(8 * MB)
    seen = []
    real = routes.HierarchyReader

    class Watched(real):
        def feed(self, stored):
            seen.append(self)
            super().feed(stored)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(routes, "HierarchyReader", Watched)
        with pytest.raises(HTTPException) as refused:
            asyncio.run(asyncio.wait_for(_tree(store, "plant"), 60))
    assert refused.value.status_code == 413
    assert all(r._reader.raw_bytes < shared.total + 2 * MB for r in seen)
    refused = None
    seen.clear()
    _only_kept_is_left(shared)


@pytest.mark.parametrize(
    "stored, status",
    [(None, 404), (b"{", 502), (gzip.compress(b'{"rows":[]}'), 502), (gzip.compress(b"[" * 9000)[:-30], 502)],
)
def test_a_document_that_cannot_be_read_gives_its_room_back(budget, stored, status):
    store = _Store()
    store.tree("plant", 5)
    key = asset_key("plant", "plant", R1, "hierarchy.json")
    store.blobs.pop(key)
    if stored is not None:
        store.blobs[key] = stored
    shared = budget(64 * MB)
    for parent in (None, "n0"):
        with pytest.raises(HTTPException) as failed:
            asyncio.run(_tree(store, "plant", parent=parent))
        assert failed.value.status_code == status
    assert asyncio.run(_rollup(store, "plant")).status_code == 200  # an unreadable tree places nothing
    failed = None
    _only_kept_is_left(shared)


def test_a_refused_document_is_out_of_memory_when_its_room_is_given_back(budget):
    """Though the traceback of the refusal is still there, and no collector ran."""
    store = _Store()
    store.tree("plant", 60_000)
    size = len(store.blobs[asset_key("plant", "plant", R1, "hierarchy.json")])
    shared = budget(int(size * 1.4))
    gc.collect()
    gc.disable()
    tracemalloc.start()
    try:
        for call in (_tree(store, "plant"), _tree(store, "plant", parent="n0"), _rollup(store, "plant")):
            with pytest.raises(TooLarge) as refused:
                asyncio.run(call)
            assert refused.value.__traceback__ is not None
            assert shared.in_use == 0
            assert tracemalloc.get_traced_memory()[0] < size // 8
    finally:
        tracemalloc.stop()
        gc.enable()


def test_a_store_that_fails_midway_gives_its_room_back(budget):
    store = _Store()
    store.tree("plant", 900)
    shared = budget(64 * MB)
    real = store.iter_raw

    async def cut_off(scope, key):
        async for chunk in real(scope, key):
            yield chunk
            raise OSError("the store hung up")

    store.iter_raw = cut_off
    for call in (_tree(store, "plant"), _tree(store, "plant", parent="n0"), _rollup(store, "plant")):
        with pytest.raises(OSError):
            asyncio.run(call)
    _only_kept_is_left(shared)


def test_work_that_goes_on_after_its_caller_left_still_counts(budget):
    store = _Store()
    store.tree("plant", 300)
    shared = budget(64 * MB)

    async def run():
        store.held = asyncio.Event()
        leaver = _Request()
        left = asyncio.ensure_future(_rollup(store, "plant", leaver))
        while not store.hierarchies:
            await asyncio.sleep(0.001)
        during = shared.in_use
        leaver.gone.set()
        with pytest.raises(HTTPException):
            await left
        await asyncio.sleep(0.01)
        assert shared.in_use == during >= _rollup_cost(store, "plant")
        store.held.set()
        while shared.in_use:
            await asyncio.sleep(0.001)

    asyncio.run(asyncio.wait_for(run(), 20))
    assert any(k.startswith("_derived/assets/_geometry/plant/") for k in store.blobs)


def test_a_cancelled_reader_holds_its_room_until_its_thread_is_done():
    budget = MemoryBudget(10 * MB)

    async def run():
        async def use(held):
            await in_thread(time.sleep, 0.1)

        task = asyncio.ensure_future(budget.run(5 * MB, use))
        await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.sleep(0.02)
        assert budget.in_use == 5 * MB
        with pytest.raises(asyncio.CancelledError):
            await task
        assert budget.in_use == 0

    asyncio.run(run())


def test_work_that_needs_more_than_it_said_gets_the_whole_budget_once():
    budget, given = MemoryBudget(10 * MB), []

    async def needs(bytes_, held):
        given.append(held.cost)
        held.need(bytes_)
        return "done"

    assert asyncio.run(budget.run(MB, lambda held: needs(9 * MB, held))) == "done"
    assert given == [MB, 10 * MB]
    with pytest.raises(TooLarge) as refused:
        asyncio.run(budget.run(MB, lambda held: needs(11 * MB, held)))
    assert refused.value.status_code == 413 and budget.in_use == 0


def test_a_few_rows_do_not_wait_behind_a_large_document_but_are_bounded_too():
    budget = MemoryBudget(16 * MB, max_wait_s=0.01)

    async def run():
        async with budget.reserve(16 * MB):
            async with budget.reserve(budget.SMALL), budget.reserve(budget.SMALL):
                async with budget.reserve(budget.SMALL), budget.reserve(budget.SMALL):
                    with pytest.raises(Overloaded):
                        async with budget.reserve(budget.SMALL):
                            pass
        assert budget.in_use == 0

    asyncio.run(run())


def test_the_budget_counts_the_decoded_size_of_a_gzipped_document():
    raw = _hierarchy("plant", 60_000)
    store = _Store()
    store.blobs["zipped"], store.blobs["plain"], store.blobs["small"] = gzip.compress(raw), raw, b"x" * 100

    def size(key):
        return asyncio.run(overview.raw_size(store, SCOPE, key, len(store.blobs[key]), ASSET_BUDGET.largest))

    assert len(store.blobs["zipped"]) > overview.PROBE_ABOVE_BYTES
    assert size("zipped") == size("plain") == len(raw)
    assert size("small") == 100 * overview.ASSUMED_GZIP_RATIO


def test_an_open_tree_goes_ahead_of_waiting_rollups():
    budget = MemoryBudget(10)
    budget.SMALL = 0
    order = []

    async def use(name, urgent):
        async with budget.reserve(10, urgent=urgent):
            order.append(name)
            await asyncio.sleep(0.005)

    async def run():
        tasks = [asyncio.ensure_future(use(f"rollup{i}", False)) for i in range(3)]
        await asyncio.sleep(0)
        await asyncio.gather(*tasks, use("tree", True))

    asyncio.run(run())
    assert order == ["rollup0", "tree", "rollup1", "rollup2"]
    assert (budget.in_use, budget.waiting) == (0, 0)


# -- too much, and nobody waiting ------------------------------------------------------------------


def test_too_long_a_queue_is_a_503_with_retry_after(tmp_path, budget, monkeypatch):
    """Over HTTP, so the header is the one a browser gets."""
    full = budget(64 * MB, max_waiting=0)
    monkeypatch.setattr(full, "in_use", 64 * MB)  # something large is being read
    root = tmp_path / "users" / "local-dev"
    store = _Store()
    store.tree("plant", 5)
    for key, data in store.blobs.items():
        (root / key).parent.mkdir(parents=True, exist_ok=True)
        (root / key).write_bytes(data)
    with TestClient(create_app(_settings(tmp_path))) as client:
        for path in (
            "geometry/plant",
            f"tree/published/plant?revision={R1}",
            f"tree/published/plant?revision={R1}&parent=n0",
        ):
            r = client.get(f"/api/scopes/user:me/assets/{path}")
            assert r.status_code == 503, r.text
            assert int(r.headers["retry-after"]) > 0
        # The question for all collections needs no hierarchy, so it answers all the same.
        r = client.get("/api/scopes/user:me/assets/collections?sources=true")
        assert r.json()["sources"] == {"plant": {"listed": True, "by": "tree"}}


def test_waiting_too_long_is_a_503_and_leaves_the_queue_clean():
    budget = MemoryBudget(10, max_wait_s=0.01)
    budget.SMALL = 0

    async def run():
        async with budget.reserve(10):
            with pytest.raises(Overloaded) as refused:
                async with budget.reserve(1):
                    pass
        assert refused.value.status_code == 503 and int(refused.value.headers["Retry-After"]) > 0
        async with budget.reserve(10):  # nothing of the refused one is left behind
            pass
        assert (budget.in_use, budget.waiting) == (0, 0)

    asyncio.run(run())


def test_a_queued_rollup_whose_caller_left_is_not_run(budget):
    store = _Store()
    for name in ("first", "left", "stays"):
        store.tree(name, 10)
    waiting = budget(_rollup_cost(store, "first"))

    async def run():
        store.held = asyncio.Event()
        leaver = _Request()
        first = asyncio.ensure_future(_rollup(store, "first"))
        while not store.hierarchies:
            await asyncio.sleep(0)
        left = asyncio.ensure_future(_rollup(store, "left", leaver))
        stays = asyncio.ensure_future(_rollup(store, "stays"))
        while waiting.waiting < 2:
            await asyncio.sleep(0.001)
        leaver.gone.set()
        with pytest.raises(HTTPException) as gone:
            await left
        assert gone.value.status_code == 499
        await asyncio.sleep(0.01)
        assert waiting.waiting == 1
        store.held.set()
        await asyncio.gather(first, stays)

    asyncio.run(asyncio.wait_for(run(), 20))
    cached = {k.split("/")[3] for k in store.blobs if k.startswith("_derived/assets/_geometry/")}
    assert cached == {"first", "stays"}
    assert store.hierarchies == 2


def test_a_caller_that_hangs_up_is_noticed_through_the_whole_app(tmp_path, budget, monkeypatch):
    """As the server tells it: a message to the app, which passes the middleware on its way."""
    full = budget(64 * MB)
    monkeypatch.setattr(full, "in_use", 64 * MB)  # something large is being read
    store = _Store()
    store.tree("plant", 5)
    for key, data in store.blobs.items():
        (tmp_path / "users" / "local-dev" / key).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "users" / "local-dev" / key).write_bytes(data)
    app = create_app(_settings(tmp_path))
    path = "/api/scopes/user:me/assets/geometry/plant"

    async def run():
        hung_up, asked = asyncio.Event(), False

        async def receive():
            nonlocal asked
            if not asked:
                asked = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await hung_up.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            pass

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"viewer")],
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 80),
        }
        request = asyncio.ensure_future(app(scope, receive, send))
        while not full.waiting:
            await asyncio.sleep(0.001)
        await asyncio.sleep(0.05)
        assert full.waiting == 1
        hung_up.set()
        await request
        await asyncio.sleep(0.01)
        assert full.waiting == 0

    asyncio.run(asyncio.wait_for(run(), 20))


def test_equal_requests_share_one_computation_until_the_last_caller_leaves():
    shared, runs = SharedWork(), []

    async def run():
        go = asyncio.Event()

        async def compute(work):
            runs.append(1)
            await go.wait()
            return "answer"

        callers = [asyncio.ensure_future(shared.run("key", compute)) for _ in range(3)]
        await asyncio.sleep(0.001)
        callers[0].cancel()
        await asyncio.sleep(0.001)
        assert len(shared) == 1  # two still wait for it
        go.set()
        assert await asyncio.gather(*callers[1:]) == ["answer", "answer"]
        go.clear()
        last = asyncio.ensure_future(shared.run("key", compute))
        await asyncio.sleep(0.001)
        last.cancel()
        await asyncio.sleep(0.001)
        assert len(shared) == 0

    asyncio.run(run())
    assert len(runs) == 2


def test_started_work_is_finished_when_its_caller_leaves():
    done = []

    async def compute(work):
        work.started = True
        await asyncio.sleep(0.01)
        done.append(1)

    async def run():
        caller = asyncio.ensure_future(while_connected(None, SharedWork().run("key", compute)))
        await asyncio.sleep(0.001)
        caller.cancel()
        await asyncio.sleep(0.03)

    asyncio.run(run())
    assert done == [1]


# -- what the caches hold --------------------------------------------------------------------------


def _spine(raw: bytes, subject: str) -> "routes._Spine":
    reader = HierarchyReader()
    reader.feed(raw)
    reader.finish()
    spine = routes._Spine.read(reader, subject)
    reader.close()
    return spine


@pytest.mark.parametrize("label", [2, 60, 900])
def test_a_spine_is_counted_by_what_it_holds(label):
    nodes = [
        {"id": f"n{i}", "parent": f"n{i // 5}" if i else None, "label": "x" * label, "kind": "x"}
        for i in range(1_200_000 // (label + 40))
    ]
    raw = build_hierarchy(provider="maker", collection="plant", produced_at="t", nodes=nodes).to_json()
    del nodes
    tracemalloc.start()
    try:
        spine = _spine(raw, "plant")
        gc.collect()
        held = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
    assert 0.9 * held < spine.held_bytes < 1.1 * held
    assert held < overview.LOAD_COST * len(raw)


def test_what_is_kept_gives_way_to_what_is_read_oldest_first(budget):
    store = _Store()
    for i in range(6):
        store.tree(f"c{i}", 200)
    held = _spine(_hierarchy("c0", 200), "c0").held_bytes
    shared = budget(64 * MB)

    def kept() -> list[str]:
        return [key[2].split("/")[1] for key in shared._kept if key[0] == "spine"]

    async def run():
        for i in range(6):
            await _tree(store, f"c{i}", parent="n0")
        await _tree(store, "c0", parent="n0")
        gc.collect()
        assert kept() == ["c1", "c2", "c3", "c4", "c5", "c0"]
        assert 0.9 * 6 * held < shared.in_use < 1.1 * 6 * held
        room = shared.largest
        shared._take(shared.total - room)  # something else goes on
        async with shared.reserve(room - int(3.5 * held)):
            assert kept() == ["c4", "c5", "c0"]
        async with shared.reserve(room):
            assert kept() == []
        shared._release(shared.total - room)

    asyncio.run(run())


def test_a_patched_view_and_the_patches_are_counted_and_given_up_too(budget):
    store = _Store()
    store.tree("plant", 50)
    store.blobs["assets/plant/_patches/hierarchy/20260905T100000000000Z-ab12.json"] = _patch("plant", delete=["n3"])
    shared = budget(64 * MB)

    async def run():
        await _tree(store, "plant", parent="n0")
        gc.collect()
        assert {key[0] for key in shared._kept} == {"spine", "patch", "view"}
        shared._take(8 * MB)  # something else goes on
        async with shared.reserve(shared.largest):
            assert not shared._kept
            assert shared.in_use == shared.total
        shared._release(8 * MB)

    asyncio.run(run())


@pytest.mark.parametrize("rows", [0, 1, 300, 4500])
@pytest.mark.parametrize("zipped", [True, False])
@pytest.mark.parametrize("parent", [None, "plånt"])
def test_a_tree_is_put_together_from_its_text_as_from_its_rows(rows, zipped, parent):
    slice_ = build_hierarchy(
        provider="maker",
        collection="plånt",
        produced_at="t",
        nodes=[{"id": f"n{i}", "parent": None, "label": 'a "b" ø', "kind": "x"} for i in range(rows)],
        view={"root_kinds": ["x"]},
    )
    body = routes._encode_tree(_spine(slice_.to_json(), "plånt"), None, parent, zipped)
    assert body.encoded == (zipped and rows > 300)
    said = json.loads(gzip.decompress(body.data) if body.encoded else body.data)
    wanted = routes._slice_to_dict(slice_)
    if parent is not None:
        wanted["cols"].append("children")
        wanted = {**wanted, "rows": [[*r, 0] for r in wanted["rows"]], "parent": parent, "depth": 1}
    assert said == wanted


def test_a_patch_is_kept_once_and_an_unreadable_one_is_left_out(budget):
    store = _Store()
    store.blobs["a"], store.blobs["b"] = _patch("plant", delete=["n3"]), b"{"
    shared = budget(64 * MB)

    async def read(held):
        return [p.delete for p in await hp.read_hierarchy_patches(store, SCOPE, ["a", "b", "gone"], held)]

    assert asyncio.run(shared.run(MB, read)) == [("n3",)]
    store.blobs.clear()
    assert asyncio.run(shared.run(MB, read)) == [("n3",)]
    with pytest.raises(Underestimated):
        store.blobs["big"] = _patch("plant", delete=["n"] * 1000)
        asyncio.run(hp.read_hierarchy_patches(store, SCOPE, ["big"], SimpleNamespace(budget=shared, need=_nothing)))


def _nothing(bytes_: int) -> None:
    raise Underestimated(bytes_)


# -- which collections are sources -------------------------------------------------------------------


def _edge_cases(store: _Store) -> None:
    def put(collection, subject, name, data, revision=R1):
        store.blobs[asset_key(collection, subject, revision, name)] = data

    store.tree("tree", 30)
    store.tree("empty-tree", 0)
    store.tree("newest-empty", 30)
    store.tree("newest-empty", 0, R2)
    store.tree("zipped", 30)
    key = asset_key("zipped", "zipped", R1, "hierarchy.json")
    store.blobs[key] = gzip.compress(store.blobs[key])
    put("unfinished", "unfinished", "hierarchy.json", _hierarchy("unfinished", 9))  # no manifest
    put("mesh", "s", "asset.json", _manifest("mesh", "s", delivery="mesh"))
    put("library", "s", "asset.json", _manifest("library", "s"))
    put("superseded", "s", "asset.json", _manifest("superseded", "s", delivery="mesh"))
    put("superseded", "s", "asset.json", _manifest("superseded", "s", R2), R2)
    put("on-itself", "on-itself", "asset.json", _manifest("on-itself", "on-itself", delivery="mesh"))
    put("spine-only", "s", "asset.json", _manifest("spine-only", "s"))
    put("spine-only", "s", "hierarchy.json", _hierarchy("spine-only", 9, root="s"))
    put("broken-manifest", "s", "asset.json", b"{")
    for name, doc in {
        "other-schema": {"schema": "other@9", "rows": [[1]]},
        "no-cols": {
            "schema": "ada.assets/hierarchy@1",
            "provider": "p",
            "collection": "c",
            "produced_at": "t",
            "rows": [],
        },
    }.items():
        store.tree(name, 0)
        put(name, name, "hierarchy.json", json.dumps(doc).encode())
    # The rows first: the head cannot tell whether the header that follows is one core reads.
    store.tree("rows-first", 9)
    doc = json.loads(_hierarchy("rows-first", 900))
    put("rows-first", "rows-first", "hierarchy.json", json.dumps({"rows": doc.pop("rows"), **doc}).encode())
    # Patches: one that deletes the only geometry, one that deletes something else, one above it.
    patched = {
        "deleted": _patch("deleted", delete=["s"]),
        "deleted-other": _patch("deleted-other", delete=["t"]),
        "deleted-above": _patch("deleted-above", delete=["top"], upsert=[("s", "top", "s", "x", 0, "")]),
        "moved": _patch("moved", upsert=[("s", None, "s", "x", 0, "")]),
    }
    for name, patch in patched.items():
        put(name, "s", "asset.json", _manifest(name, "s", delivery="mesh"))
        store.blobs[f"assets/{name}/_patches/hierarchy/20260905T100000000000Z-ab12.json"] = patch
    store.tree("deleted-with-tree", 9)
    put("deleted-with-tree", "n1", "asset.json", _manifest("deleted-with-tree", "n1", delivery="mesh"))
    store.blobs["assets/deleted-with-tree/_patches/hierarchy/20260905T100000000000Z-ab12.json"] = _patch(
        "deleted-with-tree", delete=["n0"]
    )
    store.blobs["assets/malformed/stray.txt"] = b"x"


def _sources(store: _Store) -> dict[str, dict]:
    answer = asyncio.run(routes.api_asset_collections(_Request(), sources=True, scope_obj=SCOPE, ctx=_ctx(store)))
    return json.loads(answer.body)["sources"]


def test_the_answer_for_all_collections_is_the_one_their_rollups_give():
    store = _Store()
    _edge_cases(store)
    said = _sources(store)

    async def by_rollup(name: str) -> bool:
        body = json.loads((await _rollup(store, name)).body)
        sections = [body["any"], *body["providers"].values()]
        return any(s["here"] or s["below"] for s in sections) or body["stats"]["rows"] > 0

    names = sorted({k.split("/")[1] for k in store.blobs if k.startswith("assets/")})
    assert {n: v["listed"] for n, v in said.items()} == {n: asyncio.run(by_rollup(n)) for n in names}
    # Both answers occur, or the comparison says little.
    assert {v["by"] for v in said.values()} == {"tree", "geometry", "rollup", "none"}
    assert not said["deleted"]["listed"] and said["deleted-other"]["listed"]


def test_all_collections_are_answered_without_parsing_a_hierarchy_and_remembered():
    store = _Store()
    for i in range(70):
        store.tree(f"area{i:02d}", 500)
        for k in range(20):
            node = f"n{k}"
            store.blobs[asset_key(f"area{i:02d}", node, R1, "asset.json")] = _manifest(f"area{i:02d}", node)
    first = _sources(store)
    assert first == {f"area{i:02d}": {"listed": True, "by": "tree"} for i in range(70)}
    assert (store.hierarchies, store.manifests, store.ranges) == (0, 0, 70)
    assert _sources(store) == first
    assert store.ranges == 70  # the second answer costs the listings alone
    store.tree("area00", 0, R2)
    store.blobs.pop(asset_key("area00", "area00", R1, "hierarchy.json"))
    assert _sources(store)["area00"] == {"listed": False, "by": "none"}  # a publish moves the token


def test_a_collection_that_cannot_be_read_stays_listed():
    store = _Store()
    store.tree("plant", 5)
    store.blobs[asset_key("broken", "s", R1, "asset.json")] = b""
    real = store.get_bytes

    async def failing(scope, key):
        if "/broken/" in key:
            raise OSError("the store hung up")
        return await real(scope, key)

    store.get_bytes = failing
    assert _sources(store) == {
        "plant": {"listed": True, "by": "tree"},
        "broken": {"listed": True, "by": "unreadable"},
    }


def test_the_names_alone_are_answered_as_before():
    store = _Store()
    store.tree("plant", 5)
    answer = asyncio.run(routes.api_asset_collections(_Request(), sources=False, scope_obj=SCOPE, ctx=_ctx(store)))
    assert json.loads(answer.body) == {"collections": ["plant"]}


def test_a_head_answers_only_for_a_header_core_reads():
    whole = _hierarchy("plant", 400)
    assert head_has_rows(whole[:4096]) is True
    assert head_has_rows(gzip.compress(whole)[:512]) is True
    assert head_has_rows(_hierarchy("plant", 0)) is False
    assert head_has_rows(whole[:40]) is None
    assert head_has_rows(b"") is None
    assert head_has_rows(b"\x1f\x8bnot gzip") is None
    assert head_has_rows(whole.replace(b"hierarchy@1", b"hierarchy@2")) is None
    assert head_has_rows(whole.replace(b'"kind"', b'"other"', 1)) is None
