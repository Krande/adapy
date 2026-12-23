"""A feed run's input as one named STEP / IFC file: the partition input by default, every body with
``ignored=include`` (only from the run's ``input_all.step``: never faked from triangles), names from
the JSON beside the STEP. Synthetic runs only."""

import json
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import ada
from ada.comms.rest.partition_export import (
    export_check,
    export_input,
    export_name,
    solid_products,
)
from ada.comms.rest.partition_feed import FEED_ENV, FeedError, list_runs
from ada.comms.rest.routes.partition_feed import router


def _step(path, n):
    boxes = [ada.PrimBox(f"s{i}", (2 * i, 0, 0), (2 * i + 1, 1, 1)) for i in range(n)]
    (ada.Assembly("a") / (ada.Part("p") / boxes)).to_stp(path)
    return path


@pytest.fixture(scope="module")
def feed(tmp_path_factory):
    root = tmp_path_factory.mktemp("feed")
    full = root / "runs" / "full"
    full.mkdir(parents=True)
    # The partition input: 2 bodies, one split in two by the regularisation (two solids, one name).
    _step(full / "input_regularised.step", 3)
    names = ["PL_A", "PL_B", "PL_B"]
    (full / "input_regularised.json").write_text(
        json.dumps({"bodies": [{"index": i, "name": n} for i, n in enumerate(names)]})
    )
    (full / "input.step").write_bytes((full / "input_regularised.step").read_bytes())
    # Every body, the ignored one too.
    _step(full / "input_all.step", 3)
    (full / "input_all.json").write_text(
        json.dumps({"bodies": [{"index": i, "name": n} for i, n in enumerate(["PL_A", "PL_B", "IGN_1"])]})
    )
    (full / "report.json").write_text(
        json.dumps(
            {
                "bodies": [
                    {"name": "PL_A", "status": "ok"},
                    {"name": "PL_B", "status": "ok"},
                    {"name": "IGN_1", "status": "excluded"},
                ]
            }
        )
    )
    (full / "DONE").write_text("")
    # An older run: only input.step (no names), no input_all.step.
    old = root / "runs" / "old"
    old.mkdir(parents=True)
    _step(old / "input.step", 2)
    (old / "DONE").write_text("")
    return root


def _products(data: bytes) -> list[str]:
    text = data.decode()
    return [re.match(r"#\d+\s*=\s*PRODUCT\s*\(\s*'([^']*)'", text[a:b]).group(1) for a, b in solid_products(text)]


def test_step_without_and_with_the_ignored_bodies(feed):
    data, name, media = export_input(feed, "full", "step", "exclude")
    assert name == "full_input_adjusted.step" and media == "model/step"
    assert _products(data) == ["PL_A", "PL_B", "PL_B_2"]
    # The ignored bodies are never adjusted: they come as given, after the adjusted ones.
    data, name, _ = export_input(feed, "full", "step", "include")
    assert name == "full_input_adjusted_with_ignored.step"
    assert _products(data) == ["PL_A", "PL_B", "PL_B_2", "IGN_1"]


def test_raw_and_adjusted_geometry(feed):
    """Raw: input_all.step's bodies as given, without (or with) the ignored ones; the mode, run
    and unit in the header and the file name; a check per mode."""
    data, name, _ = export_input(feed, "full", "step", "exclude", "raw")
    assert name == "full_input_raw.step" and _products(data) == ["PL_A", "PL_B"]
    text = data.decode()
    assert "FILE_NAME('full_input_raw.step'" in text
    assert re.search(r"FILE_DESCRIPTION\(\('partition run full input, raw, as given; unit: metre'\)", text)
    data, name, _ = export_input(feed, "full", "step", "include", "raw")
    assert name == "full_input_raw_with_ignored.step" and _products(data) == ["PL_A", "PL_B", "IGN_1"]
    assert "ignored bodies included" in data.decode()
    adjusted = export_input(feed, "full", "step", "exclude", "adjusted")[0].decode()
    assert "with the algorithmic adjustments" in adjusted and "FILE_NAME('full_input_adjusted.step'" in adjusted
    raw, adj = export_check(feed, "full", "exclude", "raw"), export_check(feed, "full", "exclude", "adjusted")
    assert (raw["geometry"], raw["bodies"], adj["geometry"], adj["bodies"]) == ("raw", 2, "adjusted", 3)
    assert "adjustments" not in raw
    assert export_check(feed, "full", "include", "raw")["bodies"] == 3
    ifc, name, _ = export_input(feed, "full", "ifc", "exclude", "raw")
    assert name == "full_input_raw.ifc" and "FILE_NAME('full_input_raw.ifc'" in ifc.decode()
    with pytest.raises(FeedError) as e:
        export_input(feed, "full", "step", "exclude", "smoothed")
    assert e.value.status == 400


def test_the_step_says_what_each_member_is(tmp_path):
    """The member data beside the bodies of a run's STEP survives the rewrite of the export."""
    from ada.fem.hexpipe.geom.facade import Kernel
    from ada.fem.hexpipe.input.step_model import read_model, write_model
    from ada.fem.hexpipe.models import PlateSpec

    kernel = Kernel()
    if kernel.name != "adacpp":
        pytest.skip("the descriptions are read with adacpp")
    corners = ((0.0, 0.0), (1.0, 0.0), (1.0, 0.5), (0.0, 0.5))
    plates = [
        PlateSpec(
            n,
            (0.0, 0.0, z),
            (1.0, 0.0, 0.0),
            (0.0, 0.0, 1.0),
            0.02,
            corners=corners,
            metadata={"type": "Plate", "guid": f"id-{n}"},
        )
        for n, z in (("PL_A", 0.0), ("PL_B", 1.0))
    ]
    run = tmp_path / "runs" / "said"
    run.mkdir(parents=True)
    write_model(kernel, plates, [], run / "input.step")
    write_model(kernel, plates, [], run / "input_all.step")
    names = {"bodies": [{"index": i, "name": p.name} for i, p in enumerate(plates)]}
    (run / "input_all.json").write_text(json.dumps(names))
    (run / "DONE").write_text("")
    data, _, _ = export_input(tmp_path, "said", "step", "exclude", "raw")
    back = read_model(kernel, data)
    assert [r["how"] for r in back.rows] == ["member data in the file"] * 2
    assert back.plates == plates


def test_the_adjustments_and_a_reconstructed_run_without_raw_geometry(tmp_path):
    """The adjusted check counts the geometric adjustments (not mesh-only, skipped or failed) and
    their largest move; a reconstructed run without input_all.step has no raw geometry."""
    pytest.importorskip("adacpp")
    run = tmp_path / "runs" / "rc"
    run.mkdir(parents=True)
    _step(run / "input.step", 2)
    adjustments = [
        {"kind": "edge_snap", "max_move": 0.0257, "status": "applied"},
        {"kind": "sketch_fill", "max_move": 0.002},
        {"kind": "journal_applied", "added_by": "user", "max_move": 0.004, "status": "applied"},
        {"kind": "virtual_vertex_merge", "max_move": 0.0, "status": "applied (mesh only; geometry unchanged)"},
        {"kind": "gap_closure", "max_move": 0.5, "status": "skipped"},
    ]
    (run / "report.json").write_text(json.dumps({"input": "reconstructed", "adjustments": adjustments}))
    (run / "DONE").write_text("")
    check = export_check(tmp_path, "rc", "exclude")
    assert check["adjustments"] == {
        "count": 3,
        "algorithmic": 2,
        "by_algorithm": {"snapping": 1, "sketch_fill": 1},
        "user": 1,
        "largest_move_m": pytest.approx(0.0257),
    }
    with pytest.raises(FeedError) as e:
        export_check(tmp_path, "rc", "exclude", "raw")
    assert e.value.status == 409 and "raw" in str(e.value)


def test_ifc_keeps_the_body_names_and_the_exact_breps(feed):
    for ignored, want in (("exclude", ["PL_A", "PL_B", "PL_B_2"]), ("include", ["PL_A", "PL_B", "PL_B_2", "IGN_1"])):
        data, name, _ = export_input(feed, "full", "ifc", ignored)
        assert name == export_name("full", "ifc", ignored)
        text = data.decode()
        assert sorted(re.findall(r"IFCBUILDINGELEMENTPROXY\('[^']*',#\d+,'([^']*)'", text, re.I)) == sorted(want)
        assert len(re.findall(r"IFCADVANCEDBREP\(", text, re.I)) == len(want)


def test_a_run_without_input_all_cannot_include_the_ignored_bodies(feed):
    data, _, _ = export_input(feed, "old", "step", "exclude")
    assert len(_products(data)) == 2  # input.step as it is: no names to give
    with pytest.raises(FeedError) as e:
        export_input(feed, "old", "step", "include")
    assert e.value.status == 409 and "input_all.step" in str(e.value)
    for fmt, ignored in (("glb", "exclude"), ("step", "all")):
        with pytest.raises(FeedError) as e:
            export_input(feed, "full", fmt, ignored)
        assert e.value.status == 400
    assert "input_all.step" in next(r for r in list_runs(feed) if r["run_id"] == "full")["files"]


def test_the_export_endpoint_streams_a_named_file(feed, monkeypatch):
    monkeypatch.setenv(FEED_ENV, str(feed))
    app = FastAPI()
    app.include_router(router, prefix="/api")
    client = TestClient(app)
    for fmt in ("step", "ifc"):
        for ignored in ("exclude", "include"):
            for geometry in ("adjusted", "raw"):
                url = f"/api/dev/partition-feed/runs/full/export?format={fmt}&ignored={ignored}&geometry={geometry}"
                r = client.get(url)
                assert r.status_code == 200, r.text
                want = export_name("full", fmt, ignored, geometry)
                assert r.headers["content-disposition"] == f'attachment; filename="{want}"'
                assert r.content.startswith(b"ISO-10303-21")
    assert client.get("/api/dev/partition-feed/runs/old/export?format=ifc&ignored=include").status_code == 409
    assert client.get("/api/dev/partition-feed/runs/nope/export").status_code == 404
    r = client.get("/api/dev/partition-feed/runs/full/export/check?ignored=include&geometry=raw")
    assert r.status_code == 200, r.text
    assert r.json()["bodies"] == 3 and r.json()["faceted"] == [] and r.json()["invalid"] == []


def _bodies(data: bytes) -> dict[str, float]:
    from adacpp import cad

    return {d.name: cad.volume(d.shape) for d in cad.read_step_shapes(data, "M") if cad.faces(d.shape)}


def test_the_step_is_rewritten_clean_keeping_bodies_names_and_volumes(feed):
    """A declared schema, metres, one named product per body; count, names and volumes kept."""
    pytest.importorskip("adacpp")
    data, _, _ = export_input(feed, "full", "step", "exclude")
    text = data.decode()
    assert re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'AUTOMOTIVE_DESIGN", text)
    assert "SI_UNIT($,.METRE.)" in text and ".MILLI." not in text
    assert len(re.findall("NEXT_ASSEMBLY_USAGE_OCCURRENCE", text)) == 3
    vols = _bodies(data)
    assert sorted(vols) == ["PL_A", "PL_B", "PL_B_2"]
    assert all(v == pytest.approx(1.0, rel=1e-6) for v in vols.values())
    # Cached: the same bytes again, from <feed>/cache/export/<run>/.
    assert export_input(feed, "full", "step", "exclude")[0] == data
    assert list((feed / "cache" / "export" / "full").glob("adjusted.exclude.*.step"))


def test_metre_numbers_labelled_millimetres_stay_metres(tmp_path):
    """The publisher's files label their metre coordinates mm: the numbers are kept, labelled m."""
    pytest.importorskip("adacpp")
    run = tmp_path / "runs" / "mm"
    run.mkdir(parents=True)
    src = _step(tmp_path / "src.step", 2).read_text()
    assert "SI_UNIT($,.METRE.)" in src
    (run / "input.step").write_text(src.replace("SI_UNIT($,.METRE.)", "SI_UNIT(.MILLI.,.METRE.)"))
    (run / "DONE").write_text("")
    vols = _bodies(export_input(tmp_path, "mm", "step", "exclude")[0])
    assert len(vols) == 2 and all(v == pytest.approx(1.0, rel=1e-6) for v in vols.values())
    assert export_check(tmp_path, "mm", "exclude")["extent_m"] == pytest.approx(3.0)
    # The IFC has the same metres.
    ifc = export_input(tmp_path, "mm", "ifc", "exclude")[0].decode()
    assert "IFCSIUNIT(*,.LENGTHUNIT.,$,.METRE.)" in ifc
    pts = re.findall(r"IfcCartesianPoint\(\(([^)]*)\)\)", ifc, re.I)
    assert max(abs(float(x)) for p in pts for x in p.split(",")) == pytest.approx(3.0)


def test_true_millimetres_and_the_healed_copy_and_the_reports_validity(tmp_path):
    """A file in true mm is read in mm; the publisher's ``<file>.healed.step`` is served when the run
    has it; ``report.json`` ``input_validity`` supplies the check's issue lists."""
    cad = pytest.importorskip("adacpp.cad")
    run = tmp_path / "runs" / "h"
    run.mkdir(parents=True)
    boxes = [
        cad.transform(cad.make_box(1000, 1000, 1000), [1, 0, 0, 2000 * i, 0, 1, 0, 0, 0, 0, 1, 0]) for i in range(2)
    ]
    cad.write_step(boxes, ["x", "y"], [[0.7] * 3] * 2, str(run / "input_regularised.healed.step"), unit="mm")
    _step(run / "input_regularised.step", 2)  # never read while the healed copy is there
    (run / "input_regularised.json").write_text(
        json.dumps({"bodies": [{"index": 0, "name": "PL_A"}, {"index": 1, "name": "PL_B"}]})
    )
    validity = {
        "schema": "input_validity@1",
        "files": {
            "input_regularised.step": {
                "unit_mismatch": True,
                "invalid": ["PL_B"],
                "faceted": [],
                "not_solid": [],
                "short_edges": ["PL_A"],
                "edge_gaps": ["PL_A", "PL_B"],
                "faces_used_twice": [],
            }
        },
    }
    (run / "report.json").write_text(json.dumps({"input_validity": validity}))
    (run / "DONE").write_text("")
    data = export_input(tmp_path, "h", "step", "exclude")[0]
    vols = _bodies(data)
    assert sorted(vols) == ["PL_A", "PL_B"] and all(v == pytest.approx(1.0, rel=1e-6) for v in vols.values())
    check = export_check(tmp_path, "h", "exclude")
    assert check["source"] == "report" and check["source_files"] == ["input_regularised.healed.step"]
    assert check["invalid"] == ["PL_B"] and check["short_edges"] == ["PL_A"] and check["edge_gaps"] == ["PL_A", "PL_B"]
    assert check["bodies"] == 2 and check["extent_m"] == pytest.approx(3.0)


def _faceted_sphere(cad, n: int = 8):
    """A closed triangulated sphere (2 * n * (n - 1) triangles) as a B-rep solid."""
    import math

    verts = [[0.0, 0.0, 1.0]]
    for i in range(1, n):
        th = math.pi * i / n
        verts += [
            [math.sin(th) * math.cos(2 * math.pi * j / n), math.sin(th) * math.sin(2 * math.pi * j / n), math.cos(th)]
            for j in range(n)
        ]
    verts.append([0.0, 0.0, -1.0])
    ring = lambda i, j: 1 + (i - 1) * n + j % n  # noqa: E731
    faces = [[0, ring(1, j), ring(1, j + 1)] for j in range(n)]
    for i in range(1, n - 1):
        for j in range(n):
            faces += [
                [ring(i, j), ring(i + 1, j), ring(i + 1, j + 1)],
                [ring(i, j), ring(i + 1, j + 1), ring(i, j + 1)],
            ]
    faces += [[ring(n - 1, j), len(verts) - 1, ring(n - 1, j + 1)] for j in range(n)]
    return cad.solid_from_mesh(verts, faces)


def test_the_check_flags_a_faceted_body(tmp_path):
    cad = pytest.importorskip("adacpp.cad")
    from ada.comms.rest.partition_export import body_check, export_check

    sphere, box = _faceted_sphere(cad), cad.make_box(1, 1, 1)
    row = body_check(cad, sphere)
    assert row["solid"] and row["valid"] and row["faceted"] and row["planar_triangles"] == 112
    assert not body_check(cad, box)["faceted"]

    run = tmp_path / "runs" / "fac"
    run.mkdir(parents=True)
    cad.write_step([box, sphere], ["BOX_1", "TRI_1"], [[0.7] * 3] * 2, str(run / "input.step"), unit="m")
    (run / "DONE").write_text("")
    check = export_check(tmp_path, "fac", "exclude")
    assert check["bodies"] == 2 and check["faceted"] == ["TRI_1"]
    assert check["invalid"] == [] and check["surfaces"] == [] and check["duplicate_faces"] == []


def test_check_and_export_off_the_main_thread(tmp_path, monkeypatch):
    """FastAPI runs the handlers in worker threads: the check and the export answer from one, both
    formats, through the routes (no gmsh anywhere on the export path)."""
    import inspect
    import threading

    pytest.importorskip("adacpp")
    from ada.comms.rest import partition_export as pe

    assert "gmsh" not in inspect.getsource(pe).replace("no gmsh", "").replace("old gmsh", "")
    run = tmp_path / "runs" / "t"
    run.mkdir(parents=True)
    _step(run / "input.step", 2)
    (run / "DONE").write_text("")
    monkeypatch.setenv(FEED_ENV, str(tmp_path))
    app = FastAPI()
    app.include_router(router, prefix="/api")
    errors, results = [], {}

    def calls():
        try:
            assert threading.current_thread() is not threading.main_thread()
            client = TestClient(app)
            for path in ("export/check", "export?format=step", "export?format=ifc"):
                r = client.get(f"/api/dev/partition-feed/runs/t/{path}")
                assert r.status_code == 200, r.text
                results[path] = r
            results["direct"] = export_check(tmp_path, "t", "exclude")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    t = threading.Thread(target=calls)
    t.start()
    t.join()
    assert not errors, errors
    assert results["export/check"].json()["bodies"] == 2 == results["direct"]["bodies"]
    assert len(_bodies(results["export?format=step"].content)) == 2


def test_header_rewrite_is_linear_on_a_run_of_quotes():
    """The ``FILE_DESCRIPTION`` pattern splits every input one way: a description opened and never
    closed, full of quotes (the shape that backtracked exponentially), returns at once, unchanged."""
    import time

    from ada.comms.rest.partition_export import _header

    hostile = "FILE_DESCRIPTION((" + "''" * 20_000 + "x"
    t0 = time.perf_counter()
    assert _header(hostile, "a.stp", "d") == hostile
    assert time.perf_counter() - t0 < 1.0


def test_header_rewrite_keeps_escaped_quotes_and_parentheses_in_strings():
    from ada.comms.rest.partition_export import _header

    text = "HEADER;\nFILE_DESCRIPTION(('it''s (a) test','x;y'),'2;1');\nFILE_NAME('old''name','2020',(''),(''),'','','');\n"
    out = _header(text, "new.stp", "fresh")
    assert "FILE_DESCRIPTION(('fresh'),'2;1');" in out
    assert "FILE_NAME('new.stp','2020'" in out


def test_partitioned_cellular_acis_sat_export_from_step_and_prepublished_sat(tmp_path, monkeypatch):
    """``geometry=partitioned&format=sat`` builds a cellular ACIS 2000 .sat with shared internal
    faces from ``partition.step`` (or serves ``partition.sat`` directly when published)."""
    pytest.importorskip("adacpp")
    run_step = tmp_path / "runs" / "p_step"
    run_step.mkdir(parents=True)
    # Two adjacent boxes sharing the x=1 face -> 2 cells, 1 shared internal face, 10 boundary faces.
    b1 = ada.PrimBox("c1", (0.0, 0.0, 0.0), (1.0, 1.0, 1.0))
    b2 = ada.PrimBox("c2", (1.0, 0.0, 0.0), (2.0, 1.0, 1.0))
    (ada.Assembly("a") / (ada.Part("p") / [b1, b2])).to_stp(run_step / "partition.step")
    (run_step / "DONE").write_text("")

    chk = export_check(tmp_path, "p_step", "exclude", "partitioned")
    assert chk["geometry"] == "partitioned"
    assert chk["cells"] == 2
    assert chk["shared_internal_faces"] == 1
    assert chk["boundary_faces"] == 10
    assert chk["source_files"] == ["partition.step"]

    data, name, media = export_input(tmp_path, "p_step", "sat", "exclude", "partitioned")
    assert name == "p_step_partitioned_cells.sat" and media == "text/plain"
    sat_text = data.decode("utf-8")
    assert sat_text.splitlines()[0] == "2000 0 1 0"
    assert sat_text.count("cell3d-cell") >= 2
    assert "double in" in sat_text
    assert "End-of-ACIS-data" in sat_text

    # Pre-published partition.sat is served directly and also over the FastAPI route.
    run_sat = tmp_path / "runs" / "p_sat"
    run_sat.mkdir(parents=True)
    (run_sat / "partition.sat").write_bytes(data)
    (run_sat / "DONE").write_text("")
    monkeypatch.setenv(FEED_ENV, str(tmp_path))
    app = FastAPI()
    app.include_router(router, prefix="/api")
    client = TestClient(app)
    r_chk = client.get("/api/dev/partition-feed/runs/p_sat/export/check?ignored=exclude&geometry=partitioned")
    assert r_chk.status_code == 200, r_chk.text
    chk_sat = r_chk.json()
    assert chk_sat["cells"] == 2
    assert chk_sat["shared_internal_faces"] == 1
    assert chk_sat["boundary_faces"] == 10
    assert chk_sat["source_files"] == ["partition.sat"]
    r_dl = client.get("/api/dev/partition-feed/runs/p_sat/export?format=sat&ignored=exclude&geometry=partitioned")
    assert r_dl.status_code == 200 and r_dl.content == data
    assert 'filename="p_sat_partitioned_cells.sat"' in r_dl.headers["content-disposition"]

    # Validation: sat requires partitioned geometry and partitioned requires sat format.
    with pytest.raises(FeedError) as e1:
        export_input(tmp_path, "p_step", "sat", "exclude", "adjusted")
    assert e1.value.status == 400
    with pytest.raises(FeedError) as e2:
        export_input(tmp_path, "p_step", "ifc", "exclude", "partitioned")
    assert e2.value.status == 400
