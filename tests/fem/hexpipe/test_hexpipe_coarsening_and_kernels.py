"""Synthetic unit tests for hexpipe coarsening rules, beveled-axis recovery, structured 4-sided caps,
and kernel acceleration parity."""

from __future__ import annotations

import numpy as np
import pytest

from ada.cad import available_backends
from ada.fem.hexpipe.classify.prism import best_prism
from ada.fem.hexpipe.classify.topo_sweep import VT, local_check
from ada.fem.hexpipe.classify.topology import CellTopology
from ada.fem.hexpipe.config import HexPipeConfig
from ada.fem.hexpipe.geom.facade import Kernel
from ada.fem.hexpipe.mesh.mesher import mesh_cells
from ada.fem.hexpipe.mesh.quality import _EDGES, scaled_jacobian
from ada.fem.hexpipe.models import PlateSpec
from ada.fem.hexpipe.partition.rules.mesher_loop import defect_candidates


def _box_plate(name: str, x0: float, y0: float, x1: float, y1: float, z0: float, t: float) -> PlateSpec:
    return PlateSpec(
        name=name,
        origin=(x0, y0, z0),
        xdir=(1.0, 0.0, 0.0),
        ydir=(0.0, 1.0, 0.0),
        normal=(0.0, 0.0, 1.0),
        thickness=t,
        outer=((0.0, 0.0), (x1 - x0, 0.0), (x1 - x0, y1 - y0), (0.0, y1 - y0)),
    )


def _many_to_one_box_topo(n_top_strips: int = 10, n_bot_strips: int = 1) -> CellTopology:
    """Synthetic unit cube topology whose top cap is split into ``n_top_strips`` rectangular faces
    along X and whose bottom cap is split into ``n_bot_strips`` rectangular faces along X."""
    verts: list[dict] = []
    vmap: dict[tuple[float, float, float], int] = {}

    def vid(x: float, y: float, z: float) -> int:
        k = (round(x, 8), round(y, 8), round(z, 8))
        if k not in vmap:
            vmap[k] = len(verts)
            verts.append({"id": vmap[k], "p": list(k)})
        return vmap[k]

    edges: list[dict] = []
    emap: dict[tuple[int, int], int] = {}

    def eid(a: int, b: int) -> int:
        k = (min(a, b), max(a, b))
        if k not in emap:
            pa = np.asarray(verts[k[0]]["p"], float)
            pb = np.asarray(verts[k[1]]["p"], float)
            emap[k] = len(edges)
            edges.append(
                {
                    "id": emap[k],
                    "verts": [k[0], k[1]],
                    "start": pa.tolist(),
                    "end": pb.tolist(),
                    "mid": (0.5 * (pa + pb)).tolist(),
                    "kind": "line",
                    "length": float(np.linalg.norm(pb - pa)),
                }
            )
        return emap[k]

    faces: list[dict] = []
    probes: dict[str, list[bool]] = {}

    def add_quad(pts: list[tuple[float, float, float]], normal: tuple[float, float, float]) -> int:
        vs = [vid(*p) for p in pts]
        es = [eid(vs[i], vs[(i + 1) % len(vs)]) for i in range(len(vs))]
        P = np.asarray([verts[i]["p"] for i in vs], float)
        fid = len(faces)
        faces.append(
            {
                "id": fid,
                "edges": es,
                "surface": "plane",
                "centroid": P.mean(0).tolist(),
                "point": P.mean(0).tolist(),
                "area": 0.1,
                "normal": list(normal),
            }
        )
        # normal points outward -> +eps is outside (False), -eps is inside (True)
        probes[str(fid)] = [False, True]
        return fid

    xs_top = np.linspace(0.0, 1.0, n_top_strips + 1)
    xs_bot = np.linspace(0.0, 1.0, n_bot_strips + 1)
    xs_all = sorted(set(round(float(x), 8) for x in np.concatenate([xs_top, xs_bot])))

    # Top cap faces (z = 1, normal +Z)
    for x0, x1 in zip(xs_top[:-1], xs_top[1:]):
        add_quad(
            [(float(x0), 0.0, 1.0), (float(x1), 0.0, 1.0), (float(x1), 1.0, 1.0), (float(x0), 1.0, 1.0)],
            (0.0, 0.0, 1.0),
        )
    # Bottom cap faces (z = 0, normal -Z)
    for x0, x1 in zip(xs_bot[:-1], xs_bot[1:]):
        add_quad(
            [(float(x0), 0.0, 0.0), (float(x0), 1.0, 0.0), (float(x1), 1.0, 0.0), (float(x1), 0.0, 0.0)],
            (0.0, 0.0, -1.0),
        )
    # Y = 0 and Y = 1 side faces (chains split along xs_top / xs_bot vertices)
    y0_loop = [(float(x), 0.0, 0.0) for x in xs_bot] + [(float(x), 0.0, 1.0) for x in reversed(xs_top)]
    add_quad(y0_loop, (0.0, -1.0, 0.0))
    y1_loop = [(float(x), 1.0, 0.0) for x in xs_bot] + [(float(x), 1.0, 1.0) for x in reversed(xs_top)]
    add_quad(y1_loop, (0.0, 1.0, 0.0))
    # X = 0 and X = 1 side faces
    add_quad([(0.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 1.0, 1.0), (0.0, 0.0, 1.0)], (-1.0, 0.0, 0.0))
    add_quad([(1.0, 0.0, 0.0), (1.0, 0.0, 1.0), (1.0, 1.0, 1.0), (1.0, 1.0, 0.0)], (1.0, 0.0, 0.0))
    _ = xs_all

    return CellTopology.from_dict(
        {
            "schema": "ada.hexpipe/cell-topology@1",
            "vertices": verts,
            "edges": edges,
            "faces": faces,
            "cells": [
                {
                    "id": 0,
                    "faces": [f["id"] for f in faces],
                    "centroid": [0.5, 0.5, 0.5],
                    "bbox": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0],
                    "volume": 1.0,
                    "probes": probes,
                }
            ],
        }
    )


def test_many_to_one_cap_allowance():
    topo_m2o = _many_to_one_box_topo(n_top_strips=10, n_bot_strips=1)
    tp_strict = local_check(topo_m2o, 0, [0.0, 0.0, 1.0], max_source_faces=8, many_to_one_cap=0)
    assert not tp_strict.ok
    assert "more than 8" in tp_strict.reason

    tp_relaxed = local_check(topo_m2o, 0, [0.0, 0.0, 1.0], max_source_faces=8, many_to_one_cap=64)
    assert tp_relaxed.ok

    # Two-sided multi-face patchwork must remain bounded by max_source_faces even with many_to_one_cap=64.
    topo_both = _many_to_one_box_topo(n_top_strips=10, n_bot_strips=10)
    tp_both = local_check(topo_both, 0, [0.0, 0.0, 1.0], max_source_faces=8, many_to_one_cap=64)
    assert not tp_both.ok


def _backends():
    return [b.value for b in available_backends() if b.value != "solidcore"]


@pytest.fixture(params=_backends() or [pytest.param(None, marks=pytest.mark.skip("no CAD backend"))])
def kernel(request):
    k = Kernel(request.param)
    try:
        box = k.backend.make_box(1, 1, 1)
        k.backend.edge_infos(box)
        k.backend.copy_shapes([box])
    except NotImplementedError as exc:
        pytest.skip(f"{request.param}: {str(exc)[:80]}")
    return k


def test_best_prism_beveled_cylinder_recovers_exact_axis(kernel):
    """A cylindrical shell with end caps beveled by 4 deg off its axis must recover the exact
    cylinder axis (not a beveled cap normal) as an exact sheared prism (topo=False)."""
    from ada.geom.booleans import BoolOpEnum

    k = kernel
    bk = k.backend
    outer = bk.make_cylinder(0.30, 0.80)
    inner = bk.make_cylinder(0.26, 0.80)
    tube = bk.boolean(BoolOpEnum.DIFFERENCE, outer, inner)
    # Bevel top and bottom with half-spaces tilted 4 deg about the Y axis
    ang = np.radians(4.0)
    n_top = (float(np.sin(ang)), 0.0, float(np.cos(ang)))
    n_bot = (float(np.sin(ang)), 0.0, float(-np.cos(ang)))
    hs_top = bk.make_halfspace((0.0, 0.0, 0.65), n_top, flip=False)
    hs_bot = bk.make_halfspace((0.0, 0.0, 0.15), n_bot, flip=False)
    beveled = bk.boolean(BoolOpEnum.DIFFERENCE, bk.boolean(BoolOpEnum.DIFFERENCE, tube, hs_top), hs_bot)
    sols = bk.solids(beveled)
    assert len(sols) == 1
    topo = CellTopology.from_dict(k.cell_topology(sols, [0]))
    pr = best_prism(topo, 0, face_dirs=12, topo_fallback=True)
    assert pr.caps_match
    assert abs(float(np.asarray(pr.d) @ np.array([0.0, 0.0, 1.0]))) > 0.9999


def test_structured_4sided_cap_and_mesh_quality_parity(kernel):
    k = kernel
    bk = k.backend
    box = bk.make_box(0.4, 0.2, 0.04)
    cfg = HexPipeConfig().replace(mesh={"element_size": 0.05, "min_layers": 2, "order": 1})
    hm = mesh_cells({"plate": [box]}, kernel=k, cfg=cfg, dirs={"plate": (0.0, 0.0, 1.0)}, thickness={"plate": 0.04})
    assert hm.meshed_fraction == pytest.approx(1.0)
    assert hm.stats["elements"].get("hex8", 0) > 0
    # Direct 4-sided structured cap should mesh without needing any free gmsh cap
    fcounts = hm.stats["virtual_topology"]["face_meshes"]
    assert fcounts["free"] == 0
    assert fcounts["structured"] >= 5

    # Verify backend mesh_quality (when available) matches pure-NumPy scaled_jacobian + AR identically.
    ids, conn, _ = hm.blocks["hex8"]
    pos = np.zeros((int(hm.node_ids.max()) + 1, 3), dtype=np.float64)
    pos[hm.node_ids.astype(int)] = hm.nodes
    mq = k.mesh_quality(pos, conn, "hex8")
    if mq is not None:
        P = pos[conn]
        sj_ref = scaled_jacobian("hex", P)
        e = np.asarray(_EDGES["hex"])
        L = np.linalg.norm(P[:, e[:, 0]] - P[:, e[:, 1]], axis=2)
        ar_ref = L.max(1) / np.maximum(L.min(1), 1e-30)
        np.testing.assert_allclose(mq["sj"], sj_ref, atol=1e-12, rtol=1e-12)
        np.testing.assert_allclose(mq["ar"], ar_ref, atol=1e-12, rtol=1e-12)


def test_vt_on_segment_sorted_axis_matches_bruteforce():
    rng = np.random.default_rng(42)
    pts = rng.uniform(-2.0, 2.0, size=(200, 3))
    # Inject collinear interior points along several random segments
    verts = [{"id": i, "p": pts[i].tolist()} for i in range(len(pts))]
    edges = []
    for k_i in range(10):
        a, b = 2 * k_i, 2 * k_i + 1
        pa, pb = pts[a], pts[b]
        for frac in (0.25, 0.5, 0.75):
            idx = len(verts)
            verts.append({"id": idx, "p": (pa + frac * (pb - pa)).tolist()})
        edges.append(
            {
                "id": k_i,
                "verts": [a, b],
                "start": pa.tolist(),
                "end": pb.tolist(),
                "mid": (0.5 * (pa + pb)).tolist(),
                "kind": "line",
                "length": float(np.linalg.norm(pb - pa)),
            }
        )
    topo = CellTopology.from_dict(
        {
            "schema": "ada.hexpipe/cell-topology@1",
            "vertices": verts,
            "edges": edges,
            "faces": [
                {
                    "id": 0,
                    "edges": [e["id"] for e in edges],
                    "surface": "plane",
                    "centroid": [0.0, 0.0, 0.0],
                    "point": [0.0, 0.0, 0.0],
                    "area": 1.0,
                    "normal": [0.0, 0.0, 1.0],
                }
            ],
            "cells": [
                {
                    "id": 0,
                    "faces": [0],
                    "centroid": [0.0, 0.0, 0.0],
                    "bbox": [-2.0, -2.0, -2.0, 2.0, 2.0, 2.0],
                    "volume": 1.0,
                    "probes": {"0": [False, True]},
                }
            ],
        }
    )
    vt = VT(topo, 1e-3, [0])
    # Check every pair against brute force
    for s in range(min(20, len(vt.rep))):
        for e in range(s + 1, min(20, len(vt.rep))):
            got = vt._on_segment(s, e)
            ps, pe = vt.rep[s], vt.rep[e]
            L = float(np.linalg.norm(pe - ps))
            if L <= 0:
                ref = []
            else:
                u = (pe - ps) / L
                W = vt.rep - ps
                t = W @ u
                dist = np.linalg.norm(W - t[:, None] * u, axis=1)
                hit = np.nonzero((t > 0) & (t < L) & (dist < vt.tol))[0]
                ref = [k for _, k in sorted((float(t[k]), int(k)) for k in hit if k != s and k != e)]
            assert got == ref


def test_defect_candidates_proposes_interior_loop_vertex():
    """A non-mappable side face with a single outer loop carrying an interior vertex (e.g. a curved
    or RRR junction) must yield a candidate plane through that interior vertex."""
    # Single-loop side face in the XZ plane (sweep dir = Z) with an interior junction vertex at x = 0.5
    verts = [
        {"id": 0, "p": [0.0, 0.0, 0.0]},
        {"id": 1, "p": [1.0, 0.0, 0.0]},
        {"id": 2, "p": [1.0, 0.0, 1.0]},
        {"id": 3, "p": [0.5, 0.0, 0.5]},
        {"id": 4, "p": [0.0, 0.0, 1.0]},
    ]
    pairs = [(0, 1), (1, 2), (2, 3), (3, 4), (4, 0)]
    edges = []
    for i, (a, b) in enumerate(pairs):
        pa, pb = np.asarray(verts[a]["p"], float), np.asarray(verts[b]["p"], float)
        edges.append(
            {
                "id": i,
                "verts": [a, b],
                "start": pa.tolist(),
                "end": pb.tolist(),
                "mid": (0.5 * (pa + pb)).tolist(),
                "kind": "line",
                "length": float(np.linalg.norm(pb - pa)),
            }
        )
    topo = CellTopology.from_dict(
        {
            "schema": "ada.hexpipe/cell-topology@1",
            "vertices": verts,
            "edges": edges,
            "faces": [
                {
                    "id": 0,
                    "edges": list(range(len(edges))),
                    "surface": "plane",
                    "centroid": [0.5, 0.0, 0.5],
                    "point": [0.5, 0.0, 0.5],
                    "area": 0.75,
                    "normal": [0.0, -1.0, 0.0],
                }
            ],
            "cells": [
                {
                    "id": 0,
                    "faces": [0],
                    "centroid": [0.5, 0.5, 0.5],
                    "bbox": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0],
                    "volume": 1.0,
                    "probes": {"0": [False, True]},
                }
            ],
        }
    )
    vt = VT(topo, 1e-3, [0])

    class _FakeTP:
        defect = ("side", vt.vface[0])

    cands = defect_candidates(vt, _FakeTP(), [0.0, 0.0, 1.0])
    xs = [round(float(p0[0]), 3) for p0, _n, _a, _src in cands]
    assert 0.5 in xs


def test_native_cell_topology_and_classify_batch_parity(kernel):
    """When the backend provides native extract_cell_topology and classify_points_batch, they must
    match the pure-Python Kernel.cell_topology and Kernel.inside paths."""
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    b1 = bk.make_box(0.4, 0.3, 0.1)
    mat = np.eye(4)
    mat[0, 3] = 0.4
    b2 = bk.transform(bk.make_box(0.4, 0.3, 0.1), mat)
    cyl = bk.make_cylinder(0.12, 0.25)
    # Fuse two adjacent boxes so they share an internal face
    fused = bk.boolean(BoolOpEnum.UNION, b1, b2)
    solids = [b1, b2, cyl]
    if len(bk.solids(fused)) == 1:
        solids = [b1, b2, cyl]

    # Compare native extract_cell_topology vs pure-Python path
    if getattr(bk, "extract_cell_topology", None) is not None:
        nat_handles = {}
        t_nat = kernel.cell_topology(solids, [10, 20, 30], edge_handles=nat_handles)
        # Every returned edge handle must be directly sampleable through edge_points / edge_samples
        assert len(nat_handles) == len(t_nat["edges"])
        for eid, eh in list(nat_handles.items())[:5]:
            pts = bk.edge_samples(eh, 5)
            assert len(pts) == 1 and pts[0].shape == (5, 3)

        # Force Python fallback on a lightweight proxy without extract_cell_topology
        class _PyOnly:
            def __getattr__(self, name):
                if name == "extract_cell_topology":
                    return None
                return getattr(bk, name)

        py_handles = {}
        t_py = Kernel(_PyOnly()).cell_topology(solids, [10, 20, 30], edge_handles=py_handles)
        assert t_nat["schema"] == t_py["schema"]
        assert len(t_nat["cells"]) == len(t_py["cells"]) == 3
        assert len(t_nat["vertices"]) == len(t_py["vertices"])
        assert len(t_nat["edges"]) == len(t_py["edges"]) == len(py_handles)
        assert len(t_nat["faces"]) == len(t_py["faces"])
        for cn, cp in zip(t_nat["cells"], t_py["cells"]):
            assert cn["id"] == cp["id"]
            assert cn["volume"] == pytest.approx(cp["volume"], rel=1e-6)
            assert cn["probes"] == cp["probes"]

    # Compare inside_batch vs sequential inside
    rng = np.random.default_rng(7)
    pts_list = [rng.uniform(-0.3, 0.7, size=(40, 3)) for _ in solids]
    batch_res = kernel.inside_batch(solids, pts_list)
    seq_res = [kernel.inside(s, p) for s, p in zip(solids, pts_list)]
    for b_arr, s_arr in zip(batch_res, seq_res):
        np.testing.assert_array_equal(b_arr, s_arr)


def test_native_seed_balance_and_vt_on_segment_batch_parity(kernel):
    """When the backend provides balance_sweep_seeds and vt_on_segment_batch, they must agree with
    the pure-Python Mesher.seed() and VT._on_segment() implementations."""
    from ada.fem.hexpipe.mesh.sweep_mesher import Mesher

    # 1. vt_on_segment_batch parity
    rng = np.random.default_rng(123)
    rep = rng.uniform(-1.0, 1.0, size=(120, 3))
    extra = np.array([rep[0] + f * (rep[1] - rep[0]) for f in (0.2, 0.5, 0.8)])
    rep = np.vstack([rep, extra])
    segs = np.array([[i, (i + 1) % 30] for i in range(30)], dtype=np.int32)
    got = kernel.vt_on_segment_batch(rep, segs, 1e-3)
    if got is not None:
        assert len(got) == len(segs)
        for idx, (s, e) in enumerate(segs.tolist()):
            ps, pe = rep[s], rep[e]
            L = float(np.linalg.norm(pe - ps))
            u = (pe - ps) / L
            W = rep - ps
            t = W @ u
            dist = np.linalg.norm(W - t[:, None] * u, axis=1)
            hit = np.nonzero((t > 0) & (t < L) & (dist < 1e-3))[0]
            ref = [k for _, k in sorted((float(t[k]), int(k)) for k in hit if k != s and k != e)]
            assert list(got[idx]) == ref

    # 2. balance_sweep_seeds parity on a 2-box meshed assembly
    bk = kernel.backend
    box = bk.make_box(0.4, 0.2, 0.04)
    cfg = HexPipeConfig().replace(mesh={"element_size": 0.05, "min_layers": 2, "order": 1})
    hm_nat = mesh_cells(
        {"plate": [box]}, kernel=kernel, cfg=cfg, dirs={"plate": (0.0, 0.0, 1.0)}, thickness={"plate": 0.04}
    )
    assert hm_nat.meshed_fraction == pytest.approx(1.0)
    # Also test Mesher.seed directly with vs without seed_balance_fn
    if getattr(kernel.backend, "balance_sweep_seeds", None) is not None:
        topo = CellTopology.from_dict(kernel.cell_topology([box], [0]))
        vt = VT(topo, 1e-3, [0])
        from ada.fem.hexpipe.classify.topo_sweep import topo_prism

        tp = topo_prism(vt, 0, np.array([0.0, 0.0, 1.0]))

        class _Cell:
            id = 0
            volume = 0.0032

        m_nat = Mesher(vt, {0: _Cell()}, {0: tp}, cfg.mesh, seed_balance_fn=kernel.balance_sweep_seeds)
        m_nat.seed()
        m_py = Mesher(vt, {0: _Cell()}, {0: tp}, cfg.mesh, seed_balance_fn=None)
        m_py.seed()
        assert m_nat.ndiv == m_py.ndiv
        assert m_nat.seed_dropped == m_py.seed_dropped
        assert m_nat.seed_iterations == m_py.seed_iterations


def test_defect_candidates_prefers_larger_clean_side():
    """When a defective side face sits near one end of a cell along t, defect_candidates must put
    the cut plane facing the larger clean side of the cell first."""
    verts = [
        {"id": 0, "p": [0.90, 0.0, 0.0]},
        {"id": 1, "p": [0.92, 0.0, 0.0]},
        {"id": 2, "p": [0.92, 0.0, 1.0]},
        {"id": 3, "p": [0.90, 0.0, 1.0]},
    ]
    pairs = [(0, 1), (1, 2), (2, 3), (3, 0)]
    edges = []
    for i, (a, b) in enumerate(pairs):
        pa, pb = np.asarray(verts[a]["p"], float), np.asarray(verts[b]["p"], float)
        edges.append(
            {
                "id": i,
                "verts": [a, b],
                "start": pa.tolist(),
                "end": pb.tolist(),
                "mid": (0.5 * (pa + pb)).tolist(),
                "kind": "line",
                "length": float(np.linalg.norm(pb - pa)),
            }
        )
    topo = CellTopology.from_dict(
        {
            "schema": "ada.hexpipe/cell-topology@1",
            "vertices": verts,
            "edges": edges,
            "faces": [
                {
                    "id": 0,
                    "edges": [0, 1, 2, 3],
                    "surface": "plane",
                    "centroid": [0.91, 0.0, 0.5],
                    "point": [0.91, 0.0, 0.5],
                    "area": 0.02,
                    "normal": [0.0, -1.0, 0.0],
                }
            ],
            "cells": [
                {
                    "id": 0,
                    "faces": [0],
                    "centroid": [0.5, 0.5, 0.5],
                    "bbox": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0],
                    "volume": 1.0,
                    "probes": {"0": [False, True]},
                }
            ],
        }
    )
    vt = VT(topo, 1e-3, [0])

    class _FakeTP:
        defect = ("side", vt.vface[0])

    cell_pts = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 1.0]])
    cands = defect_candidates(vt, _FakeTP(), [0.0, 0.0, 1.0], cell_pts=cell_pts)
    assert len(cands) >= 2
    assert round(float(cands[0][0][0]), 2) == 0.90


def test_mesher_free_disjoint_outer_loops():
    """A planar cap face whose boundary consists of two disjoint outer loops (e.g. a face bridged
    across by an imprint) must mesh BOTH outer regions rather than treating the second loop as a hole."""
    from ada.fem.hexpipe.mesh.gmsh_session import gmsh_session
    from ada.fem.hexpipe.mesh.sweep_mesher import Mesher

    # Two disjoint 0.2x0.2 squares on z=0 belonging to the same face 0: [0,0.2]x[0,0.2] and [0.4,0.6]x[0,0.2]
    pts = [
        (0.0, 0.0, 0.0),
        (0.2, 0.0, 0.0),
        (0.2, 0.2, 0.0),
        (0.0, 0.2, 0.0),
        (0.4, 0.0, 0.0),
        (0.6, 0.0, 0.0),
        (0.6, 0.2, 0.0),
        (0.4, 0.2, 0.0),
    ]
    verts = [{"id": i, "p": list(p)} for i, p in enumerate(pts)]
    pairs = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4)]
    edges = []
    for i, (a, b) in enumerate(pairs):
        pa, pb = np.asarray(pts[a], float), np.asarray(pts[b], float)
        edges.append(
            {
                "id": i,
                "verts": [a, b],
                "start": pa.tolist(),
                "end": pb.tolist(),
                "mid": (0.5 * (pa + pb)).tolist(),
                "kind": "line",
                "length": float(np.linalg.norm(pb - pa)),
            }
        )
    topo = CellTopology.from_dict(
        {
            "schema": "ada.hexpipe/cell-topology@1",
            "vertices": verts,
            "edges": edges,
            "faces": [
                {
                    "id": 0,
                    "edges": list(range(len(edges))),
                    "surface": "plane",
                    "centroid": [0.3, 0.1, 0.0],
                    "point": [0.3, 0.1, 0.0],
                    "area": 0.08,
                    "normal": [0.0, 0.0, 1.0],
                }
            ],
            "cells": [
                {
                    "id": 0,
                    "faces": [0],
                    "centroid": [0.3, 0.1, 0.0],
                    "bbox": [0.0, 0.0, 0.0, 0.6, 0.2, 0.1],
                    "volume": 0.008,
                    "probes": {"0": [False, True]},
                }
            ],
        }
    )
    vt = VT(topo, 1e-4, [0])
    vf0 = vt.vface[0]
    cfg = HexPipeConfig().replace(mesh={"element_size": 0.1, "order": 1})
    with gmsh_session():
        M = Mesher(vt, {}, {}, cfg.mesh)
        M.ndiv = {e: 2 for e in range(len(vt.ve_a))}
        M.eparam = {}
        M.free(vf0, 0.1)
        xs = [float(M.N.x[n][0]) for el in M.fmesh[vf0] for n in el]
        # Both disjoint loops ([0..0.2] and [0.4..0.6]) must have generated elements!
        assert any(x < 0.25 for x in xs)
        assert any(x > 0.35 for x in xs)


def test_native_mesh_skin_laplace_and_cap_repair_parity(kernel):
    """When the backend provides extract_mesh_skin, solve_laplace, and cap_repair, verify exact
    parity with the pure-Python/NumPy fallbacks."""
    from ada.fem.hexpipe.mesh.mesher import _skin
    from ada.fem.hexpipe.mesh.quality import _fan_area
    from ada.fem.hexpipe.mesh.sweep_mesher import _cap_repair, _solve_laplace

    # 1. extract_mesh_skin parity on 2 shared hexes
    x = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float)
    x2 = x + np.array([1.0, 0.0, 0.0])
    # Merge shared x=1 nodes cleanly: 12 nodes total (1-based with dummy row 0)
    pts = [np.zeros(3)]
    pmap = {}

    def nid(p):
        k_ = tuple(np.round(p, 8).tolist())
        if k_ not in pmap:
            pmap[k_] = len(pts)
            pts.append(p)
        return pmap[k_]

    c0 = [nid(p) for p in x]
    c1 = [nid(p) for p in x2]
    pos = np.asarray(pts, dtype=np.float64)
    h_conn = np.array([c0, c1], dtype=np.int64)
    h_cid = np.array([0, 1], dtype=np.int64)
    w_conn = np.zeros((0, 6), dtype=np.int64)
    w_cid = np.zeros(0, dtype=np.int64)
    sk_nat = kernel.extract_mesh_skin(pos, h_conn, h_cid, w_conn, w_cid)
    if sk_nat is not None:
        C_py, N_py, O_py, sg_py = _skin({"hex8": (np.arange(2), h_conn, h_cid)}, pos)
        area_py = sum(_fan_area(F, pos) for F, _, _ in sg_py.values())
        assert len(sk_nat["owners"]) == len(O_py) == 10
        assert sk_nat["skin_area"] == pytest.approx(area_py, rel=1e-12)
        # Sort both by centre for order-independent comparison
        o_nat = np.lexsort((sk_nat["centres"][:, 2], sk_nat["centres"][:, 1], sk_nat["centres"][:, 0]))
        o_py = np.lexsort((C_py[:, 2], C_py[:, 1], C_py[:, 0]))
        np.testing.assert_allclose(sk_nat["centres"][o_nat], C_py[o_py], atol=1e-12)
        np.testing.assert_allclose(sk_nat["normals"][o_nat], N_py[o_py], atol=1e-12)
        np.testing.assert_array_equal(sk_nat["owners"][o_nat], O_py[o_py])

    # 2. solve_laplace parity (small Cholesky + larger PCG)
    for gsize in (4, 12):
        n_int = gsize * gsize
        eii, eib = [], []
        deg = np.full(n_int, 4.0, dtype=np.float64)
        b_pts = []
        for i in range(gsize):
            for j in range(gsize):
                u = i * gsize + j
                for di, dj in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    ni, nj = i + di, j + dj
                    if 0 <= ni < gsize and 0 <= nj < gsize:
                        v = ni * gsize + nj
                        if u < v:
                            eii.append((u, v))
                    else:
                        bi = len(b_pts)
                        b_pts.append([float(ni), float(nj), float(ni * nj)])
                        eib.append((u, bi))
        eii_a = np.asarray(eii, dtype=np.int64).reshape(-1, 2)
        eib_a = np.asarray(eib, dtype=np.int64).reshape(-1, 2)
        rhs_b = np.asarray(b_pts, dtype=np.float64)
        sol_nat = kernel.solve_laplace(n_int, eii_a, eib_a, deg, rhs_b)
        if sol_nat is not None:
            sol_py = _solve_laplace(n_int, eii_a, eib_a, deg, rhs_b)
            np.testing.assert_allclose(sol_nat, sol_py, atol=1e-8, rtol=1e-8)

    # 3. cap_repair parity on a distorted 2x2 quad patch
    xy = np.array(
        [
            [0.0, 0.0],
            [1.0, 0.0],
            [2.0, 0.0],
            [0.0, 1.0],
            [1.85, 1.85],
            [2.0, 1.0],
            [0.0, 2.0],
            [1.0, 2.0],
            [2.0, 2.0],
        ],
        dtype=np.float64,
    )
    quads = np.array([[0, 1, 4, 3], [1, 2, 5, 4], [3, 4, 7, 6], [4, 5, 8, 7]], dtype=np.int32)
    tris = np.zeros((0, 3), dtype=np.int32)
    fixed_mask = np.array([1, 1, 1, 1, 0, 1, 1, 1, 1], dtype=np.uint8)
    cr_nat = kernel.cap_repair(quads, tris, xy, fixed_mask, 0.5)
    if cr_nat is not None:
        X2_py = {i: xy[i].copy() for i in range(len(xy))}
        el_py, mv_py, nsp_py = _cap_repair([tuple(r) for r in quads.tolist()], X2_py, {0, 1, 2, 3, 5, 6, 7, 8}, 0.5)
        assert sorted(int(x) for x in cr_nat["moved"]) == sorted(mv_py)
        assert int(cr_nat["nsplit"]) == nsp_py
        assert len(cr_nat["quads"]) + len(cr_nat["tris"]) == len(el_py)
        np.testing.assert_allclose(cr_nat["xy"][4], X2_py[4], atol=1e-12)


def test_rail_sliver_split_collapses_zero_cap_triangle():
    """A zero-cap-edge 3-edge rail sliver (e.g. a narrow crescent between a straight rail and a
    neighbouring split rail) must collapse conformally via ``rail_sliver_split`` in ``classify_rounds``."""
    from ada.fem.hexpipe.classify.topo_sweep import classify_rounds

    # Box [0, 0.2] x [0, 0.2] x [0, 0.05] with a 1 mm lateral rail sliver along edge (1 -> 5)
    verts = [
        [0.0, 0.0, 0.0],  # 0
        [0.2, 0.0, 0.0],  # 1
        [0.2, 0.2, 0.0],  # 2
        [0.0, 0.2, 0.0],  # 3
        [0.0, 0.0, 0.05],  # 4
        [0.2, 0.0, 0.05],  # 5
        [0.2, 0.2, 0.05],  # 6
        [0.0, 0.2, 0.05],  # 7
        [0.201, 0.0, 0.02],  # 8: 1 mm off the vertical rail (1 -> 5)
    ]

    def mk_edge(eid, a, b):
        pa, pb = np.array(verts[a]), np.array(verts[b])
        return {
            "id": eid,
            "verts": [a, b],
            "kind": "line",
            "length": float(np.linalg.norm(pb - pa)),
            "start": pa.tolist(),
            "mid": (0.5 * (pa + pb)).tolist(),
            "end": pb.tolist(),
        }

    edges = [
        mk_edge(0, 0, 1),
        mk_edge(1, 1, 2),
        mk_edge(2, 2, 3),
        mk_edge(3, 3, 0),
        mk_edge(4, 4, 5),
        mk_edge(5, 5, 6),
        mk_edge(6, 6, 7),
        mk_edge(7, 7, 4),
        mk_edge(8, 0, 4),
        mk_edge(9, 1, 5),  # straight chord rail
        mk_edge(10, 2, 6),
        mk_edge(11, 3, 7),
        mk_edge(12, 1, 8),  # bent rail half 1
        mk_edge(13, 8, 5),  # bent rail half 2
    ]

    def mk_face(fid, es, nrm, pt, area, surface="plane"):
        return {
            "id": fid,
            "edges": es,
            "surface": surface,
            "centroid": pt,
            "point": pt,
            "area": area,
            "normal": nrm,
        }

    faces = [
        mk_face(0, [0, 1, 2, 3], [0.0, 0.0, -1.0], [0.1, 0.1, 0.0], 0.04),  # bottom
        mk_face(1, [4, 5, 6, 7], [0.0, 0.0, 1.0], [0.1, 0.1, 0.05], 0.04),  # top
        mk_face(2, [0, 9, 4, 8], [0.0, -1.0, 0.0], [0.1, 0.0, 0.025], 0.01),  # front (uses chord e9)
        mk_face(3, [1, 10, 5, 13, 12], [1.0, 0.0, 0.0], [0.2, 0.1, 0.025], 0.01),  # right (uses e12, e13)
        mk_face(4, [2, 11, 6, 10], [0.0, 1.0, 0.0], [0.1, 0.2, 0.025], 0.01),  # back
        mk_face(5, [3, 8, 7, 11], [-1.0, 0.0, 0.0], [0.0, 0.1, 0.025], 0.01),  # left
        # Zero-cap-edge rail sliver triangle between e9 and (e12, e13)
        mk_face(6, [9, 12, 13], [0.0, -1.0, 0.0], [0.2003, 0.0, 0.023], 2.5e-5, surface="cylinder"),
    ]
    topo = CellTopology.from_dict(
        {
            "schema": "ada.hexpipe/cell-topology@1",
            "vertices": [{"id": i, "p": p} for i, p in enumerate(verts)],
            "edges": edges,
            "faces": faces,
            "cells": [
                {
                    "id": 0,
                    "faces": [0, 1, 2, 3, 4, 5, 6],
                    "centroid": [0.1, 0.1, 0.025],
                    "bbox": [0.0, 0.0, 0.0, 0.201, 0.2, 0.05],
                    "volume": 0.002,
                    "probes": {str(i): [False, True] for i in range(7)},
                }
            ],
        }
    )
    vt, tps, why_not, _forced, info = classify_rounds(
        topo,
        {0: (np.array([0.0, 0.0, 1.0]), 0, None)},
        [0],
        1e-4,
        0.05,
        0.05,
        2,
    )
    assert 0 in tps, f"cell should sweep after rail_sliver_split, got why_not={why_not}"
    assert vt.vface[6] is None
    assert any(rec.get("kind") == "rail_sliver_split" for rec in info)


def test_vt_collapses_doubled_non_closed_curved_ribbon():
    """A curved face whose two opposing non-closed curves merge onto the same virtual curve has
    zero width and must collapse in VT (``vface[f] is None``)."""
    verts = [
        [0.0, 0.0, 0.0],
        [0.0, 0.0, 0.05],
        [1e-5, 0.0, 0.0],
        [1e-5, 0.0, 0.05],
    ]
    topo = CellTopology.from_dict(
        {
            "schema": "ada.hexpipe/cell-topology@1",
            "vertices": [{"id": i, "p": p} for i, p in enumerate(verts)],
            "edges": [
                {
                    "id": 0,
                    "verts": [0, 1],
                    "kind": "circle",
                    "length": 0.051,
                    "start": verts[0],
                    "mid": [0.002, 0.0, 0.025],
                    "end": verts[1],
                },
                {
                    "id": 1,
                    "verts": [2, 3],
                    "kind": "circle",
                    "length": 0.051,
                    "start": verts[2],
                    "mid": [0.00201, 0.0, 0.025],
                    "end": verts[3],
                },
            ],
            "faces": [
                {
                    "id": 0,
                    "edges": [0, 1],
                    "surface": "cylinder",
                    "centroid": [0.002, 0.0, 0.025],
                    "point": [0.002, 0.0, 0.025],
                    "area": 1e-6,
                    "normal": [1.0, 0.0, 0.0],
                }
            ],
            "cells": [
                {
                    "id": 0,
                    "faces": [0],
                    "centroid": [0.0, 0.0, 0.025],
                    "bbox": [0.0, 0.0, 0.0, 0.003, 0.001, 0.05],
                    "volume": 1e-6,
                    "probes": {"0": [False, True]},
                }
            ],
        }
    )
    vt = VT(topo, 1e-4, [0])
    assert vt.vface[0] is None


def test_seed_cycle_isolates_multi_segment_rail():
    """When a ``seed_cycle`` refusal has no side-face lifting records (only rail lifting),
    ``refine_cuts`` must isolate the cell's multi-segment rail rather than falling back to a blind
    bisection."""
    from types import SimpleNamespace

    from ada.fem.hexpipe.classify.topo_sweep import topo_prism
    from ada.fem.hexpipe.mesh.refusals import refine_cuts

    # Box [0, 0.4] x [0, 0.2] x [0, 0.05] with a 2-segment rail at the corner (0.4, 0.0)
    verts = [
        [0.0, 0.0, 0.0],  # 0
        [0.4, 0.0, 0.0],  # 1
        [0.4, 0.2, 0.0],  # 2
        [0.0, 0.2, 0.0],  # 3
        [0.0, 0.0, 0.05],  # 4
        [0.4, 0.0, 0.05],  # 5
        [0.4, 0.2, 0.05],  # 6
        [0.0, 0.2, 0.05],  # 7
        [0.4, 0.0, 0.025],  # 8: midpoint splitting rail (1 -> 5) into 2 segments
    ]

    def mk_edge(eid, a, b):
        pa, pb = np.array(verts[a]), np.array(verts[b])
        return {
            "id": eid,
            "verts": [a, b],
            "kind": "line",
            "length": float(np.linalg.norm(pb - pa)),
            "start": pa.tolist(),
            "mid": (0.5 * (pa + pb)).tolist(),
            "end": pb.tolist(),
        }

    edges = [
        mk_edge(0, 0, 1),
        mk_edge(1, 1, 2),
        mk_edge(2, 2, 3),
        mk_edge(3, 3, 0),
        mk_edge(4, 4, 5),
        mk_edge(5, 5, 6),
        mk_edge(6, 6, 7),
        mk_edge(7, 7, 4),
        mk_edge(8, 0, 4),
        mk_edge(9, 1, 8),
        mk_edge(10, 8, 5),
        mk_edge(11, 2, 6),
        mk_edge(12, 3, 7),
    ]

    def mk_face(fid, es, nrm, pt, area):
        return {
            "id": fid,
            "edges": es,
            "surface": "plane",
            "centroid": pt,
            "point": pt,
            "area": area,
            "normal": nrm,
        }

    faces = [
        mk_face(0, [0, 1, 2, 3], [0.0, 0.0, -1.0], [0.2, 0.1, 0.0], 0.08),
        mk_face(1, [4, 5, 6, 7], [0.0, 0.0, 1.0], [0.2, 0.1, 0.05], 0.08),
        mk_face(2, [0, 9, 10, 4, 8], [0.0, -1.0, 0.0], [0.2, 0.0, 0.025], 0.02),
        mk_face(3, [1, 11, 5, 10, 9], [1.0, 0.0, 0.0], [0.4, 0.1, 0.025], 0.01),
        mk_face(4, [2, 12, 6, 11], [0.0, 1.0, 0.0], [0.2, 0.2, 0.025], 0.02),
        mk_face(5, [3, 8, 7, 12], [-1.0, 0.0, 0.0], [0.0, 0.1, 0.025], 0.01),
    ]
    topo = CellTopology.from_dict(
        {
            "schema": "ada.hexpipe/cell-topology@1",
            "vertices": [{"id": i, "p": p} for i, p in enumerate(verts)],
            "edges": edges,
            "faces": faces,
            "cells": [
                {
                    "id": 0,
                    "faces": [0, 1, 2, 3, 4, 5],
                    "centroid": [0.2, 0.1, 0.025],
                    "bbox": [0.0, 0.0, 0.0, 0.4, 0.2, 0.05],
                    "volume": 0.004,
                    "probes": {str(i): [False, True] for i in range(6)},
                }
            ],
        }
    )
    vt = VT(topo, 1e-4, [0])
    d = np.array([0.0, 0.0, 1.0])
    tp = topo_prism(vt, 0, d)
    assert tp.ok and any(len(r) == 2 for r in tp.rails)
    cell = SimpleNamespace(id=0, body="plate_a", volume=0.004, sweep_dir=(0.0, 0.0, 1.0), bbox=None)
    opts = HexPipeConfig().mesh
    res = refine_cuts(
        vt,
        {0: cell},
        {0: tp},
        {0: (d, 0, None)},
        {0: "seed counts cannot be balanced (a sweep chain closes on itself with another count)"},
        {0: {"kind": "seed_cycle", "lifting": [("rail", tp.rails[0])]}},
        SimpleNamespace(ndiv={}, size={}),
        opts,
        lambda _cid: (lambda P: np.ones(len(P), dtype=bool)),
    )
    cuts = res["refine_cuts"]
    assert cuts, "expected isolation cut proposals for rail-driven seed_cycle"
    # Must NOT fall back to low-confidence bisection
    assert all(c.get("confidence") != "low" for c in cuts)
    # Isolation plane must sit ~2*hs (0.1 m) from the multi-segment rail corner (x=0.4, y=0.0),
    # distinct from a blind cell-midpoint bisection at x=0.2.
    assert any(abs(c["point"][0] - 0.3) < 0.03 for c in cuts)


def test_thin_slice_step1_keeps_plate_layers_lean(kernel):
    """A 40 mm plate abutting a 3-slice stack (6 mm + 25 mm + 9 mm) must keep <= 4 layers through
    thickness (step=1 seeding and thin-slice min_layers=1) with zero interface cracks."""
    pytest.importorskip("gmsh")
    from ada.fem.hexpipe.conform.imprint import ImprintJob, run_imprint

    bk = kernel.backend

    def _box(dx, dy, dz, x0=0.0, y0=0.0, z0=0.0):
        m = np.eye(4)
        m[:3, 3] = [x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0]
        return bk.transform(bk.make_box(dx, dy, dz), m)

    # Imprint a 40 mm main plate against three stacked slices (6 + 25 + 9 = 40 mm)
    main_brep = kernel.cells_to_brep([_box(0.20, 0.15, 0.040, 0.0, 0.0, 0.0)])
    stack_brep = kernel.cells_to_brep(
        [
            _box(0.10, 0.15, 0.006, 0.20, 0.0, 0.000),
            _box(0.10, 0.15, 0.025, 0.20, 0.0, 0.006),
            _box(0.10, 0.15, 0.009, 0.20, 0.0, 0.031),
        ]
    )
    imp = run_imprint(ImprintJob("main", main_brep, [(1, "stack", stack_brep)], 0, "imprint", 0.0, 1e-5), kernel)
    bodies = {"main": imp.cells, "stack": stack_brep}
    dirs = {"main": (0.0, 0.0, 1.0), "stack": (0.0, 0.0, 1.0)}
    thick = {"main": 0.040, "stack": 0.040}
    cfg = HexPipeConfig().replace(mesh={"element_size": 0.05, "min_layers": 2, "order": 1})
    hm = mesh_cells(bodies, kernel=kernel, cfg=cfg, dirs=dirs, thickness=thick)
    assert hm.meshed_fraction == pytest.approx(1.0)
    assert hm.stats["interface_mesh_check"]["faces_without_partner"] == 0
    assert hm.stats["conformity"]["crack_area"] == pytest.approx(0.0, abs=1e-6)
    stack_layers = sorted(hm.stats["sweep_info"][c.id]["layers"] for c in hm.cells if c.body == "stack")
    # 6 mm and 9 mm thin slices get 1 layer each; 25 mm middle slice gets 2 layers -> 1 + 2 + 1 = 4 total
    assert stack_layers == [1, 1, 2]


def test_unstructured_pyramid_tet_fallback_conformal(kernel):
    """A swept hex plate glued to a non-sweepable stepped block meshes to 100% conformally with
    pyramid + tet fallback in the final pass (zero interface cracks, zero inverted elements, and
    valid mesh.vol.bin / mesh.glb encoding at both linear and quadratic order)."""
    pytest.importorskip("gmsh")
    from ada.fem.hexpipe.report.glb import mesh_glb_bytes, mesh_vol_bytes
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend

    def _box(dx, dy, dz, x0=0.0, y0=0.0, z0=0.0):
        m = np.eye(4)
        m[:3, 3] = [x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0]
        return bk.transform(bk.make_box(dx, dy, dz), m)

    plate = _box(0.20, 0.15, 0.04, 0.0, 0.0, 0.0)
    stepped = bk.unify_coplanar_faces(
        bk.boolean(BoolOpEnum.UNION, _box(0.12, 0.15, 0.04, 0.20, 0.0, 0.0), _box(0.06, 0.15, 0.08, 0.32, 0.0, 0.0))
    )
    bodies = {"plate": [plate], "stepped": [stepped]}
    dirs = {"plate": (0.0, 0.0, 1.0), "stepped": (0.0, 0.0, 1.0)}
    thick = {"plate": 0.04, "stepped": 0.04}

    # Intermediate refine mode (refine_cuts=True, final_fallback=False): stepped block stays refused
    cfg_ref = HexPipeConfig().replace(mesh={"element_size": 0.05, "order": 1, "refine_cuts": True})
    hm_ref = mesh_cells(bodies, kernel=kernel, cfg=cfg_ref, dirs=dirs, thickness=thick)
    assert 0.3 < hm_ref.meshed_fraction < 0.9

    # Final fallback pass at second order: 100% coverage with conformal pyramid13 + tet10 transition
    cfg_fin = HexPipeConfig().replace(
        mesh={"element_size": 0.05, "order": 2, "refine_cuts": False, "tet_fallback": True}
    )
    hm_fin = mesh_cells(bodies, kernel=kernel, cfg=cfg_fin, dirs=dirs, thickness=thick, final_fallback=True)
    assert hm_fin.meshed_fraction == pytest.approx(1.0)
    assert hm_fin.stats["interface_mesh_check"]["faces_without_partner"] == 0
    assert hm_fin.stats["conformity"]["crack_area"] == pytest.approx(0.0, abs=1e-5)
    assert hm_fin.stats["elements"].get("hex20", 0) > 0
    assert hm_fin.stats["elements"].get("pyramid13", 0) > 0
    assert hm_fin.stats["elements"].get("tet10", 0) > 0
    for et, bq in hm_fin.stats["by_type"].items():
        assert bq["inverted"] == 0, f"inverted elements in {et}"
    vol_bytes = mesh_vol_bytes(hm_fin, build="test")
    assert vol_bytes[:8] == b"ADAMVOL1"
    glb_bytes = mesh_glb_bytes(hm_fin, "hybrid")
    assert glb_bytes[:4] == b"glTF"


def test_cap_hole_single_cut_splits_annular_plate_into_pure_hex(kernel):
    """A plate cell with an internal circular hole is split once through the hole centre by
    ``partition.mesher_loop.cap_hole`` into two 1-loop C-shaped halves that sweep to 100% pure hex."""
    pytest.importorskip("gmsh")
    from ada.fem.hexpipe.partition.plate_job import PlateJob, run_plate_job
    from ada.fem.hexpipe.partition.split import ALGORITHM_FIELD, ALGORITHMS
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    m_box = np.eye(4)
    m_box[:3, 3] = [0.15, 0.10, 0.02]
    plate = bk.transform(bk.make_box(0.30, 0.20, 0.04), m_box)
    m_cyl = np.eye(4)
    m_cyl[:3, 3] = [0.15, 0.10, -0.01]
    hole = bk.transform(bk.make_cylinder(0.035, 0.06), m_cyl)
    annular = bk.boolean(BoolOpEnum.DIFFERENCE, plate, hole)

    res = run_plate_job(PlateJob("plate_hole", kernel.to_brep([annular]), (0.0, 0.0, 1.0)), kernel)
    algos = [c[ALGORITHM_FIELD] for c in res.stats.get("cuts", [])]
    assert ALGORITHMS["cap_hole"] in algos
    assert len(res.cells) == 2
    assert res.volume_out == pytest.approx(res.volume_in, rel=1e-5)

    cfg = HexPipeConfig().replace(mesh={"element_size": 0.04, "min_layers": 2, "order": 1})
    hm = mesh_cells(
        {"plate_hole": res.cells},
        kernel=kernel,
        cfg=cfg,
        dirs={"plate_hole": (0.0, 0.0, 1.0)},
        thickness={"plate_hole": 0.04},
    )
    assert hm.meshed_fraction == pytest.approx(1.0)
    assert hm.stats["interface_mesh_check"]["faces_without_partner"] == 0
    assert hm.stats["elements"].get("hex8", 0) > 0
    assert hm.stats["elements"].get("tet4", 0) == 0


def test_dual_sided_imprint_plate_meshes_conformally_without_cuts(kernel):
    """A plate carrying perpendicular stiffeners on BOTH caps (with aligned imprints on both ends)
    must mesh to 100% conformal pure hex without extra partition cuts via inner-edge seed pairing,
    bidirectional target-cap projection, and direct column pinning."""
    pytest.importorskip("gmsh")
    from ada.fem.hexpipe.conform.imprint import ImprintJob, run_imprint

    bk = kernel.backend

    def _box(dx, dy, dz, x0=0.0, y0=0.0, z0=0.0):
        m = np.eye(4)
        m[:3, 3] = [x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0]
        return bk.transform(bk.make_box(dx, dy, dz), m)

    # Main plate [0..0.6] x [0..0.2] x [0..0.04] with aligned imprints at x=[0.15, 0.18] and x=[0.40, 0.43]
    # created by one stiffener on top (z=[0.04, 0.16]) and one on bottom (z=[-0.12, 0.00]) plus thin ribs
    # on opposite sides so both caps carry matching inner edges and pre-meshed structured faces on opposite caps.
    plate_b = kernel.cells_to_brep([_box(0.60, 0.20, 0.04, 0.0, 0.0, 0.0)])
    stiff_top = kernel.cells_to_brep([_box(0.03, 0.20, 0.12, 0.15, 0.0, 0.04)])
    stiff_bot = kernel.cells_to_brep([_box(0.03, 0.20, 0.12, 0.40, 0.0, -0.12)])
    # Add matching opposite-cap imprints by also placing aligned stiffeners at both stations so both caps match
    stiff_bot_a = kernel.cells_to_brep([_box(0.03, 0.20, 0.12, 0.15, 0.0, -0.12)])
    stiff_top_b = kernel.cells_to_brep([_box(0.03, 0.20, 0.12, 0.40, 0.0, 0.04)])
    imp = run_imprint(
        ImprintJob(
            "plate",
            plate_b,
            [(1, "st_top", stiff_top), (2, "st_bot", stiff_bot), (3, "st_ba", stiff_bot_a), (4, "st_tb", stiff_top_b)],
            0,
            "imprint",
            0.0,
            1e-5,
        ),
        kernel,
    )
    bodies = {
        "plate": imp.cells,
        "st_top": stiff_top,
        "st_bot": stiff_bot,
        "st_ba": stiff_bot_a,
        "st_tb": stiff_top_b,
    }
    dirs = {
        "plate": (0.0, 0.0, 1.0),
        "st_top": (1.0, 0.0, 0.0),
        "st_bot": (1.0, 0.0, 0.0),
        "st_ba": (1.0, 0.0, 0.0),
        "st_tb": (1.0, 0.0, 0.0),
    }
    thick = {"plate": 0.04, "st_top": 0.03, "st_bot": 0.03, "st_ba": 0.03, "st_tb": 0.03}
    cfg = HexPipeConfig().replace(mesh={"element_size": 0.05, "min_layers": 2, "order": 1})
    hm = mesh_cells(bodies, kernel=kernel, cfg=cfg, dirs=dirs, thickness=thick)
    assert hm.meshed_fraction == pytest.approx(1.0)
    assert hm.stats["interface_mesh_check"]["faces_without_partner"] == 0
    assert hm.stats["conformity"]["crack_area"] == pytest.approx(0.0, abs=1e-6)
    assert hm.stats["elements"].get("hex8", 0) > 0
    assert hm.stats["elements"].get("tet4", 0) == 0


def test_storey_rejects_repeated_edge_slit_loop():
    """A stacked-side candidate loop that traverses the same virtual edge twice (degenerate slit)
    must be rejected by ``_storey``."""
    from types import SimpleNamespace

    from ada.fem.hexpipe.classify.topo_sweep import _storey

    vt = SimpleNamespace(
        ve_a=[0, 1, 2, 3],
        ve_b=[1, 2, 3, 0],
        rep=np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 0.0, 1.0], [0.0, 0.0, 1.0]]),
        tol=1e-3,
        start=lambda s: s[0],
        end=lambda s: (s[0] + 1) % 4,
    )
    # Loop traverses edge 1 twice in opposite directions
    slit_loop = [(0, 1), (1, 1), (1, -1), (2, 1), (3, 1)]
    labels = ["B", "R", "R", "T", "R"]
    assert _storey(vt, slit_loop, labels, {0: 2, 1: 2, 2: 2, 3: 2}, np.array([0.0, 0.0, 1.0]), 0.7) is None


def test_inner_segments_euclidean_no_half_integer_cliff():
    """Euclidean inner-segment matching must avoid half-integer quantization cliffs and match a
    collinear degree-2 split inner edge on one cap against an unsplit edge on the opposite cap."""
    from types import SimpleNamespace

    from ada.fem.hexpipe.classify.topo_sweep import _inner_segments

    # Place an inner seam right on a half-integer boundary of q = 3 * tol (3.63 / 0.0024 = 1512.5)
    # with tiny opposite-sign perturbation (+1e-7 vs -1e-7) and split the bottom inner edge in two.
    pts = np.array(
        [
            [3.6300001, 0.0, 0.0],  # 0: top inner start
            [3.6300001, 1.0, 0.0],  # 1: top inner end
            [3.6299999, 0.0, 0.0],  # 2: bot inner start
            [3.6299999, 0.5, 0.0],  # 3: bot inner midpoint (degree-2 collinear split)
            [3.6299999, 1.0, 0.0],  # 4: bot inner end
        ],
        dtype=float,
    )
    vt = SimpleNamespace(
        ve_a=[0, 2, 3],
        ve_b=[1, 3, 4],
        ve_curve=[None, None, None],
        rep=pts,
        tol=8e-4,
    )
    d = np.array([0.0, 0.0, 1.0])
    s_top = _inner_segments(vt, {0: 2}, (d, 0.0, 1.0), d)
    s_bot = _inner_segments(vt, {1: 2, 2: 2}, (d, 0.0, 1.0), d)
    assert len(s_top) == 1
    assert len(s_bot) == 1  # degree-2 collinear inner chain merged
    p1, q1 = s_top[0][0], s_top[0][1]
    p2, q2 = s_bot[0][0], s_bot[0][1]
    d_dir = max(float(np.linalg.norm(p1 - p2)), float(np.linalg.norm(q1 - q2)))
    d_rev = max(float(np.linalg.norm(p1 - q2)), float(np.linalg.norm(q1 - p2)))
    assert min(d_dir, d_rev) <= 3.0 * vt.tol


def test_plate_envelope_tapered_thickness_transition_meshes_cleanly(kernel):
    """Opposing plates of differing thickness (20 mm vs 30 mm) welded on opposite sides of a 30 mm
    through-plate must receive edge-to-edge tapered cuts with zero slivers and 100% pure hex."""
    from ada.fem.hexpipe.conform.imprint import ImprintJob, run_imprint
    from ada.fem.hexpipe.partition.rules.plate_envelope import apply_plate_envelope_cuts

    bk = kernel.backend

    def _box(dx, dy, dz, x0=0.0, y0=0.0, z0=0.0):
        m = np.eye(4)
        m[:3, 3] = [x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0]
        return bk.transform(bk.make_box(dx, dy, dz), m)

    # Through-plate Q: x in [0.0, 0.40], y in [0.0, 0.20], z in [0.0, 0.03] (30 mm)
    # Bottom plate P_lo: 20 mm thick centered at x = 0.20 -> x in [0.190, 0.210], z in [-0.12, 0.0]
    # Top plate P_hi:    30 mm thick centered at x = 0.20 -> x in [0.185, 0.215], z in [0.03, 0.15]
    bodies = {
        "through": kernel.cells_to_brep([_box(0.40, 0.20, 0.03, 0.0, 0.0, 0.0)]),
        "bot_thin": kernel.cells_to_brep([_box(0.020, 0.20, 0.12, 0.190, 0.0, -0.12)]),
        "top_thick": kernel.cells_to_brep([_box(0.030, 0.20, 0.12, 0.185, 0.0, 0.03)]),
    }
    dirs = {
        "through": (0.0, 0.0, 1.0),
        "bot_thin": (1.0, 0.0, 0.0),
        "top_thick": (1.0, 0.0, 0.0),
    }
    cfg = HexPipeConfig().replace(mesh={"element_size": 0.04, "min_layers": 2, "order": 1})
    out, changed, st = apply_plate_envelope_cuts(kernel, bodies, dirs, cfg)
    assert "through" in changed
    assert st["transition_cuts"] == 2
    assert len(kernel.cells_from_brep(out["through"])) == 3

    # Imprint and mesh all 3 bodies: expect 100% pure hex8 with 0 mismatched interfaces
    imp = run_imprint(
        ImprintJob(
            "through",
            out["through"],
            [(1, "bot_thin", out["bot_thin"]), (2, "top_thick", out["top_thick"])],
            0,
            "imprint",
            0.0,
            1e-5,
        ),
        kernel,
    )
    out["through"] = imp.cells
    hm = mesh_cells(
        out,
        kernel=kernel,
        cfg=cfg,
        dirs=dirs,
        thickness={"through": 0.03, "bot_thin": 0.02, "top_thick": 0.03},
    )
    assert hm.meshed_fraction == pytest.approx(1.0)
    assert hm.stats["interface_mesh_check"]["faces_without_partner"] == 0
    assert hm.stats["elements"].get("hex8", 0) > 0
    assert hm.stats["elements"].get("tet4", 0) == 0


def test_plate_envelope_layered_propagation_and_axial_collar(kernel):
    """Layered thin plates propagate envelope cuts across all stacked layers; thick beam/tube
    solids are sliced along the front/back planes of welded collar plates."""
    from ada.fem.hexpipe.partition.rules.plate_envelope import apply_plate_envelope_cuts

    bk = kernel.backend

    def _box(dx, dy, dz, x0=0.0, y0=0.0, z0=0.0):
        m = np.eye(4)
        m[:3, 3] = [x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0]
        return bk.transform(bk.make_box(dx, dy, dz), m)

    # 1. Three-layer thin plate (2.5 mm + 20 mm + 2.5 mm along Y) touched only on outer skins by stiffeners
    layered = kernel.cells_to_brep(
        [
            _box(0.40, 0.0025, 0.20, 0.0, 0.0000, 0.0),
            _box(0.40, 0.0200, 0.20, 0.0, 0.0025, 0.0),
            _box(0.40, 0.0025, 0.20, 0.0, 0.0225, 0.0),
        ]
    )
    stiff_bot = kernel.cells_to_brep([_box(0.02, 0.10, 0.20, 0.19, -0.10, 0.0)])
    stiff_top = kernel.cells_to_brep([_box(0.02, 0.10, 0.20, 0.19, 0.025, 0.0)])
    # 2. Thick beam solid (0.40 m tall along Y) touched on its side by a 25 mm collar plate
    beam = kernel.cells_to_brep([_box(0.10, 0.40, 0.10, 1.0, 0.0, 0.0)])
    collar = kernel.cells_to_brep([_box(0.20, 0.025, 0.10, 1.10, 0.15, 0.0)])

    bodies = {
        "layered": layered,
        "stiff_bot": stiff_bot,
        "stiff_top": stiff_top,
        "beam": beam,
        "collar": collar,
    }
    dirs = {
        "layered": (0.0, 1.0, 0.0),
        "stiff_bot": (1.0, 0.0, 0.0),
        "stiff_top": (1.0, 0.0, 0.0),
        "beam": (0.0, 1.0, 0.0),
        "collar": (0.0, 1.0, 0.0),
    }
    cfg = HexPipeConfig()
    out, changed, st = apply_plate_envelope_cuts(kernel, bodies, dirs, cfg)
    assert "layered" in changed
    # All 3 stacked layers split into 3 segments each = 9 aligned cells
    assert len(kernel.cells_from_brep(out["layered"])) == 9
    assert "beam" in changed
    assert st["collar_cuts"] == 2
    assert len(kernel.cells_from_brep(out["beam"])) == 3


def test_plate_envelope_transition_skips_inconsistent_side_interface(kernel):
    """A tapered thickness transition must be skipped when a continuing coplanar through-plate
    across a bounding side plate carries a flat (non-tapered) joint at the same station."""
    from ada.fem.hexpipe.partition.rules.plate_envelope import apply_plate_envelope_cuts

    bk = kernel.backend

    def _box(dx, dy, dz, x0=0.0, y0=0.0, z0=0.0):
        m = np.eye(4)
        m[:3, 3] = [x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0]
        return bk.transform(bk.make_box(dx, dy, dz), m)

    # Side plate S at y in [0.20, 0.24] separating Q1 (y in [0.0, 0.20]) and Q2 (y in [0.24, 0.44])
    # Q1 has 20 mm below & 30 mm above (tapered); Q2 has 30 mm below & 30 mm above (flat) -> inconsistent!
    bodies = {
        "side": kernel.cells_to_brep([_box(0.40, 0.04, 0.30, 0.0, 0.20, -0.12)]),
        "q1": kernel.cells_to_brep([_box(0.40, 0.20, 0.03, 0.0, 0.00, 0.0)]),
        "q2": kernel.cells_to_brep([_box(0.40, 0.20, 0.03, 0.0, 0.24, 0.0)]),
        "q1_bot": kernel.cells_to_brep([_box(0.020, 0.20, 0.12, 0.190, 0.00, -0.12)]),
        "q1_top": kernel.cells_to_brep([_box(0.030, 0.20, 0.12, 0.185, 0.00, 0.03)]),
        "q2_bot": kernel.cells_to_brep([_box(0.030, 0.20, 0.12, 0.185, 0.24, -0.12)]),
        "q2_top": kernel.cells_to_brep([_box(0.030, 0.20, 0.12, 0.185, 0.24, 0.03)]),
    }
    dirs = {
        "side": (0.0, 1.0, 0.0),
        "q1": (0.0, 0.0, 1.0),
        "q2": (0.0, 0.0, 1.0),
        "q1_bot": (1.0, 0.0, 0.0),
        "q1_top": (1.0, 0.0, 0.0),
        "q2_bot": (1.0, 0.0, 0.0),
        "q2_top": (1.0, 0.0, 0.0),
    }
    cfg = HexPipeConfig()
    out, changed, st = apply_plate_envelope_cuts(kernel, bodies, dirs, cfg)
    assert st["transition_cuts"] == 0
    # Flat-enclosing fallback aligns q1 with the wider 30 mm envelope (x in [0.185, 0.215])
    # rather than tapering across the flat continuing q2 joint.
    assert "q1" in changed
    q1_cells = kernel.cells_from_brep(out["q1"])
    assert len(q1_cells) == 3
    xs = sorted((round(float(bb[0]), 4), round(float(bb[3]), 4)) for bb in kernel.mass_props(q1_cells).bboxes)
    assert xs == [(0.0, 0.185), (0.185, 0.215), (0.215, 0.4)]


def test_solid_radial_cuts_accepts_straight_bspline_imprint(kernel, monkeypatch):
    """_solid_radial_cuts must recognize geometrically straight non-circular imprint edges
    (e.g. degree-1 BSplines emitted as kind='other' by boolean imprints) and still skip curved arcs."""
    from ada.fem.hexpipe.classify import topology as topo_mod
    from ada.fem.hexpipe.conform.imprint import _fuse
    from ada.fem.hexpipe.partition.rules.solid_levels import _solid_radial_cuts

    bk = kernel.backend

    def _box(dx, dy, dz, x0=0.0, y0=0.0, z0=0.0):
        m = np.eye(4)
        m[:3, 3] = [x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0]
        return bk.transform(bk.make_box(dx, dy, dz), m)

    # Prismatic block z in [0, 0.06] imprinted by orthogonal ribs on bottom (x=0.10) and top (y=0.10)
    # so both end caps have 2 faces that do not correspond.
    block = _box(0.20, 0.20, 0.06, 0.0, 0.0, 0.0)
    rib_bot = _box(0.10, 0.20, 0.04, 0.0, 0.0, -0.04)
    rib_top = _box(0.20, 0.10, 0.04, 0.0, 0.0, 0.06)
    sols, _ = _fuse(kernel, [block, rib_bot, rib_top], 0.0)
    mp = kernel.mass_props(sols)
    blk_s = next(s for s, c in zip(sols, mp.centroids) if 0.01 < float(c[2]) < 0.05)

    # Relabel all line edges in from_shapes as kind="other" (simulating degree-1 BSplines)
    orig_from_shapes = topo_mod.from_shapes

    def _as_bspline(*args, **kwargs):
        tp = orig_from_shapes(*args, **kwargs)
        for eo in tp.edges.values():
            if eo.kind == "line":
                eo.kind = "other"
        return tp

    monkeypatch.setattr(topo_mod, "from_shapes", _as_bspline)
    state = bk.partition_state([blk_s], 0.0)
    st: dict = {}
    rec: dict = {}
    cfg = HexPipeConfig().partition
    made = _solid_radial_cuts(kernel, state, "prism", np.array([0.0, 0.0, 1.0]), st, cfg, rec)
    assert made >= 1
    assert len(state.ids()) >= 2


def test_export_nonmanifold_partition_prefers_exact_glue(kernel, tmp_path):
    """export_nonmanifold_partition must try exact glue (tolerance=0.0) first and produce a valid,
    closed, glued non-manifold composite solid with shared internal faces."""
    from ada.fem.hexpipe.conform.imprint import _fuse
    from ada.fem.hexpipe.report.step import export_nonmanifold_partition

    bk = kernel.backend

    def _box(dx, dy, dz, x0=0.0, y0=0.0, z0=0.0):
        m = np.eye(4)
        m[:3, 3] = [x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0]
        return bk.transform(bk.make_box(dx, dy, dz), m)

    b1 = _box(0.20, 0.20, 0.04, 0.0, 0.0, 0.0)
    b2 = _box(0.20, 0.20, 0.04, 0.20, 0.0, 0.0)
    b3 = _box(0.04, 0.20, 0.16, 0.18, 0.0, 0.04)
    sols, _ = _fuse(kernel, [b1, b2, b3], 0.0)
    breps = {f"body_{i}": kernel.cells_to_brep([s]) for i, s in enumerate(sols)}
    res = export_nonmanifold_partition(
        kernel,
        breps,
        brep_path=tmp_path / "nm.brep",
        step_path=tmp_path / "nm.step",
    )
    assert res["ok"] is True
    assert res["glued"] is True
    assert res["valid"] is True
    assert res["all_cells_closed"] is True
    assert res["multi_faces"] == 0
    assert res["shared_internal_faces"] >= 3


def test_solid_levels_clusters_thin_skin_steps(kernel):
    """When two side-face levels lie within 2.5 mm of each other on a taller prismatic solid,
    solid_level_cuts clusters them and keeps the heavier level instead of slicing a thin skin."""
    from ada.fem.hexpipe.conform.imprint import _fuse
    from ada.fem.hexpipe.partition.rules.solid_levels import solid_level_cuts

    bk = kernel.backend

    def _box(dx, dy, dz, x0=0.0, y0=0.0, z0=0.0):
        m = np.eye(4)
        m[:3, 3] = [x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0]
        return bk.transform(bk.make_box(dx, dy, dz), m)

    # Cylinder along Z (z in [0, 0.40]) so Z is the unique prism axis:
    # wide 25 mm plate at z in [0.1875, 0.2125], narrow 20 mm tab at z in [0.19, 0.21].
    from ada.geom.booleans import BoolOpEnum

    cyl = bk.make_cylinder(0.15, 0.40)
    wide = bk.boolean(BoolOpEnum.DIFFERENCE, _box(0.20, 0.28, 0.025, 0.10, -0.14, 0.1875), cyl)
    narrow = bk.boolean(BoolOpEnum.DIFFERENCE, _box(0.20, 0.06, 0.020, -0.30, -0.03, 0.1900), cyl)
    sols, _ = _fuse(kernel, [cyl, wide, narrow], 0.0)
    mp = kernel.mass_props(sols)
    cyl_s = next(s for s, c in zip(sols, mp.centroids) if abs(float(c[0])) < 0.05)

    state = bk.partition_state([cyl_s], 0.0)
    st: dict = {}
    solid_level_cuts(kernel, state, "cyl", st, HexPipeConfig().partition)
    # Must cut only at 0.1875 and 0.2125 (3 layers), NOT 0.19/0.21 (no 2.5 mm skins)
    assert len(state.ids()) == 3
    for cid in state.ids():
        bb = state.bbox(cid)
        assert (bb[5] - bb[2]) > 0.020


def test_merge_wafer_cells_fuses_razor_thin_grazing_wafer(kernel):
    """merge_wafer_cells merges a < 1 mm razor-thin grazing wafer back into its face-adjacent
    same-body neighbour when the unified cell is valid and sweepable."""
    from ada.fem.hexpipe.conform.slivers import merge_wafer_cells

    bk = kernel.backend

    def _box(dx, dy, dz, x0=0.0, y0=0.0, z0=0.0):
        m = np.eye(4)
        m[:3, 3] = [x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0]
        return bk.transform(bk.make_box(dx, dy, dz), m)

    # Split a plate into a 400 mm main cell + a 0.4 mm grazing wafer sharing a topological YZ face
    plate = _box(0.4004, 0.04, 0.30, 0.0, 0.0, 0.0)
    state = bk.partition_state([plate], 0.0)
    sr = state.split_plane(state.ids()[0], [0.40, 0.02, 0.15], [1.0, 0.0, 0.0], False, 0.0)
    assert sr.ok and len(state.ids()) == 2
    st: dict = {}
    merged = merge_wafer_cells(kernel, state, "plate", (0.0, 1.0, 0.0), HexPipeConfig(), st)
    assert merged == 1
    assert len(state.ids()) == 1
    assert state.volume(state.ids()[0]) == pytest.approx(0.4004 * 0.04 * 0.30, rel=1e-6)


def test_mild_bevel_end_does_not_create_capless_wedge(kernel):
    """A plate trimmed at a mild 10-degree bevel on one end must remain a single sweepable cell
    and never be sliced into a capless wedge along its thickness direction."""
    from ada.fem.hexpipe.partition.plate_job import PlateJob, run_plate_job
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    m = np.eye(4)
    m[:3, 3] = [0.25, 0.015, 0.15]
    plate = bk.transform(bk.make_box(0.50, 0.03, 0.30), m)
    # Trim the +X end at a 10-degree bevel (within SIDE_TILT_DEG=25 deg)
    ang = np.radians(10.0)
    n_bev = np.array([np.cos(ang), np.sin(ang), 0.0])
    hs = bk.make_halfspace([0.48, 0.015, 0.15], (-n_bev).tolist(), False)
    beveled = bk.boolean(BoolOpEnum.INTERSECTION, plate, hs)
    beveled = (bk.solids(beveled) or [beveled])[0]

    res = run_plate_job(
        PlateJob("bevel_plate", [bk.serialize(beveled)], sweep_dir=(0.0, 1.0, 0.0)),
        kernel,
        HexPipeConfig(),
    )
    assert len(res.cells) == 1


def test_plate_envelope_beam_perp_cuts_thick_extruded_solid(kernel):
    """A thick extruded solid without an explicit sweep_dir is partitioned cleanly along the
    front/back planes of a coplanar pair of perpendicular thin stiffeners landing on its
    planar side face when the local wall cross-section is thin."""
    from ada.fem.hexpipe.partition.rules.plate_envelope import apply_plate_envelope_cuts

    bk = kernel.backend

    def _box(dx, dy, dz, x0=0.0, y0=0.0, z0=0.0):
        m = np.eye(4)
        m[:3, 3] = [x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0]
        return bk.transform(bk.make_box(dx, dy, dz), m)

    # Thick extruded wall along Y (span 0.42 m, wall thickness 0.04 m in Z, length 0.50 m in X)
    extruded = _box(0.50, 0.42, 0.04, 0.0, 0.0, 0.0)
    # Coplanar pair of 20 mm stiffeners in X sitting on z = 0.04, flanking a 25 mm central gap
    stiff_l = _box(0.02, 0.1975, 0.20, 0.24, 0.0, 0.04)
    stiff_r = _box(0.02, 0.1975, 0.20, 0.24, 0.2225, 0.04)

    bodies = {
        "extruded": kernel.cells_to_brep([extruded]),
        "stiff_l": kernel.cells_to_brep([stiff_l]),
        "stiff_r": kernel.cells_to_brep([stiff_r]),
    }
    dirs = {
        "extruded": None,
        "stiff_l": (1.0, 0.0, 0.0),
        "stiff_r": (1.0, 0.0, 0.0),
    }

    # (off by default: the sweep and mesher loops cut only the cells that need it)
    out0, changed0, _ = apply_plate_envelope_cuts(kernel, bodies, dirs, HexPipeConfig())
    assert "extruded" not in changed0 and len(kernel.cells_from_brep(out0["extruded"])) == 1
    cfg = HexPipeConfig().replace(partition={"plate_envelope_beam_perp": True})
    out, changed, st = apply_plate_envelope_cuts(kernel, bodies, dirs, cfg)
    assert "extruded" in changed
    cells = kernel.cells_from_brep(out["extruded"])
    assert len(cells) == 3
    xs = sorted((round(float(bb[0]), 4), round(float(bb[3]), 4)) for bb in kernel.mass_props(cells).bboxes)
    assert xs == [(0.0, 0.24), (0.24, 0.26), (0.26, 0.50)]


def test_converging_bridge_meshes_conformally_across_sym_pockets(kernel):
    """Two opposing many-to-one cells feeding opposite caps of a 1-to-1 bridge cell must
    serialize into one directional chain with synchronized inner-seam seeds and harmonic
    target->source projection so all cells mesh conformally without cap collisions."""
    from ada.fem.hexpipe.conform.imprint import _fuse
    from ada.fem.hexpipe.mesh.mesher import mesh_cells

    bk = kernel.backend

    def _box(dx, dy, dz, x0=0.0, y0=0.0, z0=0.0):
        m = np.eye(4)
        m[:3, 3] = [x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0]
        return bk.transform(bk.make_box(dx, dy, dz), m)

    # Outer tabs create matching 2-face imprint seams on y=0.0 and y=0.25 so c_lo (y=0..0.10)
    # and c_hi (y=0.15..0.25) both converge inward as 2-to-1 sweeps onto bridge c_mid (y=0.10..0.15).
    tab_lo = _box(0.20, 0.08, 0.25, 0.0, -0.08, 0.0)
    c_lo = _box(0.40, 0.10, 0.25, 0.0, 0.00, 0.0)
    c_mid = _box(0.40, 0.05, 0.25, 0.0, 0.10, 0.0)
    c_hi = _box(0.40, 0.10, 0.25, 0.0, 0.15, 0.0)
    tab_hi = _box(0.20, 0.08, 0.25, 0.0, 0.25, 0.0)

    sols, _ = _fuse(kernel, [tab_lo, c_lo, c_mid, c_hi, tab_hi], 0.0)
    assert len(sols) == 5

    bodies = {"stack": kernel.cells_to_brep(sols)}
    dirs = {"stack": (0.0, 1.0, 0.0)}
    cfg = HexPipeConfig().replace(mesh={"element_size": 0.05})
    hm = mesh_cells(bodies, kernel, cfg, dirs=dirs)
    mrep = hm.report()
    assert mrep.meshed_fraction == pytest.approx(1.0, abs=1e-6)
    assert len(mrep.refusals) == 0


def test_blocked_target_transition_bar_meshes_conformally(kernel):
    """A 30mm-over-20mm thickness transition next to a continuous 30mm through-plate across a
    40mm wall plate must cut flat along the wider envelope, preserve the 5mm overhang strip
    without pinching, re-align the blocked transition bar along the junction axis, and mesh
    100% conformally with pure hex/wedge elements."""
    from ada.fem.hexpipe.mesh.mesher import mesh_cells
    from ada.fem.hexpipe.partition.rules.plate_envelope import apply_plate_envelope_cuts
    from ada.fem.hexpipe.partition.scheduler import partition

    bk = kernel.backend

    def _box(dx, dy, dz, x0=0.0, y0=0.0, z0=0.0):
        m = np.eye(4)
        m[:3, 3] = [x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0]
        return bk.transform(bk.make_box(dx, dy, dz), m)

    bodies = {
        "wall": kernel.cells_to_brep([_box(0.40, 0.04, 0.43, 0.0, 0.20, 0.0)]),
        "shelf_in": kernel.cells_to_brep([_box(0.40, 0.20, 0.03, 0.0, 0.00, 0.20)]),
        "shelf_out": kernel.cells_to_brep([_box(0.40, 0.30, 0.03, 0.0, 0.24, 0.20)]),
        "web_in_bot": kernel.cells_to_brep([_box(0.030, 0.20, 0.20, 0.185, 0.00, 0.0)]),
        "web_in_top": kernel.cells_to_brep([_box(0.030, 0.20, 0.20, 0.185, 0.00, 0.23)]),
        "web_out_bot": kernel.cells_to_brep([_box(0.020, 0.20, 0.20, 0.190, 0.24, 0.0)]),
        "web_out_top": kernel.cells_to_brep([_box(0.030, 0.30, 0.20, 0.185, 0.24, 0.23)]),
    }
    dirs = {
        "wall": (0.0, 1.0, 0.0),
        "shelf_in": (0.0, 0.0, 1.0),
        "shelf_out": (0.0, 0.0, 1.0),
        "web_in_bot": (1.0, 0.0, 0.0),
        "web_in_top": (1.0, 0.0, 0.0),
        "web_out_bot": (1.0, 0.0, 0.0),
        "web_out_top": (1.0, 0.0, 0.0),
    }
    thickness = {
        "wall": 0.04,
        "shelf_in": 0.03,
        "shelf_out": 0.03,
        "web_in_bot": 0.03,
        "web_in_top": 0.03,
        "web_out_bot": 0.02,
        "web_out_top": 0.03,
    }
    cfg = HexPipeConfig().replace(mesh={"element_size": 0.05}, partition={"procs": 1})
    env_bodies, changed, _st = apply_plate_envelope_cuts(kernel, bodies, dirs, cfg)
    assert "shelf_out" in changed
    part = partition(env_bodies, kernel=kernel, cfg=cfg, dirs=dirs, procs=1)
    hm = mesh_cells(part.cells, kernel=kernel, cfg=cfg, dirs=dirs, thickness=thickness, final_fallback=True)
    mrep = hm.report()
    assert mrep.meshed_fraction == pytest.approx(1.0, abs=1e-6)
    assert len(mrep.refusals) == 0


def test_stacked_side_accepts_thin_overhang_storey(kernel):
    """A 25mm plate meeting a 20mm perpendicular plate creates two 2.5mm overhang storeys on its
    stacked side face; the classifier must accept those storeys (above 2.5 * vt.tol) and mesh
    100% along the plate normal."""
    from ada.fem.hexpipe.conform.imprint import _fuse
    from ada.fem.hexpipe.mesh.mesher import mesh_cells

    bk = kernel.backend

    def _box(dx, dy, dz, x0=0.0, y0=0.0, z0=0.0):
        m = np.eye(4)
        m[:3, 3] = [x0 + dx / 2.0, y0 + dy / 2.0, z0 + dz / 2.0]
        return bk.transform(bk.make_box(dx, dy, dz), m)

    wide = _box(0.03, 0.025, 0.20, 0.0, 0.0, 0.0)
    narrow = _box(0.15, 0.020, 0.20, 0.03, 0.0025, 0.0)
    sols, _ = _fuse(kernel, [wide, narrow], 0.0)
    assert len(sols) == 2
    mp = kernel.mass_props(sols)
    i_wide = int(np.argmin(mp.centroids[:, 0]))
    i_nar = 1 - i_wide
    bodies = {
        "wide": kernel.cells_to_brep([sols[i_wide]]),
        "narrow": kernel.cells_to_brep([sols[i_nar]]),
    }
    dirs = {"wide": (0.0, 1.0, 0.0), "narrow": (0.0, 1.0, 0.0)}
    thickness = {"wide": 0.025, "narrow": 0.020}
    cfg = HexPipeConfig().replace(mesh={"element_size": 0.05})
    hm = mesh_cells(bodies, kernel, cfg, dirs=dirs, thickness=thickness, final_fallback=True)
    mrep = hm.report()
    assert mrep.meshed_fraction == pytest.approx(1.0, abs=1e-6)
    assert len(mrep.refusals) == 0


def test_min_weight_bijection_solves_anisotropic_grid():
    """Optimal bipartite matching must recover the exact 1-to-1 bijection on an anisotropic
    grid where greedy nearest-neighbour matching strands a corner node."""
    from ada.fem.hexpipe.mesh.sweep_mesher import _min_weight_bijection

    # 2 x 6 grid (dx=8 mm, dz=28 mm) shifted by +12 mm in Z and -2 mm in X:
    # greedy matching along X can cross-pair adjacent columns, while Hungarian recovers exact 1-to-1.
    xs = [0.0, 0.008]
    zs = [0.028 * i for i in range(6)]
    src = np.array([[x, 0.0, z] for x in xs for z in zs], float)
    tgt = src + np.array([-0.002, 0.0, 0.012])
    D = np.linalg.norm(src[:, None, :] - tgt[None, :, :], axis=2)
    matching = _min_weight_bijection(D)
    assert len(matching) == len(src)
    assert sorted(matching) == [(i, i) for i in range(len(src))]


def test_fallback_direction_prefers_coplanar_one_to_one_prism(kernel):
    """When a cell's nominal plate normal fails due to a bevel kink, fallback direction search
    must prefer a 1-to-1 coplanar extrusion direction over a many-to-one non-coplanar direction."""
    from ada.fem.hexpipe.conform.imprint import _fuse
    from ada.fem.hexpipe.mesh.mesher import mesh_cells
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    # Build a 5-sided bevelled pentagon prism extruded along Y (y in [0, 0.25]) by clipping two
    # oblique corners of a box, then imprint y=0 and y=0.25 at x=0.02 so Y has 2 coplanar faces
    # on bottom and 2 on top (1-to-1), while Z has 2 non-coplanar faces -> 1 face (many-to-one).
    m0 = np.eye(4)
    m0[:3, 3] = [0.02, 0.125, 0.035]
    box = bk.transform(bk.make_box(0.04, 0.25, 0.07), m0)
    hs1 = bk.make_halfspace([0.02, 0.125, 0.06], [-0.70710678, 0.0, -0.70710678], False)
    hs2 = bk.make_halfspace([0.02, 0.125, 0.06], [0.70710678, 0.0, -0.70710678], False)
    blk = bk.boolean(BoolOpEnum.INTERSECTION, box, hs1)
    blk = bk.boolean(BoolOpEnum.INTERSECTION, (bk.solids(blk) or [blk])[0], hs2)
    blk = (bk.solids(blk) or [blk])[0]

    m1 = np.eye(4)
    m1[:3, 3] = [0.01, -0.02, 0.035]
    tab1 = bk.transform(bk.make_box(0.02, 0.04, 0.07), m1)
    m2 = np.eye(4)
    m2[:3, 3] = [0.01, 0.27, 0.035]
    tab2 = bk.transform(bk.make_box(0.02, 0.04, 0.07), m2)
    sols, _ = _fuse(kernel, [blk, tab1, tab2], 0.0)
    mp = kernel.mass_props(sols)
    i_blk = next(i for i, c in enumerate(mp.centroids) if 0.05 < float(c[1]) < 0.20)
    bodies = {"blk": kernel.cells_to_brep([sols[i_blk]])}
    # Give a nominal normal along X (which hits a bevel kink) so fallback must choose Y.
    dirs = {"blk": (1.0, 0.0, 0.0)}
    cfg = HexPipeConfig().replace(mesh={"element_size": 0.05})
    hm = mesh_cells(bodies, kernel, cfg, dirs=dirs, final_fallback=True)
    mrep = hm.report()
    assert mrep.meshed_fraction == pytest.approx(1.0, abs=1e-6)
    assert len(mrep.refusals) == 0
    assert abs(hm.cells[0].sweep_dir[1]) > 0.99
