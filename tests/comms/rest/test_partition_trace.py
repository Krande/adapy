"""Each change record of a partition run stamped with its algorithm and origin
(:mod:`ada.comms.rest.partition_trace`), and the feed serving ``report.json`` so. Synthetic data."""

from __future__ import annotations

import json

from ada.comms.rest.partition_trace import (
    ALGORITHMS,
    algorithm_of_kind,
    annotate_report,
    is_user_record,
)


def _report() -> dict:
    return {
        "adjustments": [
            {
                "kind": "virtual_vertex_merge",
                "bodies": ["a", "b"],
                "locator": [0, 0, 0],
                "status": "applied (mesh only)",
            },
            {"kind": "gap_closure", "bodies": ["a", "b"], "source": "reconstruction", "max_move": 1e-5},
            {"kind": "make_coplanar", "bodies": ["a", "c"], "source": "reconstruction", "feature": "mc1"},
            {"kind": "edge_snap", "added_by": "user"},
            {"kind": "something_new", "algorithm": "engine_given", "change_id": "x-1"},
        ],
        "vcrevices": {"records": [{"kind": "v_crevice", "bodies": "a c", "locator": "1 2 3", "status": "filled"}]},
        "crevices": [{"bodies": ["a", "b"], "locator": [1, 1, 1], "status": "skipped"}],
        "geom_ops": {"records": [{"op": "make_coplanar", "feature": "mc1"}]},
        "journal_applied": {"entries": [{"feature": "mc1", "op": "make_coplanar"}]},
    }


def test_every_record_gets_an_algorithm_origin_and_change_id():
    r = annotate_report(_report())
    adj = r["adjustments"]
    assert [a["algorithm"] for a in adj] == ["virtual_topology", "gap_overlap", "face_ops", "snapping", "engine_given"]
    assert [a["origin"] for a in adj] == ["algorithm", "algorithm", "user", "user", "algorithm"]
    assert [a["change_id"] for a in adj] == ["adjustments:0", "adjustments:1", "adjustments:2", "adjustments:3", "x-1"]
    vc = r["vcrevices"]["records"][0]
    assert (vc["algorithm"], vc["change_id"]) == ("vcrevice_fill", "vcrevices:0")
    assert r["crevices"][0]["algorithm"] == "crevice_fill"
    assert r["geom_ops"]["records"][0]["origin"] == "user"
    assert r["algorithm_trace"]["groups"] == {
        "virtual_topology": 1,
        "gap_overlap": 1,
        "user": 2,
        "engine_given": 1,
        "vcrevice_fill": 1,
        "crevice_fill": 1,
    }
    assert r["algorithm_trace"]["labels"]["user"] == "User edits"
    assert r["algorithm_trace"]["labels"]["gap_overlap"] == ALGORITHMS["gap_overlap"][0]


def test_kinds_and_origins():
    assert algorithm_of_kind("short_edge_collapse") == "virtual_topology"
    assert algorithm_of_kind("brand_new") == "brand_new"
    assert algorithm_of_kind("") == "unknown"
    assert is_user_record({"origin": "user"}) and not is_user_record({"origin": "algorithm", "added_by": "user"})
    assert is_user_record({"journal_applied": True})
    assert not is_user_record({"feature": "f1"}) and is_user_record({"feature": "f1"}, {"f1"})
    assert annotate_report([1, 2]) == [1, 2]


def test_the_table_matches_the_viewer_mirror():
    """``algorithmTrace.ts`` carries the same ids and kinds (it labels reports read without the feed)."""
    import pathlib
    import re

    ts = (pathlib.Path(__file__).parents[3] / "src/frontend/src/utils/partition/algorithmTrace.ts").read_text(
        encoding="utf-8"
    )
    rows = re.findall(r'\{ id: "([a-z_]+)", label: "[^"]+", kinds: \[([^\]]*)\] \}', ts)
    assert {i: tuple(re.findall(r'"([a-z_.]+)"', k)) for i, k in rows} == {i: k for i, (_, k) in ALGORITHMS.items()}


def test_partition_ids_are_grouped_by_rule_family():
    """Every hexpipe partition and conformity id falls in a group of the table, and a report's cut
    records are stamped with it (the exact id kept as ``algorithm_id``)."""
    from ada.comms.rest.partition_trace import algorithm_group
    from ada.fem.hexpipe.conform import ALGORITHMS as CONFORM
    from ada.fem.hexpipe.partition.split import ALGORITHMS as PARTITION

    for a in [*PARTITION.values(), *CONFORM.values(), "partition.refine.mesh_quality"]:
        assert algorithm_group(a) in ALGORITHMS, a
    assert algorithm_group("partition.refine.mesh_side_face") == "partition_refine"
    from ada.fem.hexpipe.adjust.coplanar import ALGORITHMS as COPLANAR
    from ada.fem.hexpipe.adjust.coplanar import REFUSALS

    assert algorithm_group(COPLANAR["applied"]) == "adjust_coplanar_snap"
    assert algorithm_group(COPLANAR["flagged"]) == "adjust_coplanar_refused"
    for why in REFUSALS:
        assert algorithm_group(f"{COPLANAR['refused']}.{why}") == "adjust_coplanar_refused", why
    r = annotate_report(
        {"cuts": [{"kind": "plane3", "algorithm": "partition.mirror"}], "conform": [{"kind": "imprint"}]}
    )
    assert r["cuts"][0]["algorithm"] == "partition_mirror" and r["cuts"][0]["algorithm_id"] == "partition.mirror"
    assert r["conform"][0]["algorithm"] == "conform_imprint"
    assert r["algorithm_trace"]["groups"] == {"partition_mirror": 1, "conform_imprint": 1}


def test_the_feed_serves_report_json_annotated(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from ada.comms.rest.routes import partition_feed as route

    run = tmp_path / "runs" / "r1"
    run.mkdir(parents=True)
    (run / "report.json").write_text(json.dumps(_report()))
    (run / "DONE").write_text("")
    monkeypatch.setattr(route, "feed_root", lambda: tmp_path)
    app = FastAPI()
    app.include_router(route.router)
    got = TestClient(app).get("/dev/partition-feed/runs/r1/report.json")
    assert got.status_code == 200
    body = got.json()
    assert body["adjustments"][1]["algorithm"] == "gap_overlap"
    assert body["algorithm_trace"]["groups"]["user"] == 2
