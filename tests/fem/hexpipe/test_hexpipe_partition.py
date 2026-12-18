"""hexpipe.partition: features, the checked split and the sweep loop, on synthetic blocks."""

from __future__ import annotations

import numpy as np
import pytest

from ada.cad import available_backends
from ada.fem.hexpipe.geom.facade import Kernel
from ada.fem.hexpipe.partition.plate_job import PlateJob, run_plate_job
from ada.fem.hexpipe.partition.split import ALGORITHM_FIELD, ALGORITHMS


def _backends():
    return [b.value for b in available_backends() if b.value != "solidcore"]


@pytest.fixture(params=_backends() or [pytest.param(None, marks=pytest.mark.skip("no CAD backend"))])
def kernel(request):
    k = Kernel(request.param)
    try:  # (the partition reads edges through edge_infos: an older backend build lacks it)
        k.backend.edge_infos(k.backend.make_box(1, 1, 1))
    except NotImplementedError as exc:
        pytest.skip(f"{request.param}: {str(exc)[:80]}")
    return k


def _box(bk, dx, dy, dz, at=(0.0, 0.0, 0.0)):
    m = np.eye(4)
    m[:3, 3] = [at[0] + dx / 2, at[1] + dy / 2, at[2] + dz / 2]
    return bk.transform(bk.make_box(dx, dy, dz), m)


def _stepped(bk):
    """A plate with a thicker half: not a prism along z; the step's edge gives the cut."""
    from ada.geom.booleans import BoolOpEnum

    s = bk.boolean(BoolOpEnum.UNION, _box(bk, 2, 1, 0.1), _box(bk, 1, 1, 0.2, at=(1, 0, 0)))
    return bk.unify_coplanar_faces(s)


def test_prism_needs_no_cut(kernel):
    bk = kernel.backend
    r = run_plate_job(PlateJob("wall plate", kernel.to_brep([_box(bk, 2, 1, 0.1)]), (0, 0, 1)), kernel)
    assert len(r.cells) == 1 and r.stats["sweep_loop"]["cuts"] == 0
    assert r.volume_out == pytest.approx(0.2, rel=1e-6)


def test_stepped_plate_is_cut_at_the_step(kernel):
    bk = kernel.backend
    r = run_plate_job(PlateJob("wall plate", kernel.to_brep([_stepped(bk)]), (0, 0, 1)), kernel)
    assert r.stats["sweep_loop"]["cuts"] >= 1 and len(r.cells) >= 2
    assert r.volume_out == pytest.approx(r.volume_in, rel=1e-6)
    assert r.stats["sweep_loop"]["leftovers"] == 0
    assert all(c[ALGORITHM_FIELD] in ALGORITHMS.values() for c in r.stats["cuts"])


def _algos(r):
    return [c[ALGORITHM_FIELD] for c in r.stats.get("cuts", [])]


def test_sharp_cap_corner_is_cut_off(kernel):
    """A wedge plate with a 5 deg corner sweeps, but no cap mesh fits the corner: the mesher loop cuts
    the tip off across the corner's bisector."""
    bk = kernel.backend
    tip = (1.0, 1.0 * np.tan(np.radians(5.0)), 0.0)
    wedge = bk.extrude(bk.polygon_face([(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), tip]), (0.0, 0.0, 0.02))
    r = run_plate_job(PlateJob("wedge", kernel.to_brep([wedge]), (0, 0, 1)), kernel)
    assert ALGORITHMS["cap_corner"] in _algos(r) and len(r.cells) >= 2
    assert r.volume_out == pytest.approx(r.volume_in, rel=1e-6)


def test_cap_corner_skips_curved_arc_corners(kernel):
    """corner_candidates only cuts straight line-line wedges, never curved-arc tangent corners."""
    from ada.fem.hexpipe.partition.features import CellGeom
    from ada.fem.hexpipe.partition.rules.mesher_loop import corner_candidates
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    # Quarter-circle fillet grazed tangentially by x = 0 at (0, 0)
    box = _box(bk, 0.4, 0.4, 0.04)
    cyl = bk.transform(
        bk.make_cylinder(0.4, 0.2), np.array([[1, 0, 0, 0.4], [0, 1, 0, 0.0], [0, 0, 1, -0.08], [0, 0, 0, 1]], float)
    )
    cusp = bk.boolean(BoolOpEnum.DIFFERENCE, box, cyl)
    cs = corner_candidates(kernel, CellGeom(kernel, cusp), (0, 0, 1), deg=8.0, width=5e-3)
    assert cs == []


def test_solid_level_cut(kernel):
    """A solid without a sweep direction, a block with a corner pocket (a prism along no axis): one
    level cut at the pocket floor (all axes need one level; the largest faces' axis wins)."""
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    s = bk.unify_coplanar_faces(
        bk.boolean(BoolOpEnum.DIFFERENCE, _box(bk, 2, 2, 1), _box(bk, 1, 1, 0.5, at=(0, 0, 0.5)))
    )
    r = run_plate_job(PlateJob("block", kernel.to_brep([s]), None, solid_levels=True), kernel)
    assert r.stats["solid_levels"]["status"] == "cut" and len(r.cells) == 2
    assert r.stats["solid_levels"]["axis"] == pytest.approx([0, 0, 1])
    assert _algos(r) == [ALGORITHMS["solid_levels"]]


def test_journal_plane_and_extend_cuts(kernel):
    bk = kernel.backend
    cells = kernel.to_brep([_box(bk, 2, 1, 0.1)])
    ops = [
        {
            "feature": "p1",
            "method": "three_points",
            "points": [(1, 0, 0), (1, 1, 0), (1, 0, 1)],
            "cells": [(0.5, 0.5, 0.05)],
        }
    ]
    r = run_plate_job(PlateJob("deck", cells, (0, 0, 1), phase="journal", plane_cuts=ops), kernel)
    assert len(r.cells) == 2 and r.stats["user_plane_cuts"][0]["cuts"] == 1
    planes = [
        {"feature": "e1", "face_normal": (0, 0, 1), "into": [(0.5, 0.5, 0.05)], "edges": [((1.5, 0, 0), (1.5, 1, 0))]}
    ]
    r = run_plate_job(PlateJob("deck", cells, (0, 0, 1), phase="journal", planes=planes), kernel)
    assert len(r.cells) == 2 and _algos(r) == [ALGORITHMS["extend_face"]]
    assert r.stats["extend_face"][0]["pieces"][0]["sweeps_along_plate"] is True


def test_refine_cut(kernel):
    bk = kernel.backend
    prop = {
        "point": (1, 0.5, 0.05),
        "normal": (1, 0, 0),
        "locator": (0.5, 0.5, 0.05),
        "priority": 0,
        "source": "mesh_quality",
    }
    r = run_plate_job(PlateJob("deck", kernel.to_brep([_box(bk, 2, 1, 0.1)]), (0, 0, 1), refine_cuts=[prop]), kernel)
    assert len(r.cells) == 2 and r.stats["refine"]["cuts"] == 1
    assert _algos(r) == [f"{ALGORITHMS['refine']}.mesh_quality"]


def test_mirror_twins_share_cuts(kernel):
    from ada.fem.hexpipe.partition.rules.mirror import find_mirror_pairs, mirror_cut

    bk = kernel.backend
    a, b = _box(bk, 2, 1, 0.1, at=(-2, 0, 0)), _box(bk, 2, 1, 0.1)
    verts = {
        k: np.array([p for e in bk.edge_infos(s) for p in (e.start, e.end)], float) for k, s in (("a", a), ("b", b))
    }
    pairs = find_mirror_pairs(verts, {"a": 0.2, "b": 0.2})
    assert len(pairs) == 1 and pairs[0]["axis"] == 0 and pairs[0]["c"] == pytest.approx(0.0, abs=1e-9)
    rec = {
        "plate": "a",
        "id": 0,
        "plane": {"point": [-0.7, 0.5, 0.05], "normal": [1, 0, 0]},
        "section_points": [[-0.7, 0.5, 0.05]],
        ALGORITHM_FIELD: ALGORITHMS["cap"],
    }
    m = mirror_cut(rec, 0, 0.0, "b")
    assert m["plane"]["point"][0] == pytest.approx(0.7)
    r = run_plate_job(PlateJob("b", kernel.to_brep([b]), (0, 0, 1), mirror_cuts=[m]), kernel)
    assert len(r.cells) == 2 and r.stats["mirror"]["cuts"] == 1 and _algos(r) == [ALGORITHMS["mirror"]]


def test_oblique_hole_ellipse_edges(kernel):
    """A plate with an oblique round hole: the hole's rims on the caps are ellipses. Sampling them
    needs the backend's curve evaluator (adacpp: native ``edge_samples``, ada-cpp >= 0.57)."""
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    a = np.radians(30.0)
    m = np.eye(4)
    m[1:3, 1:3] = [[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]]
    m[:3, 3] = [1.0, 0.5 + 0.5 * np.sin(a), -0.5 * np.cos(a) + 0.05]
    hole = bk.transform(bk.make_cylinder(0.1, 1.0), m)
    s = bk.boolean(BoolOpEnum.DIFFERENCE, _box(bk, 2, 1, 0.1), hole)
    r = run_plate_job(PlateJob("holed plate", kernel.to_brep([s]), (0, 0, 1)), kernel)
    assert r.volume_out == pytest.approx(r.volume_in, rel=1e-6)


def test_import_rules():
    """partition reaches the kernel only through the facade (no gmsh, OCC or adacpp imports)."""
    import ast
    from pathlib import Path

    import ada.fem.hexpipe.partition as part

    bad = []
    for py in Path(part.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(py.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            bad += [f"{py.name}: {n}" for n in names if n.split(".")[0] in ("gmsh", "OCC", "OCP", "adacpp")]
    assert not bad


def test_sweep_loop_cuts_along_the_cap_with_fewer_imprints(kernel):
    """A plate with three long ribs on its top and a short one across them on its bottom: the cuts follow the
    bottom rib's two imprint lines only (three cells, each with a plain bottom that the top sweeps
    onto); without the rule the top's imprints are cut as well."""
    from ada.fem.hexpipe.config import HexPipeConfig
    from ada.fem.hexpipe.conform.imprint import ImprintJob, run_imprint

    bk = kernel.backend
    plate = kernel.cells_to_brep([_box(bk, 0.6, 1.0, 0.02)])
    nbs = [
        (i + 1, f"top{i}", kernel.cells_to_brep([_box(bk, 0.02, 1.0, 0.2, at=(x, 0.0, 0.02))]))
        for i, x in enumerate((0.15, 0.3, 0.45))
    ]
    nbs.append((4, "bottom", kernel.cells_to_brep([_box(bk, 0.6, 0.02, 0.2, at=(0.0, 0.49, -0.2))])))
    imp = run_imprint(ImprintJob("plate", plate, nbs, 0, "imprint", 0.0, 1e-5), kernel)

    def cut(**pc):
        cfg = HexPipeConfig().replace(partition=pc) if pc else HexPipeConfig()
        res = run_plate_job(PlateJob("plate", [imp.cells], (0.0, 0.0, 1.0)), kernel, cfg)
        return res, [np.abs(np.asarray(c["plane"]["normal"], float)).round(6).tolist() for c in res.stats["cuts"]]

    res, normals = cut()
    assert len(res.cells) == 3
    assert normals == [[0.0, 1.0, 0.0]] * 2
    res_old, _ = cut(cap_minority=False)
    assert len(res_old.cells) > 3


def test_cap_plan_boxes_a_short_rib_in(kernel):
    """A plate with three long ribs on its top and one short rib on its bottom that starts at the
    plate's edge and crosses the first of them: the plan cuts the short rib's footprint out along its
    own three edges (two cells: each has one face on the bottom and sweeps onto it). The sweep loop
    cuts whole planes along those edges instead."""
    from ada.fem.hexpipe.config import HexPipeConfig
    from ada.fem.hexpipe.conform.imprint import ImprintJob, run_imprint

    bk = kernel.backend
    plate = kernel.cells_to_brep([_box(bk, 0.6, 1.0, 0.02)])
    nbs = [
        (i + 1, f"top{i}", kernel.cells_to_brep([_box(bk, 0.6, 0.02, 0.2, at=(0.0, y, 0.02))]))
        for i, y in enumerate((0.2, 0.6, 0.8))
    ]
    nbs.append((4, "bottom", kernel.cells_to_brep([_box(bk, 0.02, 0.4, 0.2, at=(0.29, 0.0, -0.2))])))
    imp = run_imprint(ImprintJob("plate", plate, nbs, 0, "imprint", 0.0, 1e-5), kernel)

    def cut(**pc):
        cfg = HexPipeConfig().replace(partition=pc) if pc else HexPipeConfig()
        return run_plate_job(PlateJob("plate", [imp.cells], (0.0, 0.0, 1.0)), kernel, cfg)

    res = cut(cap_plan=True)
    assert len(res.cells) == 2
    assert _algos(res) == [ALGORITHMS["cap_plan"]] * 3
    assert res.stats["cap_plan"]["cuts"] == 1 and res.stats["cap_plan"]["pieces"] == 2
    assert res.stats["sweep_loop"]["leftovers"] == 0
    assert res.volume_out == pytest.approx(res.volume_in, rel=1e-6)
    lengths = sorted(
        round(float(np.linalg.norm(np.subtract(c["rect"][1], c["rect"][0]))), 6) for c in res.stats["cuts"]
    )
    assert lengths == [0.02, 0.4, 0.4]  # (each cut as long as the edge it follows)
    assert len(cut().cells) > 2


def test_side_cut_beside_a_cap_edge(kernel):
    """A plane along d that would run 6 mm beside a parallel cap edge of the cell is found with the
    edge's offset (the mesher loop cuts along the edge instead); 12 mm away with a 10 mm limit is not."""
    from ada.fem.hexpipe.partition.rules.mesher_loop import cap_edge_beside

    bk = kernel.backend
    # (a 20 mm plate, 0.2 x 0.1, with a 5 mm step in its top face at x = 0.106)
    prof = [
        (0.0, 0.0, 0.0),
        (0.2, 0.0, 0.0),
        (0.2, 0.0, 0.02),
        (0.106, 0.0, 0.02),
        (0.106, 0.0, 0.015),
        (0.0, 0.0, 0.015),
    ]
    cell = bk.extrude(bk.polygon_face(prof), (0.0, 0.1, 0.0))
    d, n = (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)
    got = cap_edge_beside(kernel, cell, (0.1, 0.05, 0.0), n, d, 0.015)
    assert got is not None and got[0] == pytest.approx(0.006, abs=1e-9) and got[1][0] == pytest.approx(0.106)
    assert cap_edge_beside(kernel, cell, (0.094, 0.05, 0.0), n, d, 0.010) is None
    assert cap_edge_beside(kernel, cell, (0.106, 0.05, 0.0), n, d, 0.015) is None  # (through the edge itself)
    assert cap_edge_beside(kernel, cell, (0.05, 0.05, 0.0), n, d, 0.015) is None
    # (beside the cell's own end: found from the edges alone, not when only an edge inside the cell counts)
    end = cap_edge_beside(kernel, cell, (0.19, 0.05, 0.0), n, d, 0.015)
    assert end is not None and end[0] == pytest.approx(0.01, abs=1e-9)
    pts = np.asarray(bk.vertex_points(cell), float).reshape(-1, 3)
    assert cap_edge_beside(kernel, cell, (0.19, 0.05, 0.0), n, d, 0.015, pts, 0.005) is None
    assert cap_edge_beside(kernel, cell, (0.1, 0.05, 0.0), n, d, 0.015, pts, 0.005)[0] == pytest.approx(0.006, abs=1e-9)
