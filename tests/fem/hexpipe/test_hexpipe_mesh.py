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
