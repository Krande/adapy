"""Coplanar snap (``ada.fem.hexpipe.adjust.coplanar``) on synthetic bodies, on every backend and,
where the backend moves faces natively (``replace_face_plane``), on both paths."""

from __future__ import annotations

import numpy as np
import pytest

from ada.cad import available_backends
from ada.fem.hexpipe.adjust.coplanar import ALGORITHMS, snap_coplanar
from ada.fem.hexpipe.config import AdjustConfig
from ada.fem.hexpipe.geom.facade import Kernel


def _backends():
    return [b.value for b in available_backends() if b.value != "solidcore"]


@pytest.fixture(params=_backends() or [pytest.param(None, marks=pytest.mark.skip("no CAD backend"))])
def kernel(request):
    k = Kernel(request.param)
    try:  # (the snap reads edges and builds faces: an older backend build lacks them)
        box = k.backend.make_box(1, 1, 1)
        k.backend.edge_infos(box)
        k.backend.rebuild_planar_solid(box, [((x, y, 0.5), (x, y, 0.5001)) for x in (-0.5, 0.5) for y in (-0.5, 0.5)])
    except NotImplementedError as exc:
        pytest.skip(f"{request.param}: {str(exc)[:80]}")
    return k


def _native(k: Kernel) -> bool:
    be = k.backend
    box = be.make_box(1, 1, 1)
    try:
        be.replace_face_plane(box, 0, be.face_plane(be.faces(box)[0]))
    except NotImplementedError:
        return False
    return True


@pytest.fixture(params=[True, False], ids=["native", "vertex"])
def path(request, kernel):
    if request.param and not _native(kernel):
        pytest.skip(f"{kernel.name}: no replace_face_plane")
    return request.param


def _box(k, lo, hi):
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    m = np.eye(4)
    m[:3, 3] = (lo + hi) / 2
    return k.backend.transform(k.backend.make_box(*(hi - lo)), m)


def _valid(k, shape, faces: int) -> bool:
    try:
        chk = k.backend.check_shape(shape)
        return chk.ok and chk.solids == 1 and chk.faces == faces
    except NotImplementedError:  # (an older ada-cpp build)
        return bool(k.backend.is_valid(shape)) and len(k.backend.faces(shape)) == faces


def _cfg(native: bool = True, **kw) -> AdjustConfig:
    return AdjustConfig(coplanar_native=native, **kw)


def _top(k, shape, z, tol=1e-5):
    return [i for i in k.backend.face_infos(shape) if i.kind == "plane" and abs(i.centroid[2] - z) < tol]


def _contact_pair(k):
    """A plate whose top face rises 0.4 mm over its 1 m length (4e-4 rad) and a box resting 0.2 mm
    over its lower edge."""
    a = _box(k, (0, 0, 0), (1, 1, 0.1))
    a = k.backend.rebuild_planar_solid(a, [((1.0, y, 0.1), (1.0, y, 0.1004)) for y in (0.0, 1.0)])
    b = _box(k, (0, 0, 0.1002), (1, 1, 0.2))
    return {"a": a, "b": b}


def test_contact_pair_is_snapped_onto_one_plane(kernel, path):
    bodies = _contact_pair(kernel)
    v0 = {n: kernel.backend.volume(s) for n, s in bodies.items()}
    res = snap_coplanar(bodies, kernel, _cfg(path))
    cl = [c for c in res.clusters if ("a", _top(kernel, bodies["a"], 0.1002)[0].index) in c.faces]
    assert len(cl) == 1 and cl[0].status == "snapped", [c.to_dict() for c in res.clusters]
    assert cl[0].max_angle == pytest.approx(2e-4, rel=1e-3) and len(cl[0].snapped) == 2
    assert sorted(res.changed) == ["a", "b"]
    assert res.stats["bodies_native"] == (2 if path else 0)
    n, d = np.asarray(cl[0].normal), cl[0].d
    for name in ("a", "b"):
        new = res.shapes[name]
        assert _valid(kernel, new, 6)
        face = _top(kernel, new, 0.1002)[0]
        assert abs(abs(float(np.dot(face.normal, n))) - 1) < 1e-12
        assert abs(float(np.dot(face.centroid, n)) - d) < 1e-9
        assert abs(kernel.backend.volume(new) - v0[name]) < 1e-4  # half the 0.4 mm wedge at most
    applied = [a for a in res.adjustments if a.algorithm == ALGORITHMS["applied"]]
    assert sorted(a.bodies[0] for a in applied) == ["a", "b"]
    assert all(a.max_move <= 2.1e-4 and a.feature == f"c{cl[0].id}" for a in applied)
    assert not any(a.algorithm.startswith(ALGORITHMS["refused"]) for a in res.adjustments)
    # the inputs are untouched
    assert kernel.backend.volume(bodies["a"]) == pytest.approx(v0["a"])


def test_curved_neighbour_is_refused_on_the_vertex_path_and_moved_natively(kernel, path):
    """A drilled plate's top face (the hole's circle meets it) and a box 0.3 mm above it: the vertex
    path cannot move the circle and refuses the plate's face; a kernel face move re-intersects the
    hole and snaps both."""
    from ada.geom.booleans import BoolOpEnum

    be = kernel.backend
    m = np.eye(4)
    m[:3, 3] = [0.5, 0.5, -0.5]
    plate = be.boolean(
        BoolOpEnum.DIFFERENCE, _box(kernel, (0, 0, 0), (1, 1, 0.1)), be.transform(be.make_cylinder(0.1, 1.0), m)
    )
    bodies = {"plate": plate, "b": _box(kernel, (0, 0, 0.1003), (1, 1, 0.2))}
    res = snap_coplanar(bodies, kernel, _cfg(path))
    top = _top(kernel, plate, 0.1)[0].index
    cl = [c for c in res.clusters if ("plate", top) in c.faces][0]
    if path:
        assert cl.status == "snapped" and sorted(res.changed) == ["b", "plate"]
        new = res.shapes["plate"]
        assert _valid(kernel, new, 7) and sum(i.kind == "cylinder" for i in be.face_infos(new)) == 1
        assert abs(_top(kernel, new, 0.1, 1e-3)[0].centroid[2] - cl.d * np.sign(cl.normal[2])) < 1e-9
    else:
        assert cl.refused == {f"plate:{top}": "curved_neighbour"} and cl.status == "partial"
        assert res.changed == ["b"] and res.shapes["plate"] is plate
        ids = {a.algorithm for a in res.adjustments}
        assert f"{ALGORITHMS['refused']}.curved_neighbour" in ids


def test_a_cluster_beyond_the_move_limit_is_flagged(kernel):
    bodies = _contact_pair(kernel)
    res = snap_coplanar(bodies, kernel, _cfg(coplanar_max_move=1e-5))
    assert res.changed == [] and all(res.shapes[n] is bodies[n] for n in bodies)
    flagged = [c for c in res.clusters if c.status == "flagged"]
    assert len(flagged) == 1 and flagged[0].max_offset > 1e-5
    assert [a.algorithm for a in res.adjustments] == [ALGORITHMS["flagged"]]


def test_an_exact_cluster_is_left_alone(kernel):
    bodies = {"a": _box(kernel, (0, 0, 0), (1, 1, 0.1)), "b": _box(kernel, (0, 0, 0.1), (1, 1, 0.2))}
    res = snap_coplanar(bodies, kernel, _cfg())
    assert res.changed == [] and res.adjustments == []
    assert res.clusters and all(c.status == "exact" for c in res.clusters)
    off = snap_coplanar(_contact_pair(kernel), kernel, _cfg(coplanar_snap=False))
    assert off.clusters == [] and off.changed == []


def test_one_bodys_faces_on_both_sides_of_the_plane(kernel, path):
    """A 0.6 mm thin plate next to a box whose top lies between the plate's faces: the plate's bottom
    face is refused (it would collapse the plate), its top and the box's top snap together."""
    thin = _box(kernel, (0, 0, 0), (1, 1, 6e-4))
    side = _box(kernel, (1, 0, -0.1), (2, 1, 3e-4))
    # (the snap takes a quarter of the thin plate: allow it)
    res = snap_coplanar({"thin": thin, "side": side}, kernel, _cfg(path, coplanar_volume_rtol=0.5))
    bottom = _top(kernel, thin, 0.0)[0].index
    cl = [c for c in res.clusters if f"thin:{bottom}" in c.refused]
    assert len(cl) == 1 and cl[0].refused[f"thin:{bottom}"] == "same_body_opposite"
    assert cl[0].status == "partial" and sorted(res.changed) == ["side", "thin"]
    assert sorted(b for b, _ in cl[0].snapped) == ["side", "thin"]
    assert kernel.backend.volume(res.shapes["thin"]) == pytest.approx(4.5e-4, rel=1e-6)
    ids = {a.algorithm for a in res.adjustments}
    assert f"{ALGORITHMS['refused']}.same_body_opposite" in ids


def test_shared_vertices_move_together(kernel, path):
    """Two plates welded side by side (they share the x = 1 face and its vertices): the left one's
    top falls 0.4 mm towards the joint. Both tops snap onto one plane and the shared vertices move
    together, so the interface still matches."""
    a = _box(kernel, (0, 0, 0), (1, 1, 0.1))
    a = kernel.backend.rebuild_planar_solid(a, [((0.0, y, 0.1), (0.0, y, 0.1004)) for y in (0.0, 1.0)])
    b = _box(kernel, (1, 0, 0), (2, 1, 0.1))
    res = snap_coplanar({"a": a, "b": b}, kernel, _cfg(path))
    assert sorted(res.changed) == ["a", "b"], res.stats
    pa = np.asarray(kernel.backend.vertex_points(res.shapes["a"]), float).reshape(-1, 3)
    pb = np.asarray(kernel.backend.vertex_points(res.shapes["b"]), float).reshape(-1, 3)
    shared = [p for p in pa if abs(p[0] - 1) < 1e-9 and p[2] > 0.05]
    assert len(shared) == 2 and all(np.linalg.norm(pb - p, axis=1).min() < 1e-9 for p in shared)
