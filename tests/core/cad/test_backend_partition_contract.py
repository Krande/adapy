"""Contract test for the partition / hex-mesh CadBackend verbs (ada.cad.partition).

Every verb in PARTITION_METHODS runs on every available backend, on synthetic boxes and plates.
A backend's gaps are listed here explicitly and xfail strictly (NotImplementedError): a gap that
is closed, or a verb that fails silently, fails the test.
"""

from __future__ import annotations

import math
import re

import numpy as np
import pytest

from ada.cad import (
    PARTITION_METHODS,
    POINT_IN,
    POINT_ON,
    POINT_OUT,
    CadBackendName,
    available_backends,
    select_backend,
)

#: Verbs each backend has no implementation for, with the reason.
STATIC_GAPS: dict[str, dict[str, str]] = {
    "adacpp": {
        "heal": "no ShapeFix binding in adacpp.cad yet",
        "defeature": "no BRepAlgoAPI_Defeaturing binding in adacpp.cad yet",
    },
    "occ": {},
    "solidcore": {m: "solidcore has no partition verbs yet" for m in PARTITION_METHODS},
}

#: Which verbs each test exercises (a test xfails when any of them is a gap).
USES: dict[str, tuple[str, ...]] = {
    "fragment": ("fragment", "shares_face"),
    "split_by_plane": ("split_by_plane", "plane_section", "fragment"),
    "split_by_plane_extent": ("split_by_plane", "fragment"),
    "plane_section": ("plane_section",),
    "shell_closed": ("shell_closed", "deserialize_brep", "check_shape"),
    "tighten": ("tighten_tolerance", "max_tolerance"),
    "classify": ("classify_points",),
    "mass_props": ("mass_props",),
    "step_round_trip": ("mass_props",),
    "extrude_face": ("face_from_loops", "extrude", "solid_from_faces", "face_infos"),
    "edge_infos": ("edge_infos",),
    "edge_samples": ("edge_samples", "edge_infos"),
    "heal": ("heal",),
    "defeature": ("defeature", "face_infos"),
    "state_split": ("partition_state",),
    "state_open_shell": ("partition_state", "deserialize_brep"),
    "copy_fuse_unify": ("copy_shapes", "fuse_unify", "fragment", "shares_face"),
    "cells_text": ("serialize_cells", "deserialize_cells", "fragment", "shares_face"),
    "state_conform": ("partition_state", "fragment"),
}


def _dynamic_gaps(backend) -> dict[str, str]:
    """Verbs an older ada-cpp build cannot answer (the native feature is missing)."""
    native = getattr(backend, "PARTITION_NATIVE", None)
    if not native:
        return {}
    cad = backend._cad
    return {
        m: f"this ada-cpp build lacks adacpp.cad.{', '.join(f for f in feats if not hasattr(cad, f))}"
        for m, feats in native.items()
        if any(not hasattr(cad, f) for f in feats)
    }


def _backend_params():
    params = []
    for name in available_backends():
        params.append(pytest.param(name.value, id=name.value))
    return params


@pytest.fixture(params=_backend_params())
def bk(request):
    return select_backend(request.param)


def _check_gaps(bk, case: str):
    key = "occ" if bk.name == "pythonocc-core" else bk.name
    gaps = {**STATIC_GAPS.get(key, {}), **_dynamic_gaps(bk)}
    hit = [m for m in USES[case] if m in gaps]
    return [(m, gaps[m]) for m in hit]


def run(bk, case: str, fn):
    """Run ``fn``; where the case uses a listed gap, require NotImplementedError and xfail."""
    gaps = _check_gaps(bk, case)
    if not gaps:
        return fn()
    with pytest.raises(NotImplementedError):
        fn()
    pytest.xfail("; ".join(f"{m}: {why}" for m, why in gaps))


def _box(bk, dx, dy, dz, at=(0.0, 0.0, 0.0)):
    # make_box is centred; move its min corner to `at`.
    m = np.eye(4)
    m[:3, 3] = [at[0] + dx / 2, at[1] + dy / 2, at[2] + dz / 2]
    return bk.transform(bk.make_box(dx, dy, dz), m)


def test_every_verb_is_on_the_backend(bk):
    missing = [m for m in PARTITION_METHODS if not callable(getattr(bk, m, None))]
    assert not missing


def test_fragment_two_touching_boxes_share_one_face(bk):
    def _go():
        a, b = _box(bk, 1, 1, 1), _box(bk, 1, 1, 1, at=(1, 0, 0))
        assert not bk.shares_face([a], [b])  # coincident copies, not the same face
        fr = bk.fragment([a, b])
        assert len(fr.pieces) == 2
        assert sorted(fr.origins) == [(0,), (1,)]
        pa, pb = fr.images(0)[0], fr.images(1)[0]
        assert bk.shares_face([pa], [pb])
        assert bk.volume(pa) + bk.volume(pb) == pytest.approx(2.0, rel=1e-6)

    run(bk, "fragment", _go)


def test_fragment_overlapping_boxes(bk):
    def _go():
        a, b = _box(bk, 2, 1, 1), _box(bk, 2, 1, 1, at=(1, 0, 0))
        fr = bk.fragment([a, b])
        assert len(fr.pieces) == 3
        assert sum(1 for o in fr.origins if o == (0, 1)) == 1  # the overlap belongs to both
        assert sum(bk.volume(p) for p in fr.pieces) == pytest.approx(3.0, rel=1e-6)

    run(bk, "fragment", _go)


def test_split_by_plane_conserves_volume(bk):
    def _go():
        plate = _box(bk, 2.0, 1.0, 0.02)
        pieces = bk.split_by_plane(plate, (0.7, 0, 0), (1, 0, 0))
        assert len(pieces) == 2
        vols = sorted(bk.volume(p) for p in pieces)
        assert vols == pytest.approx([0.7 * 0.02, 1.3 * 0.02], rel=1e-6)
        assert bk.split_by_plane(plate, (5, 0, 0), (1, 0, 0)) == [plate]  # a miss: the solid itself

    run(bk, "split_by_plane", _go)


def test_split_by_plane_local_rectangle(bk):
    def _go():
        box = _box(bk, 2.0, 2.0, 1.0)
        # a rectangle through the full height but only half the depth: imprints, does not divide
        partial = bk.split_by_plane(box, (1, 0, 0), (1, 0, 0), extent=((1, -0.1, -0.1), (1, 1.0, -0.1), (0, 0, 1.2)))
        assert len(partial) == 1
        full = bk.split_by_plane(box, (1, 0, 0), (1, 0, 0), extent=((1, -0.1, -0.1), (1, 2.1, -0.1), (0, 0, 1.2)))
        assert sorted(bk.volume(p) for p in full) == pytest.approx([2.0, 2.0], rel=1e-6)
        with pytest.raises(ValueError):
            bk.split_by_plane(box, (1, 0, 0), (1, 0, 0), extent=((0, 0, 0), (0, 1, 0), (0, 0, 1)))

    run(bk, "split_by_plane_extent", _go)


def test_plane_section_keeps_slivers(bk):
    def _go():
        box = _box(bk, 2.0, 1.0, 1.0)
        sec = bk.plane_section(box, (0.5, 0, 0), (1, 0, 0))
        assert len(sec.faces) == 1
        assert sec.area == pytest.approx(1.0, rel=1e-6)
        assert sec.loops[0][0].shape == (4, 3)
        # a 2e-3 thick plate cut across its thickness: the sliver section is kept
        thin = _box(bk, 1.0, 1.0, 2e-3)
        sliver = bk.plane_section(thin, (0.3, 0, 0), (1, 0, 0))
        assert sliver.area == pytest.approx(2e-3, rel=1e-6)
        assert bk.plane_section(box, (9, 0, 0), (1, 0, 0)).faces == []

    run(bk, "plane_section", _go)


def _open_box_brep(bk) -> str:
    """BREP text of a 2x1x1 box solid whose shell lacks one face (kernel-neutral edit)."""
    txt = bk.serialize(_box(bk, 2, 1, 1))
    m = re.search(r"\nSh\n\n(\d{7})\n([^\n]*)\n", txt)
    flags, subs = m.group(1), m.group(2).split()
    flags = flags[:4] + "0" + flags[5:]  # clear the Closed flag
    return txt[: m.start()] + f"\nSh\n\n{flags}\n{' '.join(subs[2:])}\n" + txt[m.end() :]


def test_shell_closed_and_check_shape(bk):
    def _go():
        box = _box(bk, 2, 1, 1)
        assert bk.shell_closed(box)
        chk = bk.check_shape(box)
        assert chk.ok and chk.solids == 1 and chk.shells == 1 and chk.faces == 6
        assert chk.max_tolerance <= 1e-6
        open_box = bk.deserialize_brep(_open_box_brep(bk))
        assert len(bk.faces(open_box)) == 5
        assert not bk.shell_closed(open_box)
        assert not bk.check_shape(open_box).closed

    run(bk, "shell_closed", _go)


def test_tighten_tolerance(bk):
    def _go():
        a, b = _box(bk, 1, 1, 1), _box(bk, 1, 1, 1, at=(1.0 + 1e-4, 0, 0))
        fused = bk.fragment([a, b], 2e-4).pieces[0]  # a fuzzy fuse leaves tolerances behind
        loose = bk.max_tolerance(fused)
        assert loose > 1e-5
        tight, tol = bk.tighten_tolerance(fused, 1e-7)
        assert tol < loose
        assert tol == pytest.approx(bk.max_tolerance(tight))
        assert bk.volume(tight) == pytest.approx(bk.volume(fused), rel=1e-6)

    run(bk, "tighten", _go)


def test_classify_points(bk):
    def _go():
        box = _box(bk, 2, 1, 1)
        codes = bk.classify_points(box, [(1, 0.5, 0.5), (3, 0.5, 0.5), (0, 0.5, 0.5)], 1e-7)
        assert codes.dtype == np.int8
        assert codes.tolist() == [POINT_IN, POINT_OUT, POINT_ON]

    run(bk, "classify", _go)


def test_mass_props(bk):
    def _go():
        shapes = [_box(bk, 2, 1, 1), _box(bk, 1, 1, 1, at=(5, 0, 0))]
        mp = bk.mass_props(shapes)
        assert mp.volumes.tolist() == pytest.approx([2.0, 1.0], rel=1e-6)
        assert mp.centroids[1].tolist() == pytest.approx([5.5, 0.5, 0.5], abs=1e-9)
        assert mp.bboxes.shape == (2, 6)
        assert mp.bboxes[0, 3] == pytest.approx(2.0, abs=1e-5)

    run(bk, "mass_props", _go)


def test_step_round_trip(bk, tmp_path):
    def _go():
        shapes = [_box(bk, 2, 1, 1), _box(bk, 1, 1, 1, at=(5, 0, 0))]
        path = tmp_path / "boxes.stp"
        bk.write_step(shapes, ["a", "b"], [(0.5, 0.5, 0.5)] * 2, str(path), unit="m")
        # read_step_shapes yields roots and sub-shapes alike: compare the distinct solid volumes
        read = bk.read_step_shapes(path.read_bytes(), "M")
        vols = {round(bk.volume(x), 6) for s in read for x in bk.solids(s.shape)}
        assert vols == {1.0, 2.0}

    run(bk, "step_round_trip", _go)


def test_face_from_loops_extrude_and_solid_from_faces(bk):
    def _go():
        # a 2x1 plate outline with a rounded end (arc through its middle) and a square hole
        outer = [
            ((0, 0, 0), (2, 0, 0)),
            ((2, 0, 0), (2.5, 0.5, 0), (2, 1, 0)),
            ((2, 1, 0), (0, 1, 0)),
            ((0, 1, 0), (0, 0, 0)),
        ]
        hole = [
            ((0.4, 0.4, 0), (0.6, 0.4, 0)),
            ((0.6, 0.4, 0), (0.6, 0.6, 0)),
            ((0.6, 0.6, 0), (0.4, 0.6, 0)),
            ((0.4, 0.6, 0), (0.4, 0.4, 0)),
        ]
        face = bk.face_from_loops([outer, hole])
        area = 2.0 + math.pi * 0.5**2 / 2 - 0.04
        assert bk.area(face) == pytest.approx(area, rel=1e-6)
        slab = bk.extrude(face, (0, 0, 0.02))
        assert bk.volume(slab) == pytest.approx(area * 0.02, rel=1e-6)
        assert bk.bbox(slab)[5] == pytest.approx(0.02, abs=1e-5)
        kinds = sorted(i.kind for i in bk.face_infos(slab))
        assert kinds.count("cylinder") == 1 and kinds.count("plane") == 9
        # oblique extrusion of a polygon
        quad = bk.face_from_loops(
            [[((0, 0, 0), (1, 0, 0)), ((1, 0, 0), (1, 1, 0)), ((1, 1, 0), (0, 1, 0)), ((0, 1, 0), (0, 0, 0))]]
        )
        assert bk.volume(bk.extrude(quad, (0.5, 0, 1))) == pytest.approx(1.0, rel=1e-6)
        # the faces of a box give back the solid
        rebuilt = bk.solid_from_faces(bk.faces(_box(bk, 2, 1, 1)))
        assert bk.volume(rebuilt) == pytest.approx(2.0, rel=1e-6)

    run(bk, "extrude_face", _go)


def test_edge_infos(bk):
    def _go():
        infos = bk.edge_infos(_box(bk, 2, 1, 1))
        assert len(infos) == 12
        assert all(i.kind == "line" for i in infos)
        assert sorted(round(i.length, 9) for i in infos) == [1.0] * 8 + [2.0] * 4

    run(bk, "edge_infos", _go)


def test_edge_infos_circles(bk):
    def _go():
        infos = bk.edge_infos(bk.make_cylinder(0.5, 2.0))
        circles = [i for i in infos if i.kind == "circle"]
        assert len(circles) == 2
        assert all(i.radius == pytest.approx(0.5, rel=1e-6) for i in circles)
        assert all(i.length == pytest.approx(math.pi, rel=1e-6) for i in circles)
        assert sorted(round(i.centre[2], 6) for i in circles) == [0.0, 2.0]
        assert [i.kind for i in infos if i.kind != "circle"] == ["line"]  # the seam

    run(bk, "edge_infos", _go)


def test_edge_samples(bk):
    def _go():
        box = _box(bk, 2, 1, 1)
        samples = bk.edge_samples(box, 5)
        infos = bk.edge_infos(box)
        assert len(samples) == len(infos) == 12
        for s, i in zip(samples, infos):  # equal steps from start to end
            assert s.shape == (5, 3)
            assert np.allclose(np.linalg.norm(np.diff(s, axis=0), axis=1), i.length / 4)
        cyl = bk.make_cylinder(0.5, 2.0)
        for s, i in zip(bk.edge_samples(cyl, 9), bk.edge_infos(cyl)):
            if i.kind == "circle":  # (closed circles: every point on the circle, a full turn)
                assert np.allclose(np.linalg.norm(s - np.asarray(i.centre), axis=1), 0.5)
                assert np.allclose(s[0], s[-1]) and np.allclose(s[4], 2 * np.asarray(i.centre) - s[0])

    run(bk, "edge_samples", _go)


def test_heal(bk):
    def _go():
        healed = bk.heal(_box(bk, 2, 1, 1), 1e-6)
        assert bk.is_valid(healed)
        assert bk.volume(healed) == pytest.approx(2.0, rel=1e-6)

    run(bk, "heal", _go)


def test_defeature_removes_a_hole(bk):
    def _go():
        from ada.geom.booleans import BoolOpEnum

        plate = _box(bk, 1, 1, 0.1)
        m = np.eye(4)
        m[:3, 3] = [0.5, 0.5, -0.5]
        drilled = bk.boolean(BoolOpEnum.DIFFERENCE, plate, bk.transform(bk.make_cylinder(0.1, 1.0), m))
        assert bk.volume(drilled) < 0.1 - 1e-3
        faces = bk.faces(drilled)
        hole = [faces[i.index] for i in bk.face_infos(drilled) if i.kind == "cylinder"]
        assert len(hole) == 1
        assert bk.volume(bk.defeature(drilled, hole)) == pytest.approx(0.1, rel=1e-6)

    run(bk, "defeature", _go)


def test_partition_state_split(bk):
    def _go():
        # two plates touching on a face, imprinted so the face is shared
        st = bk.partition_state([_box(bk, 2, 1, 0.1), _box(bk, 2, 1, 0.1, at=(0, 1, 0))])
        assert st.ids() == [1, 2]
        assert st.neighbours(1) == []
        st.imprint()
        assert st.neighbours(1) == [2]
        trial = st.split_plane(1, (0.5, 0, 0), (1, 0, 0), trial=True)
        assert trial.ok and trial.pieces == [] and len(trial.shapes) == 2
        assert st.ids() == [1, 2]  # a trial changes nothing
        res = st.split_plane(1, (0.5, 0, 0), (1, 0, 0))
        assert res.ok and res.closed and res.volume_err < 1e-9
        assert res.pieces == [3, 4]
        assert st.ids() == [2, 3, 4]  # the neighbour took the imprint and kept its id
        assert sorted(st.volume(i) for i in res.pieces) == pytest.approx([0.05, 0.15], rel=1e-6)
        assert sorted(st.neighbours(2)) == [3, 4]
        assert st.split_plane(2, (9, 0, 0), (1, 0, 0)).status == "nosec"
        # min_rel: no piece below that share of the cell (a sliver 1e-4 of it), trial or adopted
        assert st.split_plane(2, (1e-4, 0, 0), (1, 0, 0), trial=True, min_rel=1e-3).status == "refused"
        assert st.split_plane(2, (1e-4, 0, 0), (1, 0, 0), min_rel=1e-3).status == "refused"
        assert st.ids() == [2, 3, 4]
        tol = st.tighten(2, 1e-7)
        assert tol <= 1e-6 and sorted(st.neighbours(2)) == [3, 4]
        assert [i for i, _ in st.export()] == st.ids()

    run(bk, "state_split", _go)


def test_partition_state_refuses_an_open_shell(bk):
    def _go():
        st = bk.partition_state([bk.deserialize_brep(_open_box_brep(bk))])
        tool = bk.polygon_face([(0.5, -1, -1), (0.5, 2, -1), (0.5, 2, 2), (0.5, -1, 2)])
        res = st.split(1, tool)
        assert not res.ok and not res.closed, res
        assert st.ids() == [1]

    run(bk, "state_open_shell", _go)


def test_copy_shapes_and_fuse_unify(bk):
    def _go():
        a, b = _box(bk, 1, 1, 1), _box(bk, 1, 1, 1, at=(1, 0, 0))
        ca, cb = bk.copy_shapes([a, b])
        assert bk.volume(ca) == pytest.approx(1.0, rel=1e-9) and not bk.shares_face([a], [ca])
        u = bk.fuse_unify(a, b)
        assert u is not None and bk.volume(u) == pytest.approx(2.0, rel=1e-9)
        assert len(bk.faces(u)) == 6  # the shared wall is gone, the coplanar sides unified
        assert bk.fuse_unify(a, _box(bk, 1, 1, 1, at=(3, 0, 0))) is None  # apart: no single solid
        assert bk.volume(a) == pytest.approx(1.0, rel=1e-9)  # the operands stay as they were

    run(bk, "copy_fuse_unify", _go)


def test_cells_round_trip_keeps_shared_faces(bk):
    def _go():
        fr = bk.fragment([_box(bk, 1, 1, 1), _box(bk, 1, 1, 1, at=(1, 0, 0))])
        cells = [fr.images(0)[0], fr.images(1)[0]]
        back = bk.deserialize_cells(bk.serialize_cells(cells))
        assert len(back) == 2 and bk.shares_face([back[0]], [back[1]])
        assert [bk.volume(x) for x in back] == pytest.approx([1.0, 1.0], rel=1e-9)

    run(bk, "cells_text", _go)


def test_partition_state_conformity_verbs(bk):
    def _go():
        st = bk.partition_state([_box(bk, 2, 1, 0.1), _box(bk, 2, 1, 0.1, at=(0, 1, 0))])
        st.imprint()
        assert st.has(1) and not st.has(9)
        assert st.shared_face_area(1) == pytest.approx({2: 0.2}, rel=1e-6)
        assert st.face_count() == 11 and st.face_count([1]) == 6  # the shared face counts once
        assert st.face_area() == pytest.approx(2 * 4.6 - 0.2, rel=1e-6)
        assert st.bbox(1) == pytest.approx((0, 0, 0, 2, 1, 0.1), abs=1e-6)
        assert st.centroid(2) == pytest.approx((1, 1.5, 0.05), abs=1e-9)
        # replace: a cell with one unshared image keeps its id, others take new ids; no image removes it
        fr = bk.fragment([st.shape(1), bk.polygon_face([(1, -1, -1), (1, 2, -1), (1, 2, 1), (1, -1, 1)])])
        assert st.replace([1], [fr.images(0)]) == [[3, 4]]
        assert st.replace([2], [[st.shape(2)]]) == [[2]]
        assert st.replace([3], [[]]) == [[]] and st.ids() == [2, 4]
        st.remove(4)
        assert st.ids() == [2]

    run(bk, "state_conform", _go)


def test_backend_names_cover_the_gap_table():
    known = {"occ", "adacpp", "solidcore"}
    assert {b.value for b in CadBackendName} <= known
