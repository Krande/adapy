"""A stored document may name a simulation run's file that the request does not: who may see the run is
asked with what the document says (``routes.clash_access``, ``routes.element_links``, ``routes.fea_objects``)."""

# ruff: noqa: F811 -- a test takes an imported fixture by its name

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from ada.assoc.keys import file_key, key_ancestors  # noqa: E402
from ada.assoc.records import LinkRow  # noqa: E402
from ada.clash.result import ClashResult  # noqa: E402
from ada.clash.sidecar import group_geometry_sha256  # noqa: E402
from ada.comms.rest import clash_details, local_jobs  # noqa: E402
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
    _files,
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


@pytest.mark.parametrize("left", [None, b"{"])
def test_a_group_run_whose_document_is_gone_or_damaged_is_left_out(server, left):
    _turn_on(server)
    _store_group_run(server, "r1", "models/a.ifc", 1)
    path = server.store_root / SCOPE / _store_group_run(server, "r2", "models/a.ifc", 2)
    path.unlink() if left is None else path.write_bytes(left)
    seen = {"recent": ["r1"], "runs": ["r1"], "latest": "r1", "latest of the group": "r1", "joints": "r1"}
    assert _listed(server) == seen


def test_only_a_group_run_is_read_to_list_it(server, monkeypatch):
    _turn_on(server)
    file = {"kind": "file", "source_key": "models/a.ifc"}
    node = {"kind": "node", "collection": "plant", "subject": "zone"}
    for target in (file, node):
        r = server.post(f"{API}/clash-contacts/runs", json={"run": _contacts(target), "annotate": False})
        assert r.status_code == 200, r.text
    group = _store_group_run(server, "r2", "models/a.ifc", 2)
    reads = _reads(server, monkeypatch)

    def documents(path, **params) -> list[str]:
        reads.clear()
        assert server.get(f"{API}/clash-contacts/{path}", params=params).status_code == 200
        return [k for k in reads if k.startswith("_clash/") and not k.endswith("/index.json")]

    assert documents("recent") == [group]
    assert documents("latest") == [group]
    for target in (file, node):
        assert documents("runs", target=json.dumps(target)) == []
        assert documents("latest", target=json.dumps(target)) == []
    server.app.state.db_pool = None
    assert documents("recent") == []


# --- detail models made from a group -------------------------------------------------------------


def _store_detail(server, source: dict) -> str:
    paths = clash_details.DetailPaths(clash_details.new_detail_id())
    record = clash_details.make_record(
        paths, spec="s", capability=None, source=source, joint_ids=[], options={}, job_id=None
    )
    path = server.store_root / SCOPE / paths.record
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({**record, "status": "done"}))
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
