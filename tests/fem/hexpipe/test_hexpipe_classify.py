"""hexpipe.classify: the golden classify_cell cases, the one sweep engine and the kernel facade.

All geometry is synthetic (boxes, an L block, a cylinder).
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import numpy as np
import pytest

from ada.fem.hexpipe.classify.cell_classify import classify_cell, sweep_check
from ada.fem.hexpipe.classify.prism import analyse, best_prism, shear_map
from ada.fem.hexpipe.classify.topo_sweep import (
    MESHER,
    SPEC_V3,
    classify_rounds,
    local_check,
)
from ada.fem.hexpipe.classify.topology import CellTopology

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = ROOT / "src" / "frontend" / "src" / "__tests__" / "topo" / "fixtures" / "cell_classify_cases.json"
PKG = ROOT / "src" / "ada" / "fem" / "hexpipe"


def _golden():
    if not GOLDEN.exists():
        pytest.skip("frontend fixtures not in this checkout")
    doc = json.loads(GOLDEN.read_text())
    assert doc["schema"] in ("ada.hexpipe/cell-classify-cases@2", "ada.hexpipe/cell-classify-cases@3")
    return doc["cases"]


@pytest.mark.parametrize("i", range(14))
def test_golden_cases(i):
    cases = _golden()
    if i >= len(cases):
        pytest.skip("fewer cases")
    c = cases[i]
    got = classify_cell(c["cell"])
    assert got["technique"] == c["expected"]["technique"], c["name"]
    assert got["permitted"] == c["expected"]["permitted"], c["name"]
    assert sorted(got["reasons"]) == sorted(c["expected"]["reasons"]), c["name"]


# ---- synthetic topology (no kernel): a prism from a polygon, extruded along z
def _prism_topo(poly, h, cell_id=1, vertex_ids=0, edge_ids=0, face_ids=0):
    """A CellTopology of the straight prism over ``poly`` (counter-clockwise, z=0) of height h."""
    n = len(poly)
    P = [(*p, 0.0) for p in poly] + [(*p, h) for p in poly]
    V = [{"id": vertex_ids + i, "p": list(map(float, p))} for i, p in enumerate(P)]
    E, F = [], []

    def edge(a, b):
        pa, pb = np.asarray(P[a]), np.asarray(P[b])
        E.append(
            {
                "id": edge_ids + len(E),
                "verts": [vertex_ids + a, vertex_ids + b],
                "mid": ((pa + pb) / 2).tolist(),
                "start": pa.tolist(),
                "end": pb.tolist(),
                "kind": "line",
                "length": float(np.linalg.norm(pb - pa)),
            }
        )
        return E[-1]["id"]

    bot = [edge(i, (i + 1) % n) for i in range(n)]
    top = [edge(n + i, n + (i + 1) % n) for i in range(n)]
    rail = [edge(i, n + i) for i in range(n)]
    pts = np.asarray(P)

    def face(eids, normal, vids, area=1.0):
        c = pts[vids].mean(0)
        F.append(
            {
                "id": face_ids + len(F),
                "edges": eids,
                "surface": "plane",
                "normal": list(map(float, normal)),
                "normals": [list(map(float, normal))] * 4,
                "centroid": c.tolist(),
                "point": c.tolist(),
                "area": area,
                "vverts": [vertex_ids + v for v in vids],
            }
        )
        return F[-1]["id"]

    fb = face(bot, (0, 0, -1), list(range(n)), 10.0)
    ft = face(top, (0, 0, 1), list(range(n, 2 * n)), 10.0)
    sides = []
    for i in range(n):
        j = (i + 1) % n
        t = pts[j] - pts[i]
        sides.append(
            face([bot[i], rail[j], top[i], rail[i]], (t[1], -t[0], 0) / np.linalg.norm(t[:2]), [i, j, n + j, n + i])
        )
    probes = {str(f): [False, True] for f in [fb, ft] + sides}  # every normal given points out
    cell = {
        "id": cell_id,
        "faces": [fb, ft] + sides,
        "centroid": pts.mean(0).tolist(),
        "bbox": pts.min(0).tolist() + pts.max(0).tolist(),
        "volume": 1.0,
        "probes": probes,
    }
    return {"vertices": V, "edges": E, "faces": F, "cells": [cell]}


L_SHAPE = [(0, 0), (2, 0), (2, 1), (1, 1), (1, 2), (0, 2)]


def test_topology_round_trip():
    doc = _prism_topo(L_SHAPE, 0.1)
    topo = CellTopology.from_dict(doc)
    again = CellTopology.from_dict(json.loads(json.dumps(topo.to_dict())))
    assert again.to_dict() == topo.to_dict()
    assert sorted(topo.faces_of(1)) == sorted(f["id"] for f in doc["faces"])


def test_prism_exact_and_shear():
    topo = CellTopology.from_dict(_prism_topo(L_SHAPE, 0.1))
    pr = analyse(topo, 1, (0, 0, 1))
    assert pr.ok and pr.caps_match and not pr.topo and not pr.sheared
    assert pr.extent == pytest.approx(0.1)
    assert len(pr.sides) == 6 and pr.bottom == [0] and pr.top == [1]
    bad = analyse(topo, 1, (1, 0, 0), topo_fallback=False)
    assert bad.ok and not bad.caps_match and bad.reason == "end faces differ top to bottom"  # an L along x
    assert best_prism(topo, 1, given=[(1, 0, 0)]).caps_match  # the given direction fails, a face normal works
    m = shear_map((0, 0, 1), (0, 0, -1), 0.0, (0.2, 0, 1) / np.linalg.norm((0.2, 0, 1)), 0.1)
    assert np.linalg.det(m[:3, :3]) == pytest.approx(1.0)


def test_one_engine_two_readings():
    topo = CellTopology.from_dict(_prism_topo(L_SHAPE, 0.1))
    for rule in (MESHER, SPEC_V3):
        vt, tps, why, forced, info = classify_rounds(
            topo, {1: ((0, 0, 1), 1, None)}, None, 1e-3, 0.05, 0.05, 2, rule=rule
        )
        assert set(tps) == {1}, (rule.name, why)
        tp = tps[1]
        assert tp.source_top is None and len(tp.sides) == 6 and len(tp.rails) == 6
    tp = local_check(topo, 1, (1, 0, 0))
    assert not tp.ok and tp.reason


def test_short_cap_edge_is_collapsed():
    """A 2 mm notch edge on a 1 m plate cell: virtual at the mesh size, recorded once."""
    poly = [(0, 0), (1, 0), (1, 0.5), (1.002, 0.5), (1.002, 1), (0, 1)]
    topo = CellTopology.from_dict(_prism_topo(poly, 0.1))
    vt, tps, why, forced, info = classify_rounds(topo, {1: ((0, 0, 1), 7, None)}, None, 1e-3, 0.05, 0.05, 2)
    assert 1 in tps
    applied = [r for r in info if r["status"].startswith("applied")]
    assert {r["kind"] for r in applied} == {"short_edge_collapse"} and all(r["cell"] == 7 for r in applied)
    assert len(applied) == 2 and len(forced) == 2  # the notch's top and bottom edge


def test_spec_reasons_on_a_kinked_cell():
    """A cell dict (classify_cell input) whose side leans 45 degrees: not a sweep along z."""
    V = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (2, 0, 1), (2, 1, 1), (0, 1, 1)]
    ed = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)]
    edges = [{"id": i, "verts": list(e), "mid": ((np.add(V[e[0]], V[e[1]])) / 2).tolist()} for i, e in enumerate(ed)]
    fdef = [
        ([0, 1, 2, 3], (0, 0, -1)),
        ([4, 5, 6, 7], (0, 0, 1)),
        ([0, 9, 4, 8], (0, -1, 0)),
        ([2, 10, 6, 11], (0, 1, 0)),
        ([3, 8, 7, 11], (-1, 0, 0)),
        ([1, 10, 5, 9], np.array((1, 0, -1)) / np.sqrt(2)),
    ]
    faces = []
    for i, (es, n) in enumerate(fdef):
        vs = sorted({v for e in es for v in ed[e]})
        faces.append(
            {"id": i, "edges": es, "normal": list(map(float, n)), "point": np.mean([V[v] for v in vs], 0).tolist()}
        )
    cell = {"vertices": [list(map(float, v)) for v in V], "edges": edges, "faces": faces, "sweep_dir": [0, 0, 1]}
    ok, reasons, _ = sweep_check(cell, (0, 0, 1))
    assert not ok and reasons == ["kink"]
    got = classify_cell(cell)
    assert got["technique"] == "structured" and "sweep" in got["permitted"]  # along y it is a sweep


def test_import_rules():
    """classify imports no kernel and nothing above it; geom imports ada.cad only."""
    bad = []
    for sub, allowed in (("classify", ("ada.fem.hexpipe.models", "ada.fem.hexpipe.geom")), ("geom", ("ada.cad",))):
        for py in (PKG / sub).glob("*.py"):
            for node in ast.walk(ast.parse(py.read_text())):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [("." * node.level) + (node.module or "")]
                for nm in names:
                    if nm.split(".")[0] in ("gmsh", "OCC", "adacpp"):
                        bad.append(f"{py.name}: {nm}")
                    elif nm.startswith("ada.") and not nm.startswith(allowed):
                        bad.append(f"{py.name}: {nm}")
                    elif nm.startswith("..") and sub == "geom":
                        bad.append(f"{py.name}: {nm}")
                    elif nm.startswith("..") and not nm.startswith(("..models", "..geom")):
                        bad.append(f"{py.name}: {nm}")
    assert not bad


# ---- the kernel facade (any available backend)
def _backends():
    from ada.cad import available_backends

    return [b.value for b in available_backends() if b.value != "solidcore"]


@pytest.fixture(params=_backends() or [pytest.param(None, marks=pytest.mark.skip("no CAD backend"))])
def kernel(request):
    from ada.fem.hexpipe.geom.facade import Kernel

    return Kernel(request.param)


def _box(bk, dx, dy, dz, at=(0.0, 0.0, 0.0)):
    m = np.eye(4)
    m[:3, 3] = [at[0] + dx / 2, at[1] + dy / 2, at[2] + dz / 2]
    return bk.transform(bk.make_box(dx, dy, dz), m)


def _topology(kernel, cells):
    try:
        return kernel.cell_topology(cells)
    except NotImplementedError as exc:  # (an older ada-cpp build without the edge analysis)
        pytest.skip(str(exc))


def test_facade_two_touching_boxes(kernel):
    bk = kernel.backend
    try:
        frag = bk.fragment([_box(bk, 1, 1, 0.1), _box(bk, 1, 1, 0.1, at=(1, 0, 0))])
    except NotImplementedError as exc:
        pytest.skip(str(exc))
    cells = frag.pieces
    mp = kernel.mass_props(cells)
    assert np.allclose(sorted(mp.volumes), [0.1, 0.1])
    topo = CellTopology.from_dict(_topology(kernel, cells))
    assert len(topo.cells) == 2 and len(topo.faces) == 11  # one shared face
    vt, tps, why, forced, info = classify_rounds(
        topo, {c: ((0, 0, 1), c, None) for c in topo.cells}, None, 1e-3, 0.05, 0.05, 2
    )
    assert set(tps) == set(topo.cells), why
    pr = analyse(topo, 0, (0, 0, 1))
    assert pr.caps_match and pr.extent == pytest.approx(0.1)
    pts = kernel.cell_samples(cells)
    assert all(kernel.inside(c, p[None])[0] for c, p in zip(cells, pts))
    again = kernel.from_brep(kernel.to_brep(cells))
    assert np.allclose(sorted(kernel.mass_props(again).volumes), [0.1, 0.1])


def test_facade_cylinder(kernel):
    bk = kernel.backend
    topo = CellTopology.from_dict(_topology(kernel, [bk.make_cylinder(0.5, 0.2)]))
    kinds = sorted(e.kind for e in topo.edges.values())
    assert kinds == ["circle", "circle", "line"]
    curved = [f for f in topo.faces.values() if not f.planar]
    assert len(curved) == 1 and len(curved[0].samples()) > 0
    pr = analyse(topo, 0, (0, 0, 1))
    assert pr.ok and pr.caps_match and len(pr.sides) == 1
    assert not analyse(topo, 0, (1, 0, 0), topo_fallback=False).ok
