"""The grid nearest-key lookup leaves the written .gnx and Genie XML unchanged.

Beam-edge naming looks each beam end up among the weld's vertex keys and, when
the exact rounded key misses, takes the closest key within the tolerance. That
search used to scan every key; it now goes through a grid. Every beam it names
gets a ``<sat_reference>`` edge name and an ``EDGE`` record in the SAT body, so
any difference in what the search returns shows in the bytes written.

The plates are written un-imprinted (the imprint is switched off), so every
beam is named by the tolerance search whatever CAD backend is installed.

Each model is written twice from the same objects: once with the old linear
scan patched back in (and the spline-surface body formatted per call, as it
was), once with the current code. Writing the same objects twice is
deterministic apart from the zip entry timestamps and the write time in the
``modelData.js`` banner, so that line is blanked and the archive members and
the XML are compared byte for byte.
"""

import re
import zipfile

import numpy as np
import pytest

import ada
from ada.cadit.sat.write import imprint_faces
from ada.cadit.sat.write import sat_entities as se
from ada.cadit.sat.write.from_brep_part import _StoreEdgeMatcher
from ada.cadit.sat.write.write_curved_plate import TopologyWeld, _vkey
from ada.geom import Geometry
from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point
from ada.visit.colors import Color

N = 3  # grid of N x N one-metre flat plates
TOL = 1e-3  # the tolerance beam-edge naming searches with


class _Stats:
    def __init__(self):
        self.misses = 0
        self.hits = 0
        self.ties = 0


def _old_scan(adj, p, tol, stats: _Stats):
    """The linear scan as it was, counting what it saw."""
    a = np.asarray(p, dtype=float)
    best, best_d = None, tol
    dists = []
    for key in adj:
        dist = float(np.linalg.norm(np.asarray(key, dtype=float) - a))
        dists.append(dist)
        if dist <= best_d:
            best, best_d = key, dist
    stats.misses += 1
    if best is not None:
        stats.hits += 1
        if dists.count(best_d) > 1:
            stats.ties += 1
    return best


def _patch_old(monkeypatch, stats: _Stats):
    def weld_nearest(self, adj, p, tol):
        k = _vkey(p, self._conn_nd)
        if k in adj:
            return k
        return _old_scan(adj, p, tol, stats)

    def store_nearest(self, adj, p, tol):
        k = tuple(round(float(c), self.nd) for c in p)
        if k in adj:
            return k
        return _old_scan(adj, p, tol, stats)

    monkeypatch.setattr(TopologyWeld, "_nearest_key", weld_nearest)
    monkeypatch.setattr(_StoreEdgeMatcher, "_nearest", store_nearest)
    monkeypatch.setattr(se.SplineSurface, "subtype", lambda self: self._format_subtype())


# -- a made-up model --------------------------------------------------------------


def _line_edge(p1, p2, pcurve=None):
    d = np.asarray(p2, dtype=float) - np.asarray(p1, dtype=float)
    length = float(np.linalg.norm(d))
    line = geo_cu.Line(Point(*p1), tuple(d / length))
    ec = geo_cu.EdgeCurve(start=Point(*p1), end=Point(*p2), edge_geometry=line, same_sense=True)
    return geo_cu.OrientedEdge(
        start=Point(*p1),
        end=Point(*p2),
        edge_element=ec,
        orientation=True,
        pcurve=pcurve,
        t_start=0.0,
        t_end=length,
    )


def _pcurve(uv0, uv1):
    return geo_cu.Pcurve2dBSpline(
        degree=1, control_points_2d=[list(uv0), list(uv1)], knots=[0.0, 1.0], knot_multiplicities=[2, 2]
    )


_UV = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]


def _face(corners, surface, with_pcurves=False):
    edges = [
        _line_edge(corners[i], corners[(i + 1) % 4], _pcurve(_UV[i], _UV[(i + 1) % 4]) if with_pcurves else None)
        for i in range(4)
    ]
    return geo_su.AdvancedFace(
        bounds=[geo_su.FaceBound(bound=geo_cu.EdgeLoop(edge_list=edges), orientation=True)],
        face_surface=surface,
        same_sense=True,
    )


def _plane():
    return geo_su.Plane(
        position=Axis2Placement3D(location=Point(0.0, 0.0, 0.0), axis=(0.0, 0.0, 1.0), ref_direction=(1.0, 0.0, 0.0))
    )


def _spline(x0, y0, z0):
    pts = [[(x0 + 0.5 * iu, y0 + iv / 3.0, z0) for iv in range(4)] for iu in range(3)]
    return geo_su.BSplineSurfaceWithKnots(
        u_degree=2,
        v_degree=3,
        control_points_list=pts,
        surface_form=geo_su.BSplineSurfaceForm.UNSPECIFIED,
        u_closed=False,
        v_closed=False,
        self_intersect=False,
        u_multiplicities=[3, 3],
        v_multiplicities=[4, 4],
        u_knots=[0.0, 1.0],
        v_knots=[0.0, 1.0],
        knot_spec=geo_cu.KnotType.UNSPECIFIED,
    )


def _tie_point(k_lo: float, k_hi: float) -> float:
    """A coordinate whose computed distance to k_lo and to k_hi is the same float."""
    q = (k_lo + k_hi) / 2
    for _ in range(64):
        d_lo, d_hi = q - k_lo, k_hi - q
        if d_lo == d_hi:
            return q
        q = np.nextafter(q, k_lo if d_lo > d_hi else k_hi)
    raise AssertionError("no equidistant coordinate found")


def _model() -> ada.Assembly:
    p = ada.Part("P")
    for i in range(N):
        for j in range(N):
            p.add_plate(ada.Plate(f"pl_{i}_{j}", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01, origin=(i, j, 0)))
    grey = Color(0.5, 0.5, 0.5)
    # a plane-surfaced curved plate beside the grid, its near edge 0.8 mm off the
    # grid's last line: two weld vertices less than 2 * TOL apart
    gap = 0.0008
    x0 = N + gap
    corners = [(x0, 0.0, 0.0), (x0 + 1.0, 0.0, 0.0), (x0 + 1.0, 1.0, 0.0), (x0, 1.0, 0.0)]
    p.add_plate(ada.PlateCurved("pc_plane", Geometry(1, _face(corners, _plane()), grey), t=0.01))
    # a spline-surfaced curved plate with pcurves, away from the grid
    sc = [(0.0, 0.0, 5.0), (1.0, 0.0, 5.0), (1.0, 1.0, 5.0), (0.0, 1.0, 5.0)]
    p.add_plate(ada.PlateCurved("pc_spline", Geometry(2, _face(sc, _spline(0.0, 0.0, 5.0), True), grey), t=0.01))

    k = 0
    for a in range(N + 1):
        for b in range(N):
            for p1, p2 in (((b, a, 0), (b + 1, a, 0)), ((a, b, 0), (a, b + 1, 0))):
                p1, p2 = [float(c) for c in p1], [float(c) for c in p2]
                if k % 5 == 1:
                    p2[1] += 0.0004  # well inside TOL
                elif k % 5 == 3:
                    p2[0] += TOL  # at the tolerance
                elif k % 5 == 4:
                    p1[2] -= 1.5 * TOL  # beyond it
                p.add_beam(ada.Beam(f"st_{k}", p1, p2, "HP200x10"))
                k += 1
    # two beams ending between the grid's last line and the curved plate's edge,
    # at the same computed distance from both vertices
    xq = _tie_point(float(N), round(x0, 5))
    p.add_beam(ada.Beam("tie_0", (float(N), -1.0, 0.0), (xq, 0.0, 0.0), "HP200x10"))
    p.add_beam(ada.Beam("tie_1", (xq, 1.0, 0.0), (xq, 2.0, 0.0), "HP200x10"))
    # free beams: neither end on a plate
    for f in range(4):
        p.add_beam(ada.Beam(f"fb_{f}", (0.3 + f, 0.4, 3.0), (0.9 + f, 0.4, 3.0), "HP200x10"))
    return ada.Assembly("A") / p


_WRITE_TIME = re.compile(rb"(wrote this workspace ).*?(\r?\n)")


def _members(path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as z:
        members = {n: z.read(n) for n in z.namelist()}
    banner, n = _WRITE_TIME.subn(rb"\1<time>\2", members["modelData.js"], count=1)
    assert n == 1
    members["modelData.js"] = banner
    return members


@pytest.fixture(autouse=True)
def _no_imprint(monkeypatch):
    monkeypatch.setattr(imprint_faces, "imprint_advanced_faces", lambda *args, **kwargs: None)
    # the XML header stamps the write time; two writes must still compare equal
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")


def _write(model, out, stats=None):
    out.mkdir()
    with pytest.MonkeyPatch.context() as mp:
        if stats is not None:
            _patch_old(mp, stats)
        gnx = model.to_gnx(out / "m.gnx")
        xml = model.to_genie_xml(out / "m.xml")
    return _members(gnx), xml.read_bytes()


def test_weld_naming_output_is_unchanged(tmp_path):
    model = _model()
    stats = _Stats()
    old_gnx, old_xml = _write(model, tmp_path / "old", stats=stats)
    new_gnx, new_xml = _write(model, tmp_path / "new")

    # the tolerance search ran, found and missed keys, and hit a tie
    assert stats.hits > 0 and stats.misses > stats.hits
    assert stats.ties > 0
    assert b"<sat_reference>" in new_xml and b"pcurve" in new_gnx["acisGeometry.sat"]

    assert new_gnx == old_gnx
    assert new_xml == old_xml


def test_store_naming_output_is_unchanged(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    model = ada.from_gnx(_model().to_gnx(src / "m.gnx"), build_topology_store=True)
    assert getattr(model, "_topology_store", None) is not None

    stats = _Stats()
    old_gnx, old_xml = _write(model, tmp_path / "old", stats=stats)
    new_gnx, new_xml = _write(model, tmp_path / "new")

    assert stats.hits > 0 and stats.misses > stats.hits
    assert new_gnx == old_gnx
    assert new_xml == old_xml
