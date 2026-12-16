"""Unit tests for the ACIS Cellular Topology (CT) SAT writer."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from ada.cad import select_backend
from ada.cadit.sat.write.cellular import export_cellular_sat, shape_to_cellular_sat
from ada.geom.booleans import BoolOpEnum


def _shift(bk, sh, dx: float = 0.0, dy: float = 0.0, dz: float = 0.0):
    m = np.eye(4)
    m[:3, 3] = [dx, dy, dz]
    return bk.transform(sh, m)


def _parse_sat_records(sat_text: str) -> tuple[list[str], dict[int, list[str]]]:
    lines = [ln.rstrip() for ln in sat_text.splitlines() if ln.strip()]
    header = lines[:3]
    assert lines[-1].startswith("End-of-ACIS-data")
    recs: dict[int, list[str]] = {}
    for ln in lines[3:-1]:
        assert ln.startswith("-") and ln.endswith("#"), f"Malformed record: {ln!r}"
        toks = ln.split()
        rid = int(toks[0][1:])
        recs[rid] = toks
    return header, recs


def _ref(tok: str) -> int:
    assert tok.startswith("$"), f"Expected $ref token, got {tok!r}"
    return int(tok[1:])


def _assert_all_refs_valid(recs: dict[int, list[str]]) -> None:
    for rid, toks in recs.items():
        for tok in toks[2:]:
            if tok.startswith("$"):
                target = int(tok[1:])
                assert target == -1 or target in recs, f"Record -{rid} references missing ${target}"


def _verify_ct_invariants(
    recs: dict[int, list[str]],
    *,
    expected_cells: int,
    expected_shared_faces: int,
    expected_boundary_faces: int,
    expected_lumps: int = 1,
) -> None:
    _assert_all_refs_valid(recs)

    by_type: dict[str, list[int]] = {}
    for rid, toks in recs.items():
        by_type.setdefault(toks[1], []).append(rid)

    assert len(by_type.get("body", [])) == 1
    assert len(by_type.get("lump", [])) == expected_lumps
    assert len(by_type.get("shell", [])) == expected_lumps
    assert len(by_type.get("cell_ptr-ct-attrib", [])) == expected_lumps
    assert len(by_type.get("cell3d-cell", [])) == expected_cells
    assert len(by_type.get("cshell", [])) >= expected_cells

    faces = by_type.get("face", [])
    assert len(faces) == expected_shared_faces + expected_boundary_faces
    assert len(by_type.get("cface_ptr-ct-attrib", [])) == len(faces)

    n_single = 0
    n_double_in = 0
    for fid in faces:
        ftoks = recs[fid]
        attrib_id = _ref(ftoks[2])
        atoks = recs[attrib_id]
        assert atoks[1] == "cface_ptr-ct-attrib"
        assert _ref(atoks[6]) == fid
        front_cf = _ref(atoks[-3])
        back_cf = _ref(atoks[-2])

        sides = ftoks[12]
        if sides == "single":
            n_single += 1
            assert front_cf == -1, f"Boundary face {fid} must have null front cface"
            assert back_cf != -1, f"Boundary face {fid} must have back cface"
            cf_toks = recs[back_cf]
            assert cf_toks[1] == "cface"
            assert _ref(cf_toks[6]) == fid
            assert int(cf_toks[7]) == 0
        elif sides == "double":
            assert ftoks[13] == "in", f"Shared internal face {fid} must be 'double in'"
            n_double_in += 1
            assert front_cf != -1 and back_cf != -1
            cf_front = recs[front_cf]
            cf_back = recs[back_cf]
            assert cf_front[1] == "cface" and cf_back[1] == "cface"
            assert _ref(cf_front[6]) == fid and _ref(cf_back[6]) == fid
            assert int(cf_front[7]) == 1
            assert int(cf_back[7]) == 0
            # Adjacent cfaces must belong to distinct cshells (cells)
            assert _ref(cf_front[5]) != _ref(cf_back[5])
        else:
            raise AssertionError(f"Unexpected face sides {sides!r} on face {fid}")

    assert n_single == expected_boundary_faces
    assert n_double_in == expected_shared_faces


def _verify_radial_partner_rings_ccw(recs: dict[int, list[str]]) -> list[int]:
    """Verify every edge's partner ring is a valid cycle and strictly CCW for 3+ planar coedges.

    Returns the list of ring sizes for edges with >= 3 coedges.
    """
    pts = {rid: np.array([float(t[6]), float(t[7]), float(t[8])]) for rid, t in recs.items() if t[1] == "point"}
    verts = {rid: pts[_ref(t[7])] for rid, t in recs.items() if t[1] == "vertex"}
    planes = {
        rid: (np.array([float(t[6]), float(t[7]), float(t[8])]), np.array([float(t[9]), float(t[10]), float(t[11])]))
        for rid, t in recs.items()
        if t[1] == "plane-surface"
    }
    coedges = {
        rid: dict(
            nxt=_ref(t[6]),
            prv=_ref(t[7]),
            partner=_ref(t[8]),
            edge=_ref(t[9]),
            sense=t[10],
            loop=_ref(t[11]),
        )
        for rid, t in recs.items()
        if t[1] == "coedge"
    }
    loops = {rid: _ref(t[8]) for rid, t in recs.items() if t[1] == "loop"}

    nonmanifold_ring_sizes: list[int] = []
    for eid, etoks in recs.items():
        if etoks[1] != "edge":
            continue
        first_ce = _ref(etoks[10])
        ring: list[int] = []
        cur = first_ce
        while cur != -1 and cur not in ring:
            ring.append(cur)
            cur = coedges[cur]["partner"]
        assert len(ring) >= 2
        assert cur == first_ce, f"Partner ring on edge {eid} is not a closed cycle"

        if len(ring) < 3:
            continue
        nonmanifold_ring_sizes.append(len(ring))

        # For straight edges with all planar incident faces, assert strictly ascending CCW angle
        cid = _ref(etoks[11])
        if recs[cid][1] != "straight-curve":
            continue
        v0, v1 = verts[_ref(etoks[6])], verts[_ref(etoks[8])]
        axis = v1 - v0
        axis = axis / np.linalg.norm(axis)

        inwards = []
        all_planar = True
        for ce_id in ring:
            ce = coedges[ce_id]
            fid = loops[ce["loop"]]
            sid = _ref(recs[fid][10])
            if sid not in planes:
                all_planar = False
                break
            snorm = planes[sid][1]
            fnorm = snorm if recs[fid][11] == "forward" else -snorm
            ctan = axis if ce["sense"] == "forward" else -axis
            inw = np.cross(fnorm, ctan)
            inw = inw / np.linalg.norm(inw)
            inwards.append(inw)

        if not all_planar:
            continue

        ref_u = inwards[0]
        ref_v = np.cross(axis, ref_u)
        angles = [math.degrees(math.atan2(float(np.dot(w, ref_v)), float(np.dot(w, ref_u)))) % 360.0 for w in inwards]
        # angles[0] == 0.0; subsequent angles must strictly increase in (0, 360)
        assert abs(angles[0]) < 1e-6 or abs(angles[0] - 360.0) < 1e-6
        for a, b in zip(angles[1:], angles[2:]):
            assert a < b - 1e-3, f"Non-manifold edge {eid} coedges out of CCW order: {angles}"

    return nonmanifold_ring_sizes


def test_2cell_box_cellular_sat():
    bk = select_backend("adacpp")
    b1 = _shift(bk, bk.make_box(0.5, 1.0, 1.0), 0.25, 0.5, 0.5)
    b2 = _shift(bk, bk.make_box(0.5, 1.0, 1.0), 0.75, 0.5, 0.5)
    nm = bk.non_manifold_merge([b1, b2], tolerance=1e-6, glue=True)

    sw = shape_to_cellular_sat(bk, nm, unit="m")
    header, recs = _parse_sat_records(sw.to_str())

    assert header[0].startswith("2000 ")
    assert header[2].startswith("1 ")
    _verify_ct_invariants(recs, expected_cells=2, expected_shared_faces=1, expected_boundary_faces=10)

    ring_sizes = _verify_radial_partner_rings_ccw(recs)
    assert sorted(ring_sizes) == [3, 3, 3, 3]


def test_4cell_box_4coedge_radial_ring():
    bk = select_backend("adacpp")
    q1 = _shift(bk, bk.make_box(0.5, 0.5, 1.0), 0.25, 0.25, 0.5)
    q2 = _shift(bk, bk.make_box(0.5, 0.5, 1.0), 0.75, 0.25, 0.5)
    q3 = _shift(bk, bk.make_box(0.5, 0.5, 1.0), 0.25, 0.75, 0.5)
    q4 = _shift(bk, bk.make_box(0.5, 0.5, 1.0), 0.75, 0.75, 0.5)
    nm = bk.non_manifold_merge([q1, q2, q3, q4], tolerance=1e-6, glue=True)

    sw = shape_to_cellular_sat(bk, nm, unit="m")
    _, recs = _parse_sat_records(sw.to_str())

    _verify_ct_invariants(recs, expected_cells=4, expected_shared_faces=4, expected_boundary_faces=16)

    ring_sizes = _verify_radial_partner_rings_ccw(recs)
    assert ring_sizes.count(4) == 1, f"Expected 1 central 4-coedge edge, got {ring_sizes}"
    assert ring_sizes.count(3) == 12, f"Expected 12 T-junction 3-coedge edges, got {ring_sizes}"


def test_2cell_curved_cylinder_sat():
    bk = select_backend("adacpp")
    cyl = bk.make_cylinder(0.5, 1.0)
    # Split along y=0 (passes through OCCT cylinder seam at x=+R, y=0) -> 2 half-cylinders
    c1, c2 = bk.split_by_plane(cyl, (0.0, 0.0, 0.0), (0.0, 1.0, 0.0))
    nm = bk.non_manifold_merge([c1, c2], tolerance=1e-6, glue=True)

    sw = shape_to_cellular_sat(bk, nm, unit="m")
    _, recs = _parse_sat_records(sw.to_str())

    _verify_ct_invariants(recs, expected_cells=2, expected_shared_faces=1, expected_boundary_faces=6)

    cone_ids = {rid for rid, t in recs.items() if t[1] == "cone-surface"}
    ell_ids = {rid for rid, t in recs.items() if t[1] == "ellipse-curve"}
    assert len(cone_ids) == 2
    assert len(ell_ids) == 4

    # Both convex outer half-cylinders must have forward sense on cone-surface (outward radial normal)
    for rid, t in recs.items():
        if t[1] == "face" and _ref(t[10]) in cone_ids:
            assert t[11] == "forward"
            assert t[12] == "single"


def test_2cell_multiloop_hole_sat():
    bk = select_backend("adacpp")
    b1 = _shift(bk, bk.make_box(0.5, 1.0, 1.0), 0.25, 0.5, 0.5)
    b2 = _shift(bk, bk.make_box(0.5, 1.0, 1.0), 0.75, 0.5, 0.5)
    hole = _shift(bk, bk.make_cylinder(0.12, 1.4), 0.25, 0.5, -0.2)
    b1_holed = bk.boolean(BoolOpEnum.DIFFERENCE, b1, hole)
    nm = bk.non_manifold_merge([b1_holed, b2], tolerance=1e-6, glue=True)

    sw = shape_to_cellular_sat(bk, nm, unit="m")
    _, recs = _parse_sat_records(sw.to_str())

    _verify_ct_invariants(recs, expected_cells=2, expected_shared_faces=1, expected_boundary_faces=11)

    # Multi-loop faces: top and bottom planar faces of cell 1 + cylindrical hole face (2 loops, no seam edge)
    multi_loop_faces = []
    for fid, ft in recs.items():
        if ft[1] != "face":
            continue
        lid = _ref(ft[7])
        n_loops = 0
        while lid != -1:
            n_loops += 1
            lid = _ref(recs[lid][6])
        if n_loops > 1:
            multi_loop_faces.append((fid, recs[_ref(ft[10])][1], ft[11], n_loops))

    assert len(multi_loop_faces) == 3
    surf_kinds = sorted(k for _, k, _, _ in multi_loop_faces)
    assert surf_kinds == ["cone-surface", "plane-surface", "plane-surface"]
    # Concave cylindrical hole face must be reversed (normal pointing into hole = outward from solid)
    cyl_entries = [entry for entry in multi_loop_faces if entry[1] == "cone-surface"]
    assert cyl_entries[0][2] == "reversed"

    # Closed circular edges on the hole must use unbounded 'I I' on ellipse-curve and start==end vertex
    closed_edges = [eid for eid, et in recs.items() if et[1] == "edge" and _ref(et[6]) == _ref(et[8])]
    assert len(closed_edges) == 2
    for eid in closed_edges:
        ctoks = recs[_ref(recs[eid][11])]
        assert ctoks[1] == "ellipse-curve"
        assert ctoks[-3:-1] == ["I", "I"]


def test_disconnected_cell_lumps_and_mm_unit(tmp_path: Path):
    bk = select_backend("adacpp")
    a1 = _shift(bk, bk.make_box(0.5, 1.0, 1.0), 0.25, 0.5, 0.5)
    a2 = _shift(bk, bk.make_box(0.5, 1.0, 1.0), 0.75, 0.5, 0.5)
    b1 = _shift(bk, bk.make_box(0.5, 1.0, 1.0), 5.25, 0.5, 0.5)
    b2 = _shift(bk, bk.make_box(0.5, 1.0, 1.0), 5.75, 0.5, 0.5)
    nm = bk.non_manifold_merge([a1, a2, b1, b2], tolerance=1e-6, glue=True)

    out_sat = tmp_path / "two_lumps.sat"
    rec = export_cellular_sat(bk, nm, out_sat, unit="mm")
    assert rec["ok"] is True
    assert rec["cells"] == 4
    assert rec["shared_internal_faces"] == 2
    assert rec["boundary_faces"] == 20

    header, recs = _parse_sat_records(out_sat.read_text(encoding="utf-8"))
    assert header[2].startswith("1000 ")
    _verify_ct_invariants(
        recs,
        expected_cells=4,
        expected_shared_faces=2,
        expected_boundary_faces=20,
        expected_lumps=2,
    )


def test_export_nonmanifold_partition_with_sat_path(tmp_path: Path):
    from ada.fem.hexpipe.geom.facade import Kernel
    from ada.fem.hexpipe.report.step import export_nonmanifold_partition

    kernel = Kernel("adacpp")
    bk = kernel.backend
    b1 = _shift(bk, bk.make_box(0.5, 1.0, 1.0), 0.25, 0.5, 0.5)
    b2 = _shift(bk, bk.make_box(0.5, 1.0, 1.0), 0.75, 0.5, 0.5)
    sat_out = tmp_path / "partition.sat"
    res = export_nonmanifold_partition(
        kernel,
        {"c1": bk.serialize(b1), "c2": bk.serialize(b2)},
        sat_path=sat_out,
        unit="m",
    )
    assert res["ok"] is True
    assert res["sat"] is not None
    assert res["sat"]["cells"] == 2
    assert res["sat"]["shared_internal_faces"] == 1
    assert sat_out.exists()
    _, recs = _parse_sat_records(sat_out.read_text(encoding="utf-8"))
    _verify_ct_invariants(recs, expected_cells=2, expected_shared_faces=1, expected_boundary_faces=10)
