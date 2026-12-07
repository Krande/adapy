"""``locate()`` vectorised (``TopoLocator``) against the per-entity loop it replaces
(``_locate_reference``): the same status, id and candidates, in the same order, for every kind.

Synthetic topologies only, built without a CAD kernel: a grid of boxes sharing their internal faces
(an internal face is listed under both cells with one id), with edges and vertices on the grid, a
degenerate triangle, a one-point edge and a face without triangles thrown in.
"""

import itertools

import numpy as np
import pytest

from ada.cadit.topo_glb import TopoLocator, _locate_reference, apply_partition, locate


def _quad(a, b, c, d):
    return [*a, *b, *c, *a, *c, *d]


def grid_topo(nx=3, ny=2, nz=2, size=(1.0, 0.7, 0.4)):
    """``nx * ny * nz`` boxes; faces keyed by their plane so a shared face has one id."""
    sx, sy, sz = size
    cells, faces, face_id = [], [], {}
    edges, edge_id, vertices, vertex_id = [], {}, [], {}

    def vid(p):
        key = tuple(round(v, 9) for v in p)
        if key not in vertex_id:
            vertex_id[key] = len(vertices)
            vertices.append({"id": vertex_id[key], "p": list(p)})
        return vertex_id[key]

    def eid(a, b):
        key = tuple(sorted((vid(a), vid(b))))
        if key not in edge_id:
            edge_id[key] = len(edges)
            # A polyline of three points (two segments), as tessellated edges are.
            mid = [(x + y) / 2 for x, y in zip(a, b)]
            edges.append({"id": edge_id[key], "polyline": [*a, *mid, *b]})
        return edge_id[key]

    for i, j, k in itertools.product(range(nx), range(ny), range(nz)):
        x0, y0, z0 = i * sx, j * sy, k * sz
        x1, y1, z1 = x0 + sx, y0 + sy, z0 + sz
        corner = lambda a, b, c: (x1 if a else x0, y1 if b else y0, z1 if c else z0)  # noqa: E731
        sides = {
            ("x", round(x0, 9), j, k): (
                [corner(0, 0, 0), corner(0, 0, 1), corner(0, 1, 1), corner(0, 1, 0)],
                [-1, 0, 0],
            ),
            ("x", round(x1, 9), j, k): (
                [corner(1, 0, 0), corner(1, 1, 0), corner(1, 1, 1), corner(1, 0, 1)],
                [1, 0, 0],
            ),
            ("y", round(y0, 9), i, k): (
                [corner(0, 0, 0), corner(1, 0, 0), corner(1, 0, 1), corner(0, 0, 1)],
                [0, -1, 0],
            ),
            ("y", round(y1, 9), i, k): (
                [corner(0, 1, 0), corner(0, 1, 1), corner(1, 1, 1), corner(1, 1, 0)],
                [0, 1, 0],
            ),
            ("z", round(z0, 9), i, j): (
                [corner(0, 0, 0), corner(0, 1, 0), corner(1, 1, 0), corner(1, 0, 0)],
                [0, 0, -1],
            ),
            ("z", round(z1, 9), i, j): (
                [corner(0, 0, 1), corner(1, 0, 1), corner(1, 1, 1), corner(0, 1, 1)],
                [0, 0, 1],
            ),
        }
        cell_faces = []
        for key, (quad, normal) in sides.items():
            if key not in face_id:
                face_id[key] = len(faces)
                faces.append({"id": face_id[key], "normal": normal})
            cell_faces.append((face_id[key], _quad(*quad)))
            for a, b in zip(quad, quad[1:] + quad[:1]):
                eid(a, b)
        cells.append({"faces": cell_faces, "centroid": [(x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2]})

    # Odd entities the arrays must skip exactly as the loop does.
    cells[0]["faces"].append((len(faces), [0, 0, 0, 1, 0, 0, 2, 0, 0]))  # a degenerate triangle
    faces.append({"id": len(faces), "normal": None})
    faces.append({"id": len(faces), "normal": [0, 0, 1]})  # a face no cell has triangles for
    edges.append({"id": len(edges), "polyline": [0.5, 0.5, 0.5]})  # one point: no segment
    return {"cells": cells, "faces": faces, "edges": edges, "vertices": vertices}


def _queries(topo, rng, n=120):
    """Random points in and around the grid, and points on its faces, edges and vertices (where
    the answers are ambiguous or tolerance-bound)."""
    pts = [list(p) for p in rng.uniform(-0.3, 3.3, size=(n, 3)) * [1, 0.5, 0.3]]
    pts += [v["p"] for v in topo["vertices"]]
    for e in topo["edges"]:
        poly = np.asarray(e["polyline"]).reshape(-1, 3)
        pts.append(list(poly[len(poly) // 2]))
        if len(poly) > 1:
            pts.append(list(poly[0] + (poly[1] - poly[0]) * 0.37 + rng.normal(0, 2e-5, 3)))
    for c in topo["cells"][:4]:
        for _, s in c["faces"][:6]:
            t = np.asarray(s).reshape(-1, 3, 3)[0]
            pts.append(list(t.mean(axis=0) + rng.normal(0, 3e-5, 3)))
    return pts


@pytest.mark.parametrize("dims", [(1, 1, 1), (3, 2, 2), (4, 1, 3)])
def test_vectorised_locate_matches_the_reference_loop(dims):
    topo = grid_topo(*dims)
    index = TopoLocator(topo)
    rng = np.random.default_rng(7)
    tol = 1e-4
    checked = 0
    for p in _queries(topo, rng):
        for kind in ("cell", "face", "edge", "vertex"):
            normals = [None, [0, 0, 1], [1, 0, 0]] if kind == "face" else [None]
            for nrm in normals:
                for t in (tol, 0.05):
                    want = _locate_reference(topo, kind, p, t, nrm)
                    got = index.locate(kind, p, t, nrm)
                    assert got == want, (kind, p, t, nrm)
                    checked += 1
    assert checked > 1000


def test_statuses_and_entry_points():
    topo = grid_topo(2, 1, 1)
    tol = 1e-4
    assert locate(topo, "cell", [0.5, 0.35, 0.2], tol) == {"status": "ok", "id": 0, "candidates": [0]}
    assert locate(topo, "cell", [9, 9, 9], tol)["status"] == "none"
    # The internal face between the two boxes: one id, though both cells list it.
    shared = locate(topo, "face", [1.0, 0.35, 0.2], tol)
    assert shared["status"] == "ok"
    # A grid vertex sits on several edges: ambiguous, with every one listed.
    amb = locate(topo, "edge", [1.0, 0.0, 0.0], tol)
    assert amb["status"] == "ambiguous" and len(amb["candidates"]) >= 3
    assert locate(topo, "vertex", None, tol)["status"] == "none"
    with pytest.raises(ValueError):
        TopoLocator(topo).locate("solid", [0, 0, 0], tol)
    # Passing the index changes nothing but the cost.
    index = TopoLocator(topo)
    assert locate(topo, "edge", [0.5, 0, 0], tol, index=index) == locate(topo, "edge", [0.5, 0, 0], tol)


def test_apply_partition_resolves_through_one_index():
    topo = grid_topo(2, 1, 1)
    # The table fields apply_partition reads (build_topo_table needs a kernel's full output).
    table = {
        "cells": [{"id": i, "centroid": c["centroid"]} for i, c in enumerate(topo["cells"])],
        "faces": [],
        "edges": [{"id": e["id"]} for e in topo["edges"]],
        "vertices": topo["vertices"],
    }
    partition = {
        "cells": [{"id": 7, "point": [1.5, 0.35, 0.2], "technique": "sweep"}],
        "seeds": [{"point": [0.5, 0.0, 0.0], "n": 4}, {"point": [1.0, 0.0, 0.0], "n": 2}],
    }
    built = []
    real = TopoLocator.__init__

    def counting(self, t):
        built.append(1)
        real(self, t)

    TopoLocator.__init__ = counting
    try:
        apply_partition(table, topo, partition)
    finally:
        TopoLocator.__init__ = real
    assert built == [1], "one index for the whole document"
    assert table["edges"][locate(topo, "edge", [0.5, 0.0, 0.0], 1e-4)["id"]]["seed"]["n"] == 4
    assert table["cells"][1]["partition_id"] == 7
    assert [u["kind"] for u in table.get("unresolved", [])] == ["seed"]  # the vertex point is ambiguous
