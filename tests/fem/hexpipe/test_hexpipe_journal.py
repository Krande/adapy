import copy
import json

import pytest

from ada.comms.rest import partition_feed as pf
from ada.fem.hexpipe.adjust import journal as jr
from ada.fem.hexpipe.models import Veto
from ada.fem.hexpipe.store import DirFeedStore, FeedStore

RUN = "run-a"


def ref(body, loc, **kw):
    return {"run": RUN, "body": body, "locator": loc, **kw}


# A synthetic save of every op kind (one document), in the feed's journal format.
DOC = {
    "schema": jr.FEEDBACK_SCHEMA,
    "run_id": RUN,
    "saved_at": "2000-01-01T00:00:00+00:00",
    "saved_by": "tester",
    "build": "abc",
    "journal": [
        {"id": "ex1", "op": "exclude", "enabled": True, "targets": [{"point": [0.1, 0.2, 0.3]}], "params": {}},
        {
            "id": "wg1",
            "op": "fuse_bodies",
            "enabled": True,
            "targets": [{"point": [0.0, 0.0, 0.1]}, {"point": [0.0, 0.0, 0.2]}],
            "params": {"mode": "weld_grind"},
        },
        {
            "id": "ce1",
            "op": "cut_cell_by_edge_extrusion",
            "targets": [
                {"point": [0.5, 0.5, 0.5]},
                {"point": [0.5, 0.5, 0.6]},
                {"point": [0.5, 0.6, 0.6], "normal": [0, 1, 0]},
            ],
            "params": {},
        },
        {"id": "sc1", "op": "skip_crevice", "enabled": True, "targets": [], "params": {"locator": [1.0, 0.5, 2.0]}},
        {
            "id": "fc1",
            "op": "fill_crevice",
            "enabled": True,
            "targets": [],
            "params": {
                "locator": [1.0, 0.25, 2.0],
                "bodies": ["wall_a", "wall_b"],
                "faces": [
                    ref("wall_a", [1.0, 0.25, 2.01], face="F1", normal=[0.0, 0.0, 1.0]),
                    ref("wall_b", [1.0, 0.25, 1.99], face="F2"),
                ],
            },
            "note": "a V-crevice between the two walls",
        },
        {
            "id": "rf1",
            "op": "remove_partition_face",
            "enabled": True,
            "targets": [],
            "params": {"locator": [0.2, 0.2, 0.2], "normal": [1, 0, 0], "cells": ["C1", "C2"]},
        },
        {
            "id": "mg1",
            "op": "merge_cells",
            "enabled": True,
            "targets": [],
            "params": {
                "cells": [{"cell": "C3"}, {"cell": "C4"}],
                "faces": [{"locator": [0.3, 0.3, 0.3], "normal": [0, 0, 1]}, {"locator": [0.3, 0.4, 0.3]}],
            },
        },
        {
            "id": "pc1",
            "op": "partition_cells_by_plane",
            "enabled": True,
            "targets": [],
            "params": {
                "method": "point_normal",
                "point": [0.0, 0.0, 1.0],
                "normal": [0.0, 0.0, 1.0],
                "cells": [[0.1, 0.1, 1.0], {"locator": [0.2, 0.1, 1.0]}],
            },
        },
        {
            "id": "mc1",
            "op": "make_coplanar",
            "enabled": True,
            "added_by": "tester",
            "targets": [],
            "params": {
                "mode": "fill_and_cut",
                "control": ref("wall_a", [1.0, 0.3, 4.0], face="F10", cell="C10", normal=[0.0, -1.0, 0.0]),
                "targets": [ref("wall_b", [1.1, 0.3, 4.0], face="F11"), ref("bracket", [1.2, 0.3, 4.0])],
            },
            "note": "align the faces with the control plane",
        },
        {
            "id": "ef1",
            "op": "extend_face",
            "enabled": True,
            "targets": [],
            "params": {
                "mode": "fill_and_partition",
                "face": ref("wall_a", [1.6, 0.3, 4.3], face="F12", normal=[-0.6, 0.0, 0.8]),
                "into": [ref("bracket", [1.6, 0.5, 4.4], cell="C20")],
                "mirror": {"plane": "auto", "into": [{"cell": "C21", "locator": [1.7, 0.7, 4.3]}]},
            },
        },
        {
            "id": "tp1",
            "op": "trim_by_plane",
            "enabled": True,
            "targets": [],
            "params": {
                "control": ref("wall_a", [1.67, 0.73, 5.29], normal=[1.0, 0.0, 0.0]),
                "bodies": ["stiffener_a", "stiffener_b"],
                "remove_side": {
                    "cells": [ref("stiffener_a", [1.676, 0.61, 5.29]), ref("stiffener_b", [1.676, 0.39, 5.29])]
                },
            },
        },
        {"id": "ms1", "op": "set_technique", "enabled": True, "targets": [], "params": {"technique": "sweep"}},
        {"id": "off", "op": "skip_crevice", "enabled": False, "targets": [], "params": {"locator": [9.0, 9.0, 9.0]}},
    ],
    "notes": [],
    "reference": "synthetic",
}

# A geometry-op list (bare list, the case's geom_ops.json).
GEOM_OPS = [
    {
        "id": "pe1",
        "op": "project_edge",
        "enabled": True,
        "targets": [],
        "params": {
            "input_refs": {"edge": "wall_c:E1", "onto": "landing:F2", "along": "wall_a:E3"},
            "edge": {"body": "wall_c", "locator": [4.0, 0.5, 3.2], "length": 0.4},
            "onto": {"body": "landing", "normal": [0.0, 0.0, 1.0], "offset": 3.2, "area": 1.5},
            "along": {"body": "wall_a", "locator": [4.0, 0.3, 3.2], "length": 0.05, "direction": [0.86, 0.0, -0.5]},
        },
        "note": "project the end edge onto the landing",
    },
    {
        "id": "af1",
        "op": "extend_and_fuse",
        "enabled": True,
        "targets": [],
        "params": {
            "edge": {"body": "kink_a", "locator": [0.42, 0.5, 5.09], "length": 0.42},
            "partner": {"run": RUN, "edge": "E290", "faces": ["F63", "F146"], "locator": [0.41, 0.5, 5.08]},
        },
    },
    {
        "id": "al1",
        "op": "align_edge",
        "enabled": True,
        "targets": [],
        "params": {
            "edge": {"body": "kink_b", "locator": [0.41, 0.5, 5.08], "length": 0.42},
            "to": [
                {"body": "wall_a", "locator": [0.41, 0.73, 5.08], "length": 0.04},
                {"body": "wall_b", "locator": [0.41, 0.27, 5.08], "length": 0.04},
            ],
        },
    },
]


def test_document_round_trip_is_exact():
    doc = jr.JournalDocument.parse("0001.json", copy.deepcopy(DOC))
    assert doc.to_dict() == DOC
    assert list(doc.to_dict()) == list(DOC)
    assert [list(o) for o in doc.to_dict()["journal"]] == [list(o) for o in DOC["journal"]]
    assert json.loads(json.dumps(doc.to_dict())) == DOC
    lst = jr.JournalDocument.parse("geom_ops.json", copy.deepcopy(GEOM_OPS))
    assert lst.is_list and lst.to_dict() == GEOM_OPS


def test_parse_does_not_alias_the_input():
    src = copy.deepcopy(DOC)
    doc = jr.JournalDocument.parse("0001.json", src)
    src["journal"][3]["params"]["locator"][0] = 99.0
    assert doc.ops[3].locator == (1.0, 0.5, 2.0)
    out = doc.to_dict()
    out["journal"][3]["params"]["locator"][0] = 77.0
    assert doc.ops[3].params["locator"][0] == 1.0


def test_ops_are_typed():
    ops = {o.id: o for o in jr.JournalDocument.parse("d", DOC).ops + jr.JournalDocument.parse("g", GEOM_OPS).ops}
    assert isinstance(ops["ex1"], jr.Exclude) and ops["ex1"].points == ((0.1, 0.2, 0.3),)
    assert isinstance(ops["wg1"], jr.FuseBodies) and ops["wg1"].mode == "weld_grind" and len(ops["wg1"].points) == 2
    ce = ops["ce1"]
    assert (
        isinstance(ce, jr.CutCellByEdgeExtrusion)
        and ce.edge.locator == (0.5, 0.5, 0.6)
        and ce.face.normal == (0.0, 1.0, 0.0)
    )
    assert ops["sc1"].locator == (1.0, 0.5, 2.0)
    fc = ops["fc1"]
    assert fc.bodies == ("wall_a", "wall_b") and fc.faces[0].face == "F1" and fc.faces[0].normal == (0.0, 0.0, 1.0)
    assert ops["rf1"].normal == (1.0, 0.0, 0.0) and ops["rf1"].cells == ("C1", "C2")
    assert [c.cell for c in ops["mg1"].cells] == ["C3", "C4"] and len(ops["mg1"].faces) == 2
    pc = ops["pc1"]
    assert (
        isinstance(pc, jr.PlaneCut)
        and pc.method == "point_normal"
        and [c.locator for c in pc.cells] == [(0.1, 0.1, 1.0), (0.2, 0.1, 1.0)]
    )
    mc = ops["mc1"]
    assert isinstance(mc, jr.MakeCoplanar) and mc.control.body == "wall_a" and mc.control.normal == (0.0, -1.0, 0.0)
    assert [f.body for f in mc.faces] == ["wall_b", "bracket"] and mc.added_by == "tester"
    ef = ops["ef1"]
    assert (
        ef.mode == "fill_and_partition"
        and ef.into[0].cell == "C20"
        and ef.mirror_plane == "auto"
        and ef.mirror_into[0].cell == "C21"
    )
    tp = ops["tp1"]
    assert tp.bodies == ("stiffener_a", "stiffener_b") and [r.body for r in tp.remove_side] == list(tp.bodies)
    assert type(ops["ms1"]) is jr.JournalOp
    pe = ops["pe1"]
    assert (
        isinstance(pe, jr.ProjectEdge)
        and pe.onto.offset == 3.2
        and pe.along.direction == (0.86, 0.0, -0.5)
        and pe.edge.length == 0.4
    )
    assert ops["af1"].partner.edge == "E290" and ops["af1"].partner.locator == (0.41, 0.5, 5.08)
    assert [r.body for r in ops["al1"].to] == ["wall_a", "wall_b"]


def test_apply_sorts_ops_into_the_plan():
    plan = jr.apply_journal([("0001.json", DOC), ("geom_ops.json", GEOM_OPS)])
    assert [o.id for o in plan.geom_ops] == ["mc1", "ef1", "tp1"]
    assert [o.id for o in plan.projections] == ["pe1", "af1", "al1"]
    assert [o.id for o in plan.cell_ops] == ["ex1", "wg1", "ce1"]
    assert [o.id for o in plan.plane_cuts] == ["pc1"]
    assert plan.vetoes == (Veto(locator=(1.0, 0.5, 2.0)),)
    assert plan.fills == ((1.0, 0.25, 2.0),)
    assert [(f.feature, f.group) for f in plan.face_removals] == [("rf1", None), ("mg1", "mg1"), ("mg1", "mg1")]
    assert plan.face_removals[1].cells == ("C3", "C4")
    assert [o.id for o in plan.settings] == ["ms1"]
    rows = {r.feature: r for r in plan.rows}
    assert len(plan.rows) == len(DOC["journal"]) + len(GEOM_OPS)
    assert rows["off"].status == "skipped" and "disabled" in rows["off"].why
    assert rows["ms1"].status == "skipped" and rows["mc1"].stage == "reconstruct"
    assert plan.counts()["rows"] == 16


def test_apply_skips_other_schemas_and_incomplete_ops():
    other = {**DOC, "schema": "something-else@1"}
    bad = [
        {"id": "b1", "op": "skip_crevice", "params": {}},
        {"id": "b2", "op": "partition_cells_by_plane", "params": {"point": [0, 0, 0]}},
    ]
    plan = jr.apply_journal([("x.json", other), ("y.json", bad)])
    assert plan.vetoes == () and plan.plane_cuts == ()
    assert [r.status for r in plan.rows] == ["skipped", "skipped", "skipped"]
    with pytest.raises(ValueError):
        jr.parse_op({"id": "no-op"})


def test_dir_store_and_latest_feedback(tmp_path):
    store = DirFeedStore(tmp_path)
    assert isinstance(store, FeedStore)
    assert jr.latest_feedback(store) == (None, [])
    for rid in ("run-a", "run-b"):
        store.put_run_file(rid, "report.json", b"{}")
        store.finish_run(rid)
    assert {r["run_id"] for r in store.list_runs()} == {"run-a", "run-b"}
    assert store.read_run_file("run-a", "report.json") == b"{}"
    with pytest.raises(pf.FeedError):
        store.put_run_file("run-a", "not-a-contract-file.txt", b"")
    with pytest.raises(pf.FeedError):
        store.put_run_file("../escape", "report.json", b"")

    body = {"build": "abc", "journal": DOC["journal"][:2]}
    assert store.write_journal("run-a", body, user="tester")["seq"] == 1
    assert store.write_journal("run-a", {"journal": DOC["journal"][3:4]})["seq"] == 2
    store.write_journal("run-b", {"journal": DOC["journal"][4:5]})
    assert store.journal_runs() == ["run-a", "run-b"]
    rid, docs = jr.latest_feedback(store)
    assert rid == "run-b" and [n for n, _ in docs] == ["0001.json"]
    rid, docs = jr.latest_feedback(store, before="run-b")
    assert rid == "run-a" and [n for n, _ in docs] == ["0001.json", "0002.json"]
    plan = jr.apply_journal(docs)
    assert [o.id for o in plan.cell_ops] == ["ex1", "wg1"] and len(plan.vetoes) == 1

    assert store.read_geom_ops() == []
    (tmp_path / "geom_ops.json").write_text(json.dumps(GEOM_OPS), encoding="utf-8")
    assert store.read_geom_ops() == GEOM_OPS

    assert store.read_excludes()["entries"] == []
    out = store.update_excludes(
        {"upsert": [{"match": "name", "value": "bracket", "reason": "not meshed"}]}, user="tester"
    )
    assert [e["value"] for e in out["entries"]] == ["bracket"]


def test_plane_cut_of_the_journal_reaches_the_partition():
    from ada.fem.hexpipe.pipeline import _plane_cuts_from_plan

    op = {
        "id": "pc",
        "op": "partition_cells_by_plane",
        "params": {"point": [0.0, 0.0, 1.0], "normal": [0.0, 0.0, 1.0], "cells": [[0.1, 0.1, 1.0]]},
    }
    three = dict(op, id="p3", params=dict(op["params"], points=[[0, 0, 1], [1, 0, 1], [0, 1, 1]]))
    cuts = _plane_cuts_from_plan(jr.apply_journal([("j", [op, three])]))
    assert [c["feature"] for c in cuts] == ["pc", "p3"]
    assert cuts[0]["point"] == [0.0, 0.0, 1.0] and cuts[0]["points"] is None and cuts[0]["cells"] == [[0.1, 0.1, 1.0]]
    assert cuts[1]["points"] == [[0.0, 0.0, 1.0], [1.0, 0.0, 1.0], [0.0, 1.0, 1.0]]
