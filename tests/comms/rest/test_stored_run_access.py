"""A stored document may name a simulation run's file that the request does not: who may see the run is
asked with what the document says (``routes.clash_access``, ``routes.element_links``, ``routes.fea_objects``)."""

# ruff: noqa: F811 -- a test takes an imported fixture by its name

from __future__ import annotations

import asyncio
import gzip
import io
import json
import time
import zipfile
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from ada.assoc.keys import file_key, key_ancestors  # noqa: E402
from ada.assoc.records import LinkRow  # noqa: E402
from ada.clash.result import ClashResult  # noqa: E402
from ada.clash.sidecar import group_geometry_sha256  # noqa: E402
from ada.comms.rest import clash_details, local_jobs, simulation_runs  # noqa: E402
from ada.comms.rest.assoc_links import link_store  # noqa: E402
from ada.comms.rest.routes import element_links  # noqa: E402
from ada.comms.rest.scope import Scope  # noqa: E402

from .test_plugin_access import (  # noqa: E402, F401 -- fixtures
    _refused,
    gated,
    stored_run,
)
from .test_run_file_access import (  # noqa: E402, F401 -- fixtures
    API,
    SCOPE,
    _contacts,
    _counted,
    _files,
    _forget,
    _turn_on,
    member,
    server,
)


def _group(file: str) -> dict:
    """A saved group with one element of ``file``, and one of a file that belongs to no run."""
    targets = [{"kind": "file", "source_key": key} for key in (file, "models/b.ifc")]
    return {"id": "g1", "name": "Group", "members": [{"target": t, "element": "b1", "path": ["b1"]} for t in targets]}


def _store_group_run(server, run_id: str, file: str, minute: int) -> str:
    """Stores a run over ``_group(file)``; its key."""
    group = _group(file)
    parts = [
        {"key": f"_derived/{m['target']['source_key']}.glb", "sha256": "cd" * 32, "source": m["target"]}
        for m in group["members"]
    ]
    doc = {
        **_contacts({"kind": "group", "group_id": "g1"}),
        "run_id": run_id,
        "created_at": f"2026-01-01T00:{minute:02d}:00Z",
        "geometry": {"key": "group:g1", "sha256": group_geometry_sha256(parts), "up_axis": "z", "parts": parts},
        "group": group,
    }
    r = server.post(f"{API}/clash-contacts/runs", json={"run": doc, "annotate": False})
    assert r.status_code == 200, r.text
    return r.json()["run_key"]


def _reads(server, monkeypatch) -> list[str]:
    """The keys read from storage from now on."""
    store, keys = server.app.state.rest.storage, []
    real = store.get_bytes

    async def counted(scope, key, *args, **kw):
        keys.append(key)
        return await real(scope, key, *args, **kw)

    monkeypatch.setattr(store, "get_bytes", counted)
    return keys


# --- the runs of a saved group -------------------------------------------------------------------

GROUP = {"target": json.dumps({"kind": "group", "group_id": "g1"})}


def _listed(server) -> dict:
    """What each route that lists or picks runs answers: run ids."""
    get = lambda path, **params: server.get(f"{API}/clash-contacts/{path}", params=params)  # noqa: E731

    def one(r):
        return r.json()["run"]["run_id"] if r.status_code == 200 else r.status_code

    return {
        "recent": [r["run_id"] for r in get("recent").json()["runs"]],
        "runs": [r["run_id"] for r in get("runs", **GROUP).json()["runs"]],
        "latest": one(get("latest")),
        "latest of the group": one(get("latest", **GROUP)),
        "joints": one(get("joints", key="latest", **GROUP)),
    }


def test_the_lists_of_runs_ask_with_what_a_group_run_was_measured_on(server):
    _turn_on(server)
    hidden = _store_group_run(server, "r2", server.run_key, 2)
    _store_group_run(server, "r1", "models/a.ifc", 1)
    everything = {"recent": ["r2", "r1"], "runs": ["r2", "r1"]}
    assert _listed(server) == {**everything, "latest": "r2", "latest of the group": "r2", "joints": "r2"}
    server.switches.rows.clear()
    assert _refused(server.get(f"{API}/clash-contacts/run", params={"key": hidden}))
    seen = {"recent": ["r1"], "runs": ["r1"], "latest": "r1", "latest of the group": "r1", "joints": "r1"}
    assert _listed(server) == seen


def _lines_without_files(server) -> None:
    """The index lines as they were stored before they said what was measured."""
    for path in (server.store_root / SCOPE / "_clash").glob("*/index.json"):
        raw = path.read_bytes()
        doc = json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)
        path.write_text(
            json.dumps({**doc, "runs": [{k: v for k, v in r.items() if k != "files"} for r in doc["runs"]]})
        )


@pytest.mark.parametrize("left", [None, b"{"])
def test_a_line_that_lacks_what_was_measured_is_left_out_when_its_document_is_gone_or_damaged(server, left):
    _turn_on(server)
    _store_group_run(server, "r1", "models/a.ifc", 1)
    path = server.store_root / SCOPE / _store_group_run(server, "r2", "models/a.ifc", 2)
    path.unlink() if left is None else path.write_bytes(left)
    _lines_without_files(server)
    seen = {"recent": ["r1"], "runs": ["r1"], "latest": "r1", "latest of the group": "r1", "joints": "r1"}
    assert _listed(server) == seen


FILE = {"kind": "file", "source_key": "models/a.ifc"}
NODE = {"kind": "node", "collection": "plant", "subject": "zone"}


def _store_run(server, run_id: str, target: dict, glb: str, minute: int) -> str:
    """Stores a run on ``target`` that measured ``glb``; its key."""
    doc = {**_contacts(target), "run_id": run_id, "created_at": f"2026-01-01T00:{minute:02d}:00Z"}
    doc["geometry"]["key"] = glb
    r = server.post(f"{API}/clash-contacts/runs", json={"run": doc, "annotate": False})
    assert r.status_code == 200, r.text
    return r.json()["run_key"]


@pytest.mark.parametrize("stored", ["with files", "without files"])
@pytest.mark.parametrize("target", [FILE, NODE])
def test_a_run_that_measured_a_runs_glb_is_asked_about_by_it(server, target, stored):
    _turn_on(server)
    hidden = _store_run(server, "r2", target, f"_derived/{server.run_key}.glb", 2)
    _store_run(server, "r1", target, "_derived/models/a.ifc.glb", 1)
    source = {"kind": "run", "run_key": hidden, "target": target, "label": "x"}
    if stored == "with files":
        source["files"] = [f"_derived/{server.run_key}.glb"]
    else:
        _lines_without_files(server)
    detail_id = _store_detail(server, source)
    of_target = {"target": json.dumps(target)}

    def listed() -> list:
        get = lambda path, **params: server.get(f"{API}/clash-contacts/{path}", params=params).json()  # noqa: E731
        lists = [get("recent")["runs"], get("runs", **of_target)["runs"]]
        latest = [get("latest")["run"], get("latest", **of_target)["run"]]
        models = server.get(f"{API}/clash-detail/models").json()["models"]
        return [[r["run_id"] for r in runs] for runs in (*lists, latest)] + [[m["detail_id"] for m in models]]

    assert listed() == [["r2", "r1"], ["r2", "r1"], ["r2", "r2"], [detail_id]]
    server.switches.rows.clear()
    assert _refused(server.get(f"{API}/clash-contacts/run", params={"key": hidden}))
    assert listed() == [["r1"], ["r1"], ["r1", "r1"], []]
    url = f"{API}/clash-detail/models/{detail_id}"
    assert _refused(server.get(url)) and _refused(server.delete(url))


def test_a_runs_document_is_read_once_and_only_for_a_line_that_lacks_what_was_measured(server, monkeypatch):
    _turn_on(server)
    runs = [_store_run(server, "r0", FILE, "_derived/models/a.ifc.glb", 0)]
    runs.append(_store_run(server, "r1", NODE, "_derived/plant/zone.glb", 1))
    runs.append(_store_group_run(server, "r2", "models/a.ifc", 2))
    reads = _reads(server, monkeypatch)

    def documents(path, **params) -> list[str]:
        reads.clear()
        assert server.get(f"{API}/clash-contacts/{path}", params=params).status_code == 200
        return sorted(k for k in reads if k.startswith("_clash/") and not k.endswith("/index.json"))

    assert documents("recent") == documents("latest") == documents("runs", **GROUP) == []
    _lines_without_files(server)
    assert documents("latest") == runs[2:]
    assert documents("recent") == sorted(runs[:2])
    assert documents("recent") == documents("runs", target=json.dumps(FILE)) == []
    server.app.state.clash_runs_measured.clear()
    server.app.state.db_pool = None
    assert documents("recent") == []


# --- detail models made from a group -------------------------------------------------------------


def _store_detail(server, source: dict, status: str = "done") -> str:
    paths = clash_details.DetailPaths(clash_details.new_detail_id())
    record = clash_details.make_record(
        paths, spec="s", capability=None, source=source, joint_ids=[], options={}, job_id=None
    )
    path = server.store_root / SCOPE / paths.record
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({**record, "status": status}))
    return paths.detail_id


def _detail_of_group_run(server, file: str) -> tuple[str, str]:
    key = _store_group_run(server, clash_details.new_detail_id()[-8:], file, 1)
    source = {"kind": "run", "run_key": key, "target": {"kind": "group", "group_id": "g1"}, "label": "Group"}
    return _store_detail(server, source), key


def _detail_of_group_result(server, file: str) -> str:
    key = f"_derived/clash/group/{clash_details.new_detail_id()[-8:]}/result.json"
    path = server.store_root / SCOPE / key
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(ClashResult("group:g1", {}, (), (), provenance={"group": _group(file)}).to_dict()))
    source = {"kind": "result", "result_key": key, "source_key": "group:g1", "target": {"kind": "group"}, "label": "x"}
    return _store_detail(server, source)


@pytest.mark.parametrize("made_of", ["run", "result"])
def test_a_detail_model_of_a_group_asks_with_what_the_group_held(server, made_of):
    _turn_on(server)
    make = _detail_of_group_result if made_of == "result" else lambda s, f: _detail_of_group_run(s, f)[0]
    hidden, seen = make(server, server.run_key), make(server, "models/a.ifc")
    url = f"{API}/clash-detail/models"
    server.switches.rows.clear()
    before = _files(server)
    assert [m["detail_id"] for m in server.get(url).json()["models"]] == [seen]
    assert _refused(server.get(f"{url}/{hidden}")) and _refused(server.delete(f"{url}/{hidden}"))
    assert _files(server) == before
    assert server.get(f"{url}/{seen}").status_code == 200
    _turn_on(server)
    assert len(server.get(url).json()["models"]) == 2
    assert server.get(f"{url}/{hidden}").status_code == 200
    assert server.delete(f"{url}/{hidden}").status_code == 200


def test_a_detail_model_of_a_group_run_that_is_gone_is_an_administrators(server, member):
    detail_id, key = _detail_of_group_run(server, "models/a.ifc")
    (server.store_root / SCOPE / key).unlink()
    url = f"{API}/clash-detail/models"
    assert server.get(f"{url}/{detail_id}").json()["run_found"] is False
    member()
    assert server.get(url).json()["models"] == []
    assert server.get(f"{url}/{detail_id}").status_code == server.delete(f"{url}/{detail_id}").status_code == 403


def test_the_newest_detail_models_seen_are_listed_and_no_other_is_read_or_written(server, monkeypatch):
    _turn_on(server)
    record = lambda detail_id: clash_details.DetailPaths(detail_id).record  # noqa: E731
    ids = []
    for name in ("models/a.ifc", "models/b.ifc", server.run_key):
        target = {"kind": "file", "source_key": name}
        ids.append(_store_detail(server, {"kind": "result", "target": target, "label": "x"}, status="queued"))
        time.sleep(0.002)  # an id says when, to the millisecond
    server.switches.rows.clear()
    hidden = server.store_root / SCOPE / record(ids[2])
    before = hidden.read_bytes()
    reads = _reads(server, monkeypatch)
    url = f"{API}/clash-detail/models"
    models = server.get(url, params={"limit": 1}).json()["models"]
    assert [m["detail_id"] for m in models] == [ids[1]]
    assert record(ids[0]) not in reads
    assert _refused(server.get(f"{url}/{ids[2]}"))
    # How it ended is not stored for a caller who may not see it, and is for one who may.
    assert hidden.read_bytes() == before
    _turn_on(server)
    assert server.get(f"{url}/{ids[2]}").status_code == 200
    assert hidden.read_bytes() != before


# --- the links of elements -----------------------------------------------------------------------

CK, PLAIN_CK = "0" * 16, "1" * 16


@pytest.fixture
def linked(server, monkeypatch):
    """``server`` with two saved groups, and the links of two connections and two contacts between
    elements: ``CK`` and the first contact are with an element of the run's file."""
    group, plain = _group(server.run_key), _group("models/a.ifc")
    groups = server.store_root / SCOPE / element_links.GROUPS_BLOB_KEY
    groups.parent.mkdir(parents=True)
    doc = {"schema": "ada.viewer/groups@2", "groups": [group, {**plain, "id": "g2", "name": "Plain"}]}
    groups.write_text(json.dumps(doc))
    of_run, a, b = (file_key(key, path=["b1"]) for key in (server.run_key, "models/a.ifc", "models/b.ifc"))
    rows = []
    for ck, one in ((CK, of_run), (PLAIN_CK, a)):
        for key, other in ((one, b), (b, one)):
            data = {"status": "built", "detail_id": clash_details.new_detail_id(), "spec": "s"}
            rows.append(LinkRow("connection", key, f"d{ck}", anc=tuple(key_ancestors(key)), ck=ck, data=data))
            rows.append(
                LinkRow("contact", key, f"c{ck}", anc=tuple(key_ancestors(key)), group=ck, data={"other_key": other})
            )
    server.b = b

    # This server's database answers the switches alone: the links are those of the files.
    store = lambda storage, scope, pool=None: link_store(storage, scope)  # noqa: E731
    monkeypatch.setattr(element_links, "link_store", store)
    monkeypatch.setattr(element_links, "ensure_indexed", AsyncMock(return_value=False))
    links = link_store(server.app.state.rest.storage, Scope.user("local-dev"))
    for doc_key in sorted({r.doc_key for r in rows}):
        asyncio.run(links.put_sheet(doc_key, ["connection", "contact"], [r for r in rows if r.doc_key == doc_key]))
    return server


def _asks(server, what: dict) -> dict:
    """The answers of every route that takes ``what`` (a saved group, or connections)."""
    sims = {**what, "provider": "plain-sim", "parameters": {"steps": 1}}
    return {
        "query": server.post(f"{API}/elements/links/query", json=what),
        "subjects": server.post(f"{API}/elements/subjects", json={**what, "dry_run": True}),
        "make subjects": server.post(f"{API}/elements/subjects", json=what),
        "simulations": server.post(f"{API}/simulations/batch", json={**sims, "dry_run": True}),
        "start simulations": server.post(f"{API}/simulations/batch", json=sims),
    }


@pytest.mark.parametrize(
    "hidden, seen", [({"group_id": "g1"}, {"group_id": "g2"}), ({"cks": [CK]}, {"cks": [PLAIN_CK]})]
)
def test_a_group_and_a_connection_ask_with_the_elements_they_hold(linked, hidden, seen):
    jobs, before = set(local_jobs.registry._jobs), _files(linked)
    answers = _asks(linked, hidden)
    assert {k: r.status_code for k, r in answers.items() if not _refused(r)} == {}
    assert set(local_jobs.registry._jobs) == jobs and _files(linked) == before
    assert {k: r.status_code for k, r in _asks(linked, seen).items()} == dict.fromkeys(answers, 200)
    _turn_on(linked)
    assert {k: r.status_code for k, r in _asks(linked, hidden).items()} == dict.fromkeys(answers, 200)


def test_a_connections_page_asks_with_its_members(linked):
    assert _refused(linked.get(f"{API}/connections/{CK}"))
    assert len(linked.get(f"{API}/connections/{PLAIN_CK}").json()["contacts"]) == 2
    _turn_on(linked)
    assert len(linked.get(f"{API}/connections/{CK}").json()["contacts"]) == 2


def test_an_elements_contacts_with_a_runs_file_are_left_out(linked):
    def others() -> set:
        r = linked.post(f"{API}/elements/links/query", json={"keys": [linked.b], "kinds": ["contact"]})
        assert r.status_code == 200, r.text
        return {d["data"]["other_key"] for g in r.json()["groups"] for d in g["rows"]}

    assert others() == {file_key("models/a.ifc", path=["b1"])}
    _turn_on(linked)
    assert len(others()) == 2


def test_the_saved_groups_listed_are_those_whose_files_are_seen(linked):
    names = lambda: [g["name"] for g in linked.get(f"{API}/saved-groups").json()["groups"]]  # noqa: E731
    assert names() == ["Plain"]
    _turn_on(linked)
    assert names() == ["Group", "Plain"]


def test_a_subject_is_made_where_the_source_of_its_model_is_seen(linked):
    _turn_on(linked)
    detail_id, _ = _detail_of_group_run(linked, linked.run_key)
    row = LinkRow("connection", linked.b, "d3", ck="2" * 16, data={"status": "built", "detail_id": detail_id})
    links = link_store(linked.app.state.rest.storage, Scope.user("local-dev"))
    asyncio.run(links.put_sheet("d3", ["connection"], [row]))
    linked.switches.rows.clear()
    assert _refused(linked.post(f"{API}/elements/subjects", json={"cks": ["2" * 16]}))


SIM_CK = "3" * 16


def _sim_row(key: str, run_id: str, ck: str, status: str) -> LinkRow:
    doc = f"_simulations/{run_id}/run.json"
    data = {"run_id": run_id, "status": status, "provider": "p", "subject_key": "_clash/subjects/a.json"}
    return LinkRow("sim_run", key, doc, anc=tuple(key_ancestors(key)), ck=ck, data=data)


@pytest.fixture
def simulated(linked):
    """``linked`` with two connections between elements of ``models/b.ifc``: the run of ``server`` is on
    both, and is all there is on the second. A subject of the first is a file of the run."""
    links = link_store(linked.app.state.rest.storage, Scope.user("local-dev"))
    other = "f" * 32
    c = linked.b
    data = {"status": "built", "detail_id": clash_details.new_detail_id(), "spec": "s"}
    rows = [
        LinkRow("connection", c, "d5", ck=SIM_CK, data=data),
        LinkRow("subject", c, "d6", ck=SIM_CK, data={"subject_key": linked.run_key}),
    ]
    for doc, kind, some in (
        ("d5", "connection", rows[:1]),
        ("d6", "subject", rows[1:]),
        ("s1", "sim_run", [_sim_row(c, linked.run_id, ck, "running") for ck in (SIM_CK, "4" * 16)]),
        ("s2", "sim_run", [_sim_row(c, other, SIM_CK, "done")]),
    ):
        asyncio.run(links.put_sheet(doc, [kind], some))
    return linked


def _pages(server, **what) -> list[dict]:
    """Every page of a links query, one group a page."""
    pages, cursor = [], None
    while True:
        r = server.post(f"{API}/elements/links/query", json={**what, "limit": 1, "cursor": cursor})
        assert r.status_code == 200, r.text
        pages.append(r.json())
        cursor = pages[-1]["next"]
        if cursor is None:
            return pages


@pytest.mark.parametrize("most", [200, 1])
def test_a_link_that_names_a_run_is_answered_and_counted_where_the_run_is_seen(simulated, monkeypatch, most):
    monkeypatch.setattr(element_links, "MOST_RUNS", most, raising=False)
    what = {"keys": [simulated.b]}
    pages = _pages(simulated, **what)
    assert simulated.run_id not in json.dumps(pages)
    kinds = [sorted(d["kind"] for d in g["rows"]) for p in pages for g in p["groups"]]
    # Of CK, whose contact is with the run's file; of PLAIN_CK; of SIM_CK.
    assert kinds == [["connection"], ["connection", "contact"], ["connection", "sim_run"]]
    assert not any(p["active"] for p in pages)
    if most == 200:
        assert all(p["summary"]["rows"] == 5 and p["summary"]["sim_runs"] == {"done": 1} for p in pages)
        assert all(p["summary"]["groups"] == 3 and "partial" not in p["summary"] for p in pages)
    else:
        # More runs than are asked about for all pages: each page counts its own rows, and says so.
        assert all(p["summary"]["partial"] for p in pages)
        assert [p["summary"]["rows"] for p in pages] == [sum(len(g["rows"]) for g in p["groups"]) for p in pages]
        assert sum(p["summary"]["sim_runs"].get("done", 0) for p in pages) == 1
        assert not any(p["summary"]["sim_runs"].get("running") for p in pages)
    _turn_on(simulated)
    pages = _pages(simulated, **what)
    assert any(p["active"] for p in pages) and simulated.run_id in json.dumps(pages)
    if most == 200:
        assert pages[0]["summary"]["sim_runs"] == {"done": 1, "running": 2}


def test_a_connections_page_leaves_out_what_names_a_run_the_caller_may_not_see(simulated):
    def page(ck: str):
        return simulated.get(f"{API}/connections/{ck}")

    seen = page(SIM_CK).json()
    assert simulated.run_id not in json.dumps(seen)
    assert len(seen["connections"]) == len(seen["sim_runs"]) == 1 and seen["subjects"] == []
    assert page("4" * 16).status_code == 404
    _turn_on(simulated)
    assert len(page(SIM_CK).json()["sim_runs"]) == 2 and len(page(SIM_CK).json()["subjects"]) == 1
    assert page("4" * 16).status_code == 200


def test_a_batch_names_no_subject_of_a_run_the_caller_may_not_see(simulated):
    body = {"cks": [SIM_CK], "provider": "plain-sim", "parameters": {"steps": 1}, "dry_run": True}
    answer = simulated.post(f"{API}/simulations/batch", json=body)
    assert answer.status_code == 200 and simulated.run_key not in answer.text
    assert simulated.post(f"{API}/elements/subjects", json=body).json()["missing"] == [SIM_CK]
    _turn_on(simulated)
    assert simulated.run_key in simulated.post(f"{API}/simulations/batch", json=body).text


def test_a_links_query_reads_the_record_of_an_ended_run_once(simulated, monkeypatch):
    simulation_runs.SETTLED.clear()
    counts = _counted(simulated, monkeypatch)
    what = {"keys": [simulated.b]}
    for _ in range(2):
        assert simulated.post(f"{API}/elements/links/query", json=what).status_code == 200
    # The other run has no record, which is not remembered.
    assert counts == {"switches": 2, "records": 3}
    counts.update(switches=0, records=0)
    plain = {"cks": [PLAIN_CK]}
    assert simulated.post(f"{API}/elements/links/query", json=plain).status_code == 200
    assert counts == {"switches": 0, "records": 0}


# --- analysis objects ----------------------------------------------------------------------------


def test_a_result_is_added_to_an_analysis_object_whose_mesh_is_seen(server):
    mesh = f"_simulations/{server.run_id}/mesh.med"
    (server.store_root / SCOPE / mesh).write_bytes(b"mesh")
    _turn_on(server)
    saved = server.post(f"{API}/fea/objects", json={"key": "fea/one.adafea", "mesh_key": mesh, "setup": {}})
    assert saved.status_code == 200, saved.text
    added = {"key": "fea/one.adafea", "append_run": {"id": "1", "solver": "calculix"}}
    server.switches.rows.clear()
    before = _files(server)
    assert _refused(server.post(f"{API}/fea/objects", json=added))
    assert _files(server) == before
    _turn_on(server)
    assert server.post(f"{API}/fea/objects", json=added).status_code == 200


@pytest.fixture
def objects(server):
    """``server`` with a mesh of its own, a mesh of the run, and a function that saves an object."""
    for key in ("models/plain.med", f"_simulations/{server.run_id}/mesh.med"):
        path = server.store_root / SCOPE / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"mesh")
    server.of_run = f"_simulations/{server.run_id}/mesh.med"
    server.save = lambda **body: server.post(f"{API}/fea/objects", json={"key": "fea/one.adafea", **body})
    return server


PLAIN = {"mesh_key": "models/plain.med", "setup": {}}


@pytest.mark.parametrize(
    "made_of",
    [
        lambda key: {"mesh_key": key},
        lambda key: {"mesh_glb_key": key},
        lambda key: {"mesh_npz_key": key},
        lambda key: {"source_cad": {"kind": "file", "key": "models/a.step", "adjusted_step_key": key}},
        lambda key: {"partition": {"journal_key": key}},
    ],
)
def test_an_analysis_object_is_seen_where_all_it_is_made_of_is(objects, made_of):
    url = f"{API}/fea/objects"
    _turn_on(objects)
    assert objects.save(**{**PLAIN, **made_of(objects.of_run)}).status_code == 200
    assert objects.save(key="fea/two.adafea", **PLAIN).status_code == 200
    asked = {
        "read": lambda: objects.get(f"{url}/fea/one.adafea"),
        "download": lambda: objects.get(f"{url}/download/fea/one.adafea", params={"include_mesh": False}),
        "export": lambda: objects.post(f"{url}/export", json={"key": "fea/one.adafea", "format": "calculix"}),
        "save": lambda: objects.save(name="other"),
        "save with another mesh": lambda: objects.save(**PLAIN, source_cad=None, partition=None),
        "add a run": lambda: objects.save(append_run={"id": "1", "solver": "s"}),
    }
    assert len(objects.get(url).json()["objects"]) == 2
    objects.switches.rows.clear()
    jobs, before = set(local_jobs.registry._jobs), _files(objects)
    assert {what: r.status_code for what, ask in asked.items() if not _refused(r := ask())} == {}
    assert [o["key"] for o in objects.get(url).json()["objects"]] == ["fea/two.adafea"]
    assert _files(objects) == before and set(local_jobs.registry._jobs) == jobs
    _turn_on(objects)
    assert {what: r.status_code for what, ask in asked.items() if _refused(r := ask())} == {}


def test_a_solver_run_the_caller_may_not_see_is_left_out_and_kept(objects):
    url = f"{API}/fea/objects"
    _turn_on(objects)
    hidden = {"id": "h", "solver": "hidden-solver", "result_key": objects.of_run}
    assert objects.save(**PLAIN, append_run={"id": "1", "solver": "s"}).status_code == 200
    assert objects.save(append_run=hidden).status_code == 200
    objects.switches.rows.clear()

    def stored() -> list[str]:
        return [r["id"] for r in json.loads(_files(objects)[f"{SCOPE}/fea/one.adafea"]).get("runs", [])]

    (line,) = objects.get(url).json()["objects"]
    assert (line["run_count"], line["solvers"], list(line["latest_runs"])) == (1, ["s"], ["s"])
    assert [r["id"] for r in objects.get(f"{url}/fea/one.adafea").json()["object"]["runs"]] == ["1"]
    bundle = objects.get(f"{url}/download/fea/one.adafea")
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as z:
        assert not any(objects.run_id.encode() in z.read(name) for name in z.namelist())
    # Anybody who sees the object adds a run or changes the object, and the hidden run stays in it.
    for body in ({"append_run": {"id": "2", "solver": "s"}}, {"name": "other"}, {"name": "third", "runs": None}):
        saved = objects.save(**body)
        assert saved.status_code == 200, saved.text
        assert [r["id"] for r in saved.json()["object"]["runs"]] == ["1", "2"]
        assert sorted(stored()) == ["1", "2", "h"]
    before = _files(objects)
    for body in ({"runs": []}, {"runs": [{"id": "1", "solver": "s"}]}, {"append_run": {"id": "h", "solver": "s"}}):
        assert _refused(objects.save(**body)), body
    assert _files(objects) == before
    _turn_on(objects)
    assert len(objects.get(f"{url}/fea/one.adafea").json()["object"]["runs"]) == 3
    assert objects.save(runs=[]).status_code == 200 and stored() == []


def test_an_analysis_object_of_a_deleted_run_is_read_and_given_another_mesh(objects):
    _turn_on(objects)
    assert objects.save(**{**PLAIN, "mesh_key": objects.of_run}).status_code == 200
    assert objects.delete(f"{API}/simulations/{objects.run_id}").status_code == 200
    _forget()
    assert objects.get(f"{API}/fea/objects/fea/one.adafea").status_code == 200
    assert len(objects.get(f"{API}/fea/objects").json()["objects"]) == 1
    assert objects.save(**PLAIN).status_code == 200


def test_the_objects_list_asks_once_and_only_about_runs(objects, monkeypatch):
    _turn_on(objects)
    for n in range(3):
        assert objects.save(key=f"fea/{n}.adafea", **PLAIN).status_code == 200
    counts = _counted(objects, monkeypatch)
    assert len(objects.get(f"{API}/fea/objects").json()["objects"]) == 3
    assert counts == {"switches": 0, "records": 0}
    for n in range(3):
        assert objects.save(key=f"fea/{n}.adafea", **{**PLAIN, "mesh_key": objects.of_run}).status_code == 200
    _forget()
    counts.update(switches=0, records=0)
    assert len(objects.get(f"{API}/fea/objects").json()["objects"]) == 3
    assert counts == {"switches": 1, "records": 1}
