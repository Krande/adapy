"""hexpipe.mesh: the morphing sweep mesher on synthetic plates."""

from __future__ import annotations

import pathlib

import numpy as np
import pytest

from ada.cad import available_backends
from ada.fem.hexpipe.config import HexPipeConfig, MeshConfig
from ada.fem.hexpipe.geom.facade import Kernel
from ada.fem.hexpipe.mesh import (
    ALGORITHM_FIELD,
    ALGORITHMS,
    REFUSAL_CLASSES,
    mesh_cells,
)
from ada.fem.hexpipe.mesh.mesher import interface_check
from ada.fem.hexpipe.mesh.quality import boundary_faces, skin_area

pytest.importorskip("gmsh")

MESH = pathlib.Path(__import__("ada.fem.hexpipe.mesh", fromlist=["x"]).__file__).parent
Z = {"plate": (0.0, 0.0, 1.0)}
T = {"plate": 0.02}


def _backends():
    return [b.value for b in available_backends() if b.value != "solidcore"]


@pytest.fixture(params=_backends() or [pytest.param(None, marks=pytest.mark.skip("no CAD backend"))])
def kernel(request):
    k = Kernel(request.param)
    try:  # (an older backend build lacks the topology verbs)
        k.backend.edge_infos(k.backend.make_box(1, 1, 1))
    except NotImplementedError as exc:
        pytest.skip(f"{request.param}: {str(exc)[:80]}")
    return k


def _box(bk, dx, dy, dz, at=(0.0, 0.0, 0.0)):
    m = np.eye(4)
    m[:3, 3] = [at[0] + dx / 2, at[1] + dy / 2, at[2] + dz / 2]
    return bk.transform(bk.make_box(dx, dy, dz), m)


def _algorithms(m):
    return [r[ALGORITHM_FIELD] for r in m.records]


def _per_cell(m):
    """{rounded cell centroid: elements}."""
    out = {}
    for _, (_ids, _conn, cid) in m.blocks.items():
        for c, n in zip(*np.unique(cid, return_counts=True)):
            key = tuple(np.round(m.cells[int(c)].centroid, 6))
            out[key] = out.get(key, 0) + int(n)
    return out


def test_box_is_meshed(kernel):
    bk = kernel.backend
    m = mesh_cells({"plate": [_box(bk, 0.4, 0.2, 0.02)]}, kernel, dirs=Z, thickness=T)
    assert m.meshed_fraction == pytest.approx(1.0)
    assert set(m.stats["elements"]) == {"hex20"} and m.stats["elements"]["hex20"] > 0
    assert _algorithms(m) == [ALGORITHMS["sweep"]]
    assert m.stats["conformity"]["crack_area"] == pytest.approx(0.0, abs=1e-6)
    rep = m.report()
    assert [c.outcome for c in rep.cells] == ["meshed"] and not rep.refusals


def test_linear_order(kernel):
    cfg = HexPipeConfig().replace(mesh={"order": 1})
    m = mesh_cells({"plate": [_box(kernel.backend, 0.2, 0.1, 0.02)]}, kernel, cfg, dirs=Z, thickness=T)
    assert set(m.stats["elements"]) == {"hex8"}


def test_two_cells_conformal_and_independent_of_cell_order(kernel):
    """Two boxes side by side mesh node for node; the mesh does not depend on which body comes
    first (the free caps are meshed from a canonical input)."""
    bk = kernel.backend
    a, b = _box(bk, 0.3, 0.2, 0.02), _box(bk, 0.25, 0.2, 0.02, at=(0.3, 0.0, 0.0))
    dirs = {"a": Z["plate"], "b": Z["plate"]}
    th = {"a": 0.02, "b": 0.02}
    m1 = mesh_cells({"a": [a], "b": [b]}, kernel, dirs=dirs, thickness=th)
    m2 = mesh_cells({"a": [b], "b": [a]}, kernel, dirs=dirs, thickness=th)
    assert m1.meshed_fraction == pytest.approx(1.0)
    assert m1.stats["interface_mesh_check"]["faces_without_partner"] == 0
    assert m1.stats["conformity"]["crack_area"] == pytest.approx(0.0, abs=1e-6)
    assert _per_cell(m1) == _per_cell(m2)


def test_uncut_step_is_refused_with_refine_proposals(kernel):
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    s = bk.unify_coplanar_faces(
        bk.boolean(BoolOpEnum.UNION, _box(bk, 0.4, 0.2, 0.02), _box(bk, 0.2, 0.2, 0.04, at=(0.4, 0.0, 0.0)))
    )
    m = mesh_cells({"plate": [s]}, kernel, dirs=Z, thickness=T)
    assert m.meshed_fraction == 0.0
    refused = [a for a in _algorithms(m) if a.startswith(ALGORITHMS["refused"] + ".")]
    assert refused and all(a.rsplit(".", 1)[1] in REFUSAL_CLASSES for a in refused)
    rep = m.report()
    assert rep.refusals and rep.refusals[0].outcome.startswith("refused:")
    refine = [a for a in _algorithms(m) if a.startswith(ALGORITHMS["refine"] + ".")]
    assert refine and len(rep.refine_proposals) == len(m.stats["refine_cuts"]) > 0


def test_cell_without_direction_is_refused(kernel):
    m = mesh_cells({"plate": [_box(kernel.backend, 0.2, 0.2, 0.2)]}, kernel, dirs={"plate": None})
    assert m.meshed_fraction == 0.0
    assert f"{ALGORITHMS['refused']}.no_direction" in _algorithms(m)


def _hex_blocks(shift: float):
    """Two unit hexes side by side; the right one's nodes are its own (a crack) and moved by
    ``shift`` along y (0: coincident, node-for-node at the same places)."""
    x = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float)
    pos = np.vstack([np.zeros(3), x, x + [1.0, shift, 0.0]])
    conn = np.array([np.arange(1, 9), np.arange(9, 17)])
    return {"hex8": (np.arange(2), conn, np.array([0, 1]))}, pos


def _inside_box(lo, hi):
    return lambda P: np.all((P >= lo - 1e-12) & (P <= hi + 1e-12), axis=1)


def test_interface_check_geometric_finds_the_crack():
    blocks, pos = _hex_blocks(0.0)
    meshed = {0: (np.zeros(3), np.ones(3)), 1: (np.array([1.0, 0, 0]), np.array([2.0, 1, 1]))}
    inside = {i: _inside_box(*meshed[i]) for i in meshed}
    bad, st = interface_check(blocks, pos, meshed, lambda i: inside[i], 1e-4)
    assert bad == {(0, 1): 2} and st["faces_without_partner"] == 2  # (each cell's face at x = 1)
    # shared_face: the cells share no face in the topology (not glued): not checked
    bad, st = interface_check(blocks, pos, meshed, None, 1e-4, "shared_face", on_of=None, shared_pairs={})
    assert bad == {} and st["shared_faces"] == 0


def test_interface_check_shared_face_on_a_glued_pair():
    blocks, pos = _hex_blocks(0.0)
    meshed = {0: (np.zeros(3), np.ones(3)), 1: (np.array([1.0, 0, 0]), np.array([2.0, 1, 1]))}

    def on_of(i):
        lo, hi = meshed[i]
        return lambda P: np.any(np.isclose(P, lo) | np.isclose(P, hi), axis=1) & _inside_box(lo, hi)(P)

    bad, st = interface_check(blocks, pos, meshed, None, 1e-4, "shared_face", on_of=on_of, shared_pairs={(0, 1): 1})
    assert bad == {(0, 1): 2} and st["cell_pairs"] == 1

    # a classifier that also answers ON off the shared face (OCCT does, for a point in the plane of a face
    # but outside it): the faces on the shared face itself decide
    def loose(i):
        return lambda P: np.ones(len(P), bool)

    for on_shared, want in (
        (lambda pair: lambda P: np.isclose(P[:, 0], 1.0), {(0, 1): 2}),  # the face x = 1 the two share
        (lambda pair: lambda P: np.isclose(P[:, 1], 5.0), {}),  # a shared face elsewhere: nothing on it
    ):
        bad, _ = interface_check(
            blocks, pos, meshed, None, 1e-4, "shared_face", on_of=loose, shared_pairs={(0, 1): 1}, on_shared=on_shared
        )
        assert bad == want


def test_on_faces_tests_the_shared_face_not_its_plane():
    from ada.fem.hexpipe.classify.topology import CellTopology, TopoEdge, TopoFace
    from ada.fem.hexpipe.mesh.mesher import _on_faces

    sq = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
    edges = {
        i: TopoEdge(i, [i, (i + 1) % 4], 0.5 * (np.add(sq[i], sq[(i + 1) % 4])), np.array(sq[i], float), None)
        for i in range(4)
    }
    face = TopoFace(0, list(edges), "plane", np.array([0.0, 0.0, 1.0]), centroid=np.array([0.5, 0.5, 0.0]))
    topo = CellTopology({i: np.array(p, float) for i, p in enumerate(sq)}, edges, {0: face}, {})
    test = _on_faces(topo, [0], 1e-4)
    P = np.array([[0.5, 0.5, 0.0], [0.5, 0.5, 1e-3], [3.0, 0.5, 0.0]])
    assert test(P).tolist() == [True, False, False]  # on it | off its plane | in its plane, off the face


def test_skin():
    blocks, pos = _hex_blocks(0.0)
    faces = boundary_faces(blocks)
    assert len(faces) == 12  # (two separate hexes: all their faces)
    assert skin_area(faces, pos) == pytest.approx(12.0)
    shared = {
        "hex8": (np.arange(2), np.array([[1, 2, 3, 4, 5, 6, 7, 8], [2, 9, 10, 3, 6, 11, 12, 7]]), np.array([0, 1]))
    }
    assert len(boundary_faces(shared)) == 10


def test_interface_check_is_a_typed_choice():
    assert MeshConfig().interface_check == "geometric"
    assert HexPipeConfig().replace(mesh={"interface_check": "shared_face"}).mesh.interface_check == "shared_face"
    with pytest.raises(ValueError):
        MeshConfig(interface_check="nodes")


def test_gmsh_only_in_the_session_module_and_no_kernel():
    """The mesher imports gmsh in gmsh_session.py only; geometry goes through the facade."""
    for py in MESH.rglob("*.py"):
        for line in py.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s.startswith(("import ", "from ")):
                continue
            words = s.replace(",", " ").split()
            if py.name != "gmsh_session.py":
                assert "gmsh" not in words and not any(w.startswith("gmsh.") for w in words), (py.name, s)
            assert not any(w == k or w.startswith(k + ".") for w in words for k in ("OCC", "adacpp")), (py.name, s)


def test_cusp_tip_curved_flank_single_span_and_eparam_propagation(kernel):
    """A tangent-cusp tip cell keeps its curved flank single-span so the tip wedge stays above
    the sharp-corner quality floor, and 1:1 side faces propagate non-uniform eparam cleanly."""
    from ada.fem.hexpipe.config import HexPipeConfig
    from ada.fem.hexpipe.mesh.mesher import mesh_cells
    from ada.fem.hexpipe.mesh.quality import _EDGES, _pos, scaled_jacobian
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    # Build a synthetic cusp-tip prism (R=0.40 m fillet cut at gap=10 mm, L~89 mm, t=40 mm)
    L = float(np.sqrt(2.0 * 0.4 * 0.010))
    box = bk.transform(
        bk.make_box(0.02, L, 0.04),
        np.array([[1, 0, 0, 0.01], [0, 1, 0, 0.5 * L], [0, 0, 1, 0.02]], float),
    )
    cyl = bk.transform(
        bk.make_cylinder(0.4, 0.2),
        np.array([[1, 0, 0, 0.4], [0, 1, 0, 0.0], [0, 0, 1, -0.08], [0, 0, 0, 1]], float),
    )
    cusp = bk.boolean(BoolOpEnum.DIFFERENCE, box, cyl)
    cfg = HexPipeConfig().replace(mesh={"element_size": 0.05, "min_layers": 2, "refine_cuts": False})
    m = mesh_cells({"cusp": kernel.cells_to_brep([cusp])}, kernel=kernel, cfg=cfg, dirs={"cusp": (0.0, 0.0, 1.0)})
    assert m.meshed_fraction == pytest.approx(1.0)
    pos = _pos(m.node_ids, m.nodes)
    sjs = []
    for etype, (_eids, conn, _cids) in m.blocks.items():
        topo = next((t for t in _EDGES if etype.startswith(t)), None)
        if topo and len(conn):
            sjs.append(scaled_jacobian(topo, pos[np.asarray(conn, dtype=np.int64)]))
    assert sjs and float(np.concatenate(sjs).min()) > 0.095


def test_curved_edge_takes_the_seed_breakpoints_of_the_chain_across(kernel):
    """A curved strip in two storeys, the upper one cut in two: the arcs of the lower storey's free cap
    are single edges facing two arcs each across a side face. Their nodes sit under the upper arcs'
    nodes (the cut is not at an equal step), so the columns of the lower storey run along the sweep."""
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    r_in, r_out, h = 0.30, 0.33, 0.06

    ring = bk.boolean(BoolOpEnum.DIFFERENCE, bk.make_cylinder(r_out, 2 * h), bk.make_cylinder(r_in, 2 * h))

    lower = bk.boolean(BoolOpEnum.INTERSECTION, ring, _box(bk, 0.4, 0.4, h))
    left = bk.boolean(BoolOpEnum.INTERSECTION, ring, _box(bk, 0.12, 0.4, h, at=(0.0, 0.0, h)))
    right = bk.boolean(BoolOpEnum.INTERSECTION, ring, _box(bk, 0.28, 0.4, h, at=(0.12, 0.0, h)))
    cells = list(bk.fragment([bk.solids(x)[0] for x in (lower, left, right)], 0.0).pieces)
    assert len(cells) == 3
    cfg = HexPipeConfig().replace(mesh={"element_size": 0.05, "order": 1, "refine_cuts": False})
    m = mesh_cells({"s": kernel.cells_to_brep(cells)}, kernel=kernel, cfg=cfg, dirs={"s": (0.0, 0.0, 1.0)})
    assert m.meshed_fraction == pytest.approx(1.0)
    X = np.asarray(m.nodes)
    for r in (r_in, r_out):
        on = np.abs(np.hypot(X[:, 0], X[:, 1]) - r) < 1e-5
        at = []
        for z in (0.0, h):
            P = X[on & (np.abs(X[:, 2] - z) < 1e-7)]
            at.append(np.sort(np.arctan2(P[:, 1], P[:, 0])))
        assert len(at[0]) == len(at[1]) > 4
        assert np.allclose(at[0], at[1], atol=1e-6)
        cut = float(np.arccos(0.12 / r))  # (where the upper storey is cut: no equal step of the lower arc)
        assert np.min(np.abs(np.linspace(0.0, np.pi / 2, len(at[0])) - cut)) > 1e-3
        assert np.min(np.abs(at[0] - cut)) < 1e-6


def test_nodes_face_each_other_across_a_cusp_of_a_cap(kernel):
    """A cap with a corner of four degrees: a sliver. One of its two sides has a vertex 115 mm from
    the corner (two cells meet there on the other side of it), where the sliver is 8 mm wide; the
    other side gets a node across from that vertex instead of one at an equal step."""
    bk = kernel.backend
    h, x_v = 0.05, 0.115

    def prism(pts):
        return bk.extrude(bk.polygon_face([(x, y, 0.0) for x, y in pts]), (0.0, 0.0, h))

    p = (x_v, 0.07 * x_v)
    tip = prism([(0.0, 0.0), (0.3, 0.0), (0.3, 0.021)])
    n1 = prism([(0.0, 0.0), p, (x_v, 0.05), (0.0, 0.05)])
    n2 = prism([p, (0.3, 0.021), (0.3, 0.05), (x_v, 0.05)])
    cells = list(bk.fragment([bk.solids(x)[0] for x in (tip, n1, n2)], 0.0).pieces)
    assert len(cells) == 3
    xs = {}
    for w in (0.0, 0.3):
        cfg = HexPipeConfig().replace(
            mesh={
                "element_size": 0.05,
                "order": 1,
                "refine_cuts": False,
                "cusp_align": w,
                "min_scaled_jacobian": 0.0,  # (the corner itself is as sharp as it is)
            }
        )
        m = mesh_cells({"s": kernel.cells_to_brep(cells)}, kernel=kernel, cfg=cfg, dirs={"s": (0.0, 0.0, 1.0)})
        assert m.meshed_fraction == pytest.approx(1.0)
        X = np.asarray(m.nodes)
        xs[w] = np.sort(X[(np.abs(X[:, 1]) < 1e-9) & (np.abs(X[:, 2]) < 1e-9), 0])
    assert len(xs[0.0]) == len(xs[0.3])  # (the seed counts are as they were)
    assert np.min(np.abs(xs[0.0] - x_v)) > 0.01
    assert np.min(np.abs(xs[0.3] - x_v)) < 1e-4


def test_short_nearly_straight_curved_stub_collapses(kernel):
    """classify_rounds collapses a tiny nearly-straight curved cap edge stub (< short_rel * size
    with negligible sagitta) just like a straight short edge."""
    from ada.fem.hexpipe.classify.topo_sweep import classify_rounds
    from ada.fem.hexpipe.classify.topology import from_shapes
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    # Box grazed at its corner by an R=0.05 m cylinder at depth 2 mm leaving a ~4 mm nearly-straight curved stub
    r_cyl = 0.05
    depth = 0.002
    off = (r_cyl - depth) / np.sqrt(2.0)
    box = bk.transform(
        bk.make_box(0.4, 0.4, 0.04), np.array([[1, 0, 0, 0.2], [0, 1, 0, 0.2], [0, 0, 1, 0.02], [0, 0, 0, 1]], float)
    )
    cyl = bk.transform(
        bk.make_cylinder(r_cyl, 0.2),
        np.array([[1, 0, 0, 0.4 + off], [0, 1, 0, 0.4 + off], [0, 0, 1, -0.08], [0, 0, 0, 1]], float),
    )
    solid = bk.boolean(BoolOpEnum.DIFFERENCE, box, cyl)
    topo = from_shapes(kernel, [solid], [0])
    vt, tps, why_not, _, _ = classify_rounds(
        topo,
        {0: (np.array([0.0, 0.0, 1.0]), 0, None)},
        [0],
        1e-4,
        0.05,
        0.05,
        2,
        3.0,
        0.1,
        (),
        on_segment_batch_fn=kernel.vt_on_segment_batch,
    )
    assert 0 in tps and not why_not
    assert any(ev["kind"] == "short_edge_collapse" for ev in vt.evaluated)


def test_odd_free_cap_gets_an_even_seed_count_and_no_wedges(kernel):
    """An L-shaped cap whose seed counts add up to an odd number has no all-quad mesh; the seed
    pass raises one chain by an interval (the sweep's equalities restored) and the cell is all hex."""
    bk = kernel.backend
    shape = bk.fuse_unify(_box(bk, 0.35, 0.15, 0.02), _box(bk, 0.15, 0.25, 0.02, at=(0.0, 0.15, 0.0)))
    if shape is None:
        pytest.skip("no fuse_unify in this backend")
    out = {}
    for even in (True, False):
        cfg = HexPipeConfig().replace(mesh={"even_caps": even, "order": 1})
        m = mesh_cells({"plate": [shape]}, kernel, cfg, dirs=Z, thickness=T)
        assert m.meshed_fraction == pytest.approx(1.0)
        out[even] = m.stats
    assert out[False]["elements"].get("wedge6", 0) > 0 and out[False]["cap_parity"] == {}
    assert set(out[True]["elements"]) == {"hex8"}
    par = out[True]["cap_parity"]
    assert par["odd_before"] > 0 and par["odd_after"] == 0 and par["raised"] >= 1


def test_odd_free_cap_gives_up_one_triangle_at_a_corner(kernel):
    """A cap left with an odd boundary count has no all-quad mesh. One triangle is cut off at a square
    corner and the rest is all quads: one wedge column, not triangles all over the cap."""
    bk = kernel.backend
    shape = bk.fuse_unify(_box(bk, 0.35, 0.15, 0.02), _box(bk, 0.15, 0.25, 0.02, at=(0.0, 0.15, 0.0)))
    if shape is None:
        pytest.skip("no fuse_unify in this backend")
    out = {}
    for ear in (True, False):
        cfg = HexPipeConfig().replace(mesh={"even_caps": False, "odd_cap_ear": ear, "order": 1})
        m = mesh_cells({"plate": [shape]}, kernel, cfg, dirs=Z, thickness=T)
        assert m.meshed_fraction == pytest.approx(1.0)
        assert m.stats["conformity"]["crack_area"] == pytest.approx(0.0, abs=1e-6)
        out[ear] = m.stats
    layers = next(iter(out[True]["sweep_info"].values()))["layers"]
    assert out[True]["odd_cap_ears"] == 1 and out[False]["odd_cap_ears"] == 0
    assert out[True]["elements"]["wedge6"] == layers < out[False]["elements"]["wedge6"]
    assert out[True]["by_type"]["wedge6"]["scaled_jacobian"]["min"] > 0.5


def _half_space(bk, p0, n, size=2.0):
    """A box on the side of the plane through ``p0`` that ``n`` (in the xz plane) points to."""
    n = np.asarray(n, float) / np.linalg.norm(n)
    m = np.eye(4)
    m[:3, 0], m[:3, 1], m[:3, 2] = np.cross([0.0, 1.0, 0.0], n), [0.0, 1.0, 0.0], n
    m[:3, 3] = np.asarray(p0, float) + 0.5 * size * n
    return bk.transform(bk.make_box(size, size, size), m)


def _creased_bar(bk):
    """A bar along y, 0.04 x 0.03 in section: the top of its second half (in x) slopes down, the bottom is in
    two faces."""
    from ada.geom.booleans import BoolOpEnum

    sloped = bk.boolean(
        BoolOpEnum.DIFFERENCE,
        _box(bk, 0.02, 0.2, 0.03, at=(0.02, 0.0, 0.0)),
        _half_space(bk, (0.02, 0.1, 0.03), (0.5, 0.0, 1.0)),
    )
    bar = bk.boolean(BoolOpEnum.UNION, _box(bk, 0.02, 0.2, 0.03), sloped)
    return (bk.solids(bar) or [bar])[0]


def test_creased_target_cap_is_swept_in_another_direction(kernel):
    """A bar whose top is creased (a flat and a sloped face) and whose bottom carries an imprint must be swept
    onto the top along its body direction, which the sweep refuses. Along its length it is a clean prism:
    that direction is taken, and no cut is asked for."""
    bar = _creased_bar(kernel.backend)
    cfg = HexPipeConfig().replace(mesh={"order": 1})
    m = mesh_cells({"plate": [bar]}, kernel, cfg, dirs=Z, thickness={"plate": 0.03})
    assert m.meshed_fraction == pytest.approx(1.0)
    assert np.abs(m.cells[0].sweep_dir) == pytest.approx([0.0, 1.0, 0.0], abs=1e-9)
    assert not m.report().refine_proposals
    assert m.stats["conformity"]["crack_area"] == pytest.approx(0.0, abs=1e-6)


def test_cell_swept_in_another_direction_keeps_the_chain_pairs_of_its_body_direction(kernel):
    """The end faces of the bar are its caps along y. Each runs from the bottom to the top of the body
    direction: its bottom and top edges are paired (equal seed counts), so the cap is a structured strip."""
    from ada.fem.hexpipe.classify.topo_sweep import classify_rounds, topo_prism
    from ada.fem.hexpipe.classify.topology import from_shapes
    from ada.fem.hexpipe.mesh.mesher import _body_chain_pairs, _target_creased

    topo = from_shapes(kernel, [_creased_bar(kernel.backend)], [0])
    dz = {0: (np.array([0.0, 0.0, 1.0]), 0, None)}
    vt, tps, _why, _, _ = classify_rounds(topo, dz, [0], 1e-4, 0.05, 0.05, 2, 3.0, 0.1, ())
    assert 0 in tps and _target_creased(vt, tps[0])
    along = topo_prism(vt, 0, np.array([0.0, 1.0, 0.0]))
    assert along.ok and not _target_creased(vt, along)
    pairs = _body_chain_pairs(vt, tps[0], along)
    assert len(pairs) == 4  # (two faces on each end of the bar)
    for b, t in pairs:
        zb = [vt.rep[k][2] for e in b for k in (vt.ve_a[e], vt.ve_b[e])]
        zt = [vt.rep[k][2] for e in t for k in (vt.ve_a[e], vt.ve_b[e])]
        assert max(zb) == pytest.approx(0.0, abs=1e-9) and min(zt) >= 0.02 - 1e-9


def test_other_direction_may_have_rails_of_several_edges(kernel):
    """A bar whose end faces are split by a diagonal has triangular side faces along its body direction. Along
    its length it sweeps, with one rail made of two edges (a vertex half way): rails take such vertices."""
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    w, h, length = 0.03, 0.02, 0.3
    above = _half_space(bk, (0.0, 0.0, 0.0), (-h, 0.0, w))  # (above the diagonal of the section)
    lower = bk.boolean(BoolOpEnum.DIFFERENCE, _box(bk, w, length, h), above)
    upper = [
        bk.boolean(BoolOpEnum.INTERSECTION, _box(bk, w, length / 2, h, at=(0.0, y0, 0.0)), above)
        for y0 in (0.0, length / 2)
    ]
    bar = bk.boolean(BoolOpEnum.UNION, bk.boolean(BoolOpEnum.UNION, lower, upper[0]), upper[1])
    bar = (bk.solids(bar) or [bar])[0]
    cfg = HexPipeConfig().replace(mesh={"order": 1})
    m = mesh_cells({"plate": [bar]}, kernel, cfg, dirs=Z, thickness={"plate": h})
    assert m.meshed_fraction == pytest.approx(1.0)
    assert np.abs(m.cells[0].sweep_dir) == pytest.approx([0.0, 1.0, 0.0], abs=1e-9)
    assert sum(m.stats["elements"].values()) > 0 and not m.report().refine_proposals


def test_plate_envelope_cross_cuts_of_thick_solids_are_opt_in():
    assert HexPipeConfig().partition.plate_envelope_beam_perp is False
    assert MeshConfig().even_caps is True


def test_ladder_cap_meshes_a_narrow_strip_without_inner_nodes():
    """A strip one interval wide: rungs across it. Equal counts on the two sides give quads only; one
    more interval on a side costs one triangle; the elements tile the polygon."""
    from ada.fem.hexpipe.mesh.sweep_mesher import _ladder_cap, _q2d

    def strip(n_bottom, n_top, shear=0.0):
        bottom = [(x, 0.0) for x in np.linspace(0.0, 1.0, n_bottom + 1)]
        top = [(x + shear, 0.1) for x in np.linspace(1.0, 0.0, n_top + 1)]
        return np.array(bottom + top)

    def area(P):
        return 0.5 * float(np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1]))

    Q = strip(10, 10)
    els, qmin = _ladder_cap(Q)
    assert [len(e) for e in els] == [4] * 10 and qmin == pytest.approx(1.0)
    Q = strip(10, 9, shear=0.03)
    els, qmin = _ladder_cap(Q)
    assert sorted(len(e) for e in els) == [3] + [4] * 9
    assert sum(area(Q[list(e)]) for e in els) == pytest.approx(area(Q))
    assert qmin > 0.5 and all(float(_q2d(Q[list(e)])) > 0.5 for e in els)
    # the same strip somewhere else, its loop starting at another node: the same mesh
    k = 7
    els2, _ = _ladder_cap(np.roll(Q, -k, axis=0) + np.array([3.0, -2.0]))
    as_sets = {frozenset(e) for e in els}
    assert {frozenset((i + k) % len(Q) for i in e) for e in els2} == as_sets


def test_a_concave_quad_is_split_from_its_reentrant_corner():
    """The other diagonal lies outside the quad: its triangles overlap, each of them good on its own."""
    from ada.fem.hexpipe.mesh.sweep_mesher import _area2, _cap_repair

    # a corner of a cap at a rounded cut-out: the arc's middle node (1) pokes into the quad
    pts = {0: (10.0, 17.0), 1: (2.93, 19.93), 2: (0.0, 27.0), 3: (0.0, 0.0)}
    for el in ((0, 1, 2, 3), (1, 2, 3, 0), (3, 2, 1, 0)):
        out, moved, nsplit = _cap_repair([el], {n: np.array(p) for n, p in pts.items()}, set(pts), 0.1)
        assert nsplit == 1 and not moved
        assert all({1, 3} <= set(t) for t in out)
        areas = [_area2([pts[n][0] for n in t], [pts[n][1] for n in t]) for t in out]
        whole = _area2([pts[n][0] for n in el], [pts[n][1] for n in el])
        assert sum(abs(a) for a in areas) == pytest.approx(abs(whole))


def test_triangles_folded_over_each_other_are_cut_along_the_other_diagonal():
    from ada.fem.hexpipe.mesh.sweep_mesher import _area2, _unfold_triangles

    pts = {0: (10.0, 17.0), 1: (2.93, 19.93), 2: (0.0, 27.0), 3: (0.0, 0.0), 4: (-5.0, 10.0)}

    def area(t):
        return _area2([pts[n][0] for n in t], [pts[n][1] for n in t])

    # (0, 3, 2) covers (2, 1, 0) as well; (3, 4, 2) is their proper neighbour
    out, n = _unfold_triangles([(3, 0, 2), (0, 1, 2), (3, 2, 4)], pts)
    assert n == 1 and out[2] == (3, 2, 4)
    assert {frozenset(t) for t in out[:2]} == {frozenset((0, 1, 3)), frozenset((1, 2, 3))}
    assert all(area(t) > 0 for t in out)
    assert _unfold_triangles(out, pts) == (out, 0)


def test_cap_polish_moves_inner_nodes_only_and_splits_nothing():
    """A 2 x 2 patch of quads with its middle node pushed into a corner: the polish moves that node back
    (the worst corner sine rises), keeps the boundary nodes and the elements."""
    from ada.fem.hexpipe.mesh.sweep_mesher import _cap_repair, _q2

    pts = {i + 3 * j: np.array([float(i), float(j)]) for j in range(3) for i in range(3)}
    pts[4] = np.array([1.75, 1.7])
    elems = [(0, 1, 4, 3), (1, 2, 5, 4), (3, 4, 7, 6), (4, 5, 8, 7)]
    fixed = set(pts) - {4}

    def worst(X):
        return min(_q2(np.array([X[n] for n in el])) for el in elems)

    before = {n: p.copy() for n, p in pts.items()}
    q0 = worst(pts)
    out, moved, nsplit = _cap_repair(elems, pts, fixed, 0.75, split=False)
    assert out == elems and nsplit == 0 and moved == {4}
    assert all(np.array_equal(pts[n], before[n]) for n in fixed)
    assert worst(pts) > max(q0, 0.75) - 1e-9 and q0 < 0.5


def test_seed_edges_tied_to_the_other_chain():
    """A side face whose top chain holds an edge that the bottom chain follows through two other
    cells: raising that edge raises both chains alike, so it is not the one to close their gap.

    Edges: 0 = 1 + 2 (a side face of one neighbour), 1 = 3 and 0 = 4 (the two side faces of a cell
    swept across), and the face in question, 5 + 6 + 3 against 4 + 7. Its gap must go to 5 or 6."""
    from ada.fem.hexpipe.mesh.sweep_mesher import _tied_edges

    chains = [([0], [1, 2]), ([1], [3]), ([0], [4]), ([5, 6, 3], [4, 7])]
    assert _tied_edges(chains, []) == {3}
    # without the cell swept across, nothing ties edge 3 to the other chain
    assert _tied_edges([chains[0], chains[3]], []) == set()
    # a chain all of whose edges are tied keeps them all (there is no other edge to raise)
    assert _tied_edges(chains[:3] + [([9], [3]), ([3, 9], [4, 7])], []) == set()
    # rails: all of a cell's rails carry the same count, so a single-edge rail follows the others
    assert _tied_edges([([8, 9], [10, 11])], [[[8], [12]]]) == set()
    assert _tied_edges([([8, 9], [10, 11]), ([12], [10])], [[[8], [12]]]) == {8, 10}
