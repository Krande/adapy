"""Stable input ids (``assign_input_ids``): ``<body>:F<k>`` / ``:E<k>`` / ``:V<k>`` by a rounded
geometric key, the same whatever order the backend lists the entities in."""

import itertools
import random

import numpy as np

from ada.cadit.topo_glb import assign_input_ids, read_topo_table, write_topo_glb


def _box_topology(boxes):
    """A ``cells_topology`` structure of unfused axis-aligned boxes ``[(lo, hi)]``."""
    cells, faces, edges, verts = [], [], [], []
    for ci, (lo, hi) in enumerate(boxes):
        lo, hi = np.asarray(lo, float), np.asarray(hi, float)
        corners = {c: lo + (hi - lo) * np.array(c) for c in itertools.product((0, 1), repeat=3)}
        vid = {}
        for c, p in corners.items():
            vid[c] = len(verts)
            verts.append({"id": len(verts), "p": p.tolist()})
        eid = {}
        for a, b in itertools.combinations(corners, 2):
            if sum(x != y for x, y in zip(a, b)) != 1:
                continue
            pa, pb = corners[a], corners[b]
            eid[frozenset((a, b))] = len(edges)
            edges.append(
                {
                    "id": len(edges),
                    "faces": [],
                    "length": float(np.linalg.norm(pb - pa)),
                    "mid": ((pa + pb) / 2).tolist(),
                    "curve": "line",
                    "verts": sorted((vid[a], vid[b])),
                    "polyline": np.array([pa, pb], dtype="float32"),
                }
            )
        cell_faces = []
        for axis, side in itertools.product(range(3), (0, 1)):
            cs = [c for c in corners if c[axis] == side]
            ring = sorted(cs, key=lambda c: np.arctan2(*(np.array(c, float)[[i for i in range(3) if i != axis]] - 0.5)))
            pts = [corners[c] for c in ring]
            tris = np.array([pts[0], pts[1], pts[2], pts[0], pts[2], pts[3]], dtype="float32").reshape(-1)
            n = [0.0, 0.0, 0.0]
            n[axis] = 1.0 if side else -1.0
            fid = len(faces)
            fe = [eid[frozenset((ring[i], ring[(i + 1) % 4]))] for i in range(4)]
            for e in fe:
                edges[e]["faces"].append(fid)
            centre = np.mean(pts, axis=0).tolist()
            span = [hi[i] - lo[i] for i in range(3) if i != axis]
            faces.append(
                {
                    "id": fid,
                    "cells": [ci],
                    "surface": "plane",
                    "area": span[0] * span[1],
                    "centroid": centre,
                    "point": centre,
                    "normal": n,
                    "edges": sorted(fe),
                }
            )
            cell_faces.append((fid, tris.tolist()))
        centre = ((lo + hi) / 2).tolist()
        cells.append({"point": centre, "centroid": centre, "volume": float(np.prod(hi - lo)), "faces": cell_faces})
    return {"cells": cells, "faces": faces, "edges": edges, "vertices": verts}


def _shuffled(topo, seed):
    """The same topology with every table listed in another order (ids renumbered)."""
    rng = random.Random(seed)
    out = {}
    maps = {}
    for key in ("faces", "edges", "vertices"):
        order = list(range(len(topo[key])))
        rng.shuffle(order)
        maps[key] = {old: new for new, old in enumerate(order)}
        out[key] = [dict(topo[key][old], id=maps[key][old]) for old in order]
    for f in out["faces"]:
        f["edges"] = sorted(maps["edges"][e] for e in f["edges"])
    for e in out["edges"]:
        e["faces"] = sorted(maps["faces"][f] for f in e["faces"])
        e["verts"] = sorted(maps["vertices"][v] for v in e["verts"])
    out["cells"] = [dict(c, faces=[(maps["faces"][f], t) for f, t in c["faces"]]) for c in topo["cells"]]
    return out


def _sids(topo):
    """{geometry: sid} per kind, the geometry rounded so both listings compare."""
    r = lambda v: tuple(round(x, 9) for x in v)  # noqa: E731
    return (
        {(r(f["centroid"]), r(f["normal"])): f["attrs"]["sid"] for f in topo["faces"]},
        {r(e["mid"]): e["attrs"]["sid"] for e in topo["edges"]},
        {r(v["p"]): v["attrs"]["sid"] for v in topo["vertices"]},
    )


BOXES = [((0, 0, 0), (1, 0.5, 0.02)), ((0.2, 0.1, 0.02), (0.22, 0.4, 0.3))]
BODIES = ["base_plate", "stiffener"]


def test_ids_are_per_body_and_dense():
    topo = assign_input_ids(_box_topology(BOXES), BODIES)
    faces = [f["attrs"]["sid"] for f in topo["faces"]]
    assert sorted(s for s in faces if s.startswith("base_plate:")) == sorted(f"base_plate:F{k}" for k in range(6))
    assert sorted(s for s in faces if s.startswith("stiffener:")) == sorted(f"stiffener:F{k}" for k in range(6))
    assert len({e["attrs"]["sid"] for e in topo["edges"]}) == 24
    assert len({v["attrs"]["sid"] for v in topo["vertices"]}) == 16
    assert topo["cells"][1]["sources"] == ["stiffener"]
    assert all(len(f["attrs"]["key"]) == 7 for f in topo["faces"])


def test_ids_do_not_depend_on_listing_order():
    ref = _sids(assign_input_ids(_box_topology(BOXES), BODIES))
    for seed in range(3):
        assert _sids(assign_input_ids(_shuffled(_box_topology(BOXES), seed), BODIES)) == ref


def test_ids_of_a_body_do_not_depend_on_other_bodies():
    alone = _sids(assign_input_ids(_box_topology(BOXES[:1]), BODIES[:1]))
    both = _sids(assign_input_ids(_box_topology(BOXES), BODIES))
    for got, want in zip(both, alone):
        assert {k: v for k, v in got.items() if v.startswith("base_plate:")} == want


def test_sids_survive_the_glb(tmp_path):
    topo = assign_input_ids(_box_topology(BOXES), BODIES)
    write_topo_glb(topo, tmp_path / "input_topo.glb")
    table = read_topo_table(tmp_path / "input_topo.glb")["ADA_topology"]
    assert table["faces"][0]["attrs"]["sid"] == topo["faces"][0]["attrs"]["sid"]
    assert table["vertices"][3]["attrs"]["sid"] == topo["vertices"][3]["attrs"]["sid"]
    assert table["cells"][0]["sources"] == ["base_plate"]
