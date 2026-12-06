"""Orient a GENSEC from its catalogue entry's own drawing of the section.

WHY NOT BY GTYPE. Two catalogues can draw one GTYPE opposite ways: one draws its bulb flats with the
bulb at the profile's +Y end, another at -Y; one has an ``LBOT`` justification line, another has no
line of that name at all (and E3D then quietly centres the section on its spine). So which YDIR, which
LMIRR and which JUSLINE make E3D draw a profile where adapy does is read from the chosen entry's
drawing -- the catalogue row's ``geometry`` -- not assumed from its GTYPE::

    {"loops": [[[x, y], ...], ...],      # the drawn section, mm, the profile's own unmirrored frame
     "points": {"<pline>": [x, y], ...}, # where each justification line sits, same frame
     "draws_solid": bool}

E3D'S CONVENTION, which the frame above is in: Z runs from the first POINSP to the second, Y is the
SPINE's YDIR made square to Z (turned by BANG, 0 here), X = Y x Z; LMIRR mirrors the profile -- and
its p-lines -- in X; the JUSLINE's point is put on the spine.

adapy places a profile point (u, v) at ``u * yvec + v * up`` (``yvec = up x xvec``). With YDIR
``k * up`` (k = +-1) E3D's (X, Y) is ``k * (yvec, up)``, so a catalogue point (x, y) is drawn at
``(u, v) = k * (m * x, y)``, m = -1 with LMIRR. :func:`fit_profile` tries the four (k, m) and keeps
the one whose drawn outline is lopsided the way adapy's is -- the offset of the area centroid from the
bounding box centre, as a fraction of the box, on both axes, which is what tells a bulb or a flange's
side and end apart and does not care that the catalogue's size differs a little from adapy's. A
symmetric profile ties every way and keeps YDIR ``up`` without LMIRR. The JUSLINE is the p-line
nearest the point of the profile adapy's node line runs through (in the same fractions of the box);
``residual_mm`` is how far from it that line is.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from ada import Beam

#: (k, m) in the order a tie is settled: YDIR up first, LMIRR last.
_CHOICES = ((1, 1), (-1, 1), (1, -1), (-1, -1))
#: Two lopsidedness signatures closer than this (in fractions of the box) are one.
_TIE = 0.02
#: A p-line this much (mm) further than the nearest one still wins when it is the beam's own.
_PREFER_MM = 0.5


@dataclass(frozen=True)
class CatalogueDrawing:
    """A catalogue entry's drawing of a section (see the module docstring), in mm."""

    loops: tuple[np.ndarray, ...]
    points: dict[str, np.ndarray]
    draws_solid: bool | None = None

    @classmethod
    def from_dict(cls, raw) -> "CatalogueDrawing | None":
        """None for anything that is not a drawing (no dict, or neither loops nor points)."""
        if not isinstance(raw, dict):
            return None
        loops = []
        for loop in raw.get("loops") or ():
            try:
                arr = np.asarray([[float(p[0]), float(p[1])] for p in loop], dtype=float)
            except (TypeError, ValueError, IndexError):
                continue
            if len(arr) >= 3:
                loops.append(arr)
        points = {}
        for k, p in (raw.get("points") or {}).items():
            try:
                points[str(k)] = np.asarray([float(p[0]), float(p[1])], dtype=float)
            except (TypeError, ValueError, IndexError):
                continue
        if not loops and not points and raw.get("draws_solid") is None:
            return None
        ds = raw.get("draws_solid")
        return cls(tuple(loops), points, None if ds is None else bool(ds))


@dataclass(frozen=True)
class ProfileFit:
    """What :func:`fit_profile` chose: YDIR is ``up_sign * beam.up``."""

    up_sign: int
    lmirr: bool
    jusline: str | None
    residual_mm: float | None
    cost: float


def _shape(loops) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """(area centroid, box centre, box size) of ``loops`` taken together, or None without area."""
    pts = np.vstack(loops)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    total, acc = 0.0, np.zeros(2)
    for loop in loops:
        x, y = loop[:, 0], loop[:, 1]
        x1, y1 = np.roll(x, -1), np.roll(y, -1)
        cross = x * y1 - x1 * y
        a = cross.sum() / 2.0
        if abs(a) < 1e-12:
            continue
        c = np.array([((x + x1) * cross).sum(), ((y + y1) * cross).sum()]) / (6.0 * a)
        total += abs(a)
        acc += abs(a) * c
    if total <= 0:
        return None
    return acc / total, (lo + hi) / 2.0, hi - lo


def _fractions(v: np.ndarray, centre: np.ndarray, size: np.ndarray) -> np.ndarray:
    return np.array([(v[i] - centre[i]) / size[i] if size[i] > 1e-12 else 0.0 for i in range(2)])


def adapy_profile(beam: Beam) -> tuple[list[np.ndarray], np.ndarray] | None:
    """adapy's drawn outline of ``beam`` in its profile coordinates (u along yvec, v along up, metres)
    and the (u, v) its node line runs through; None for a section with no outline."""
    from ada.api.beams.geom_beams import straight_beam_frame
    from ada.sections.profiles import build_section_profile

    try:
        frame = straight_beam_frame(beam)
        prof = build_section_profile(beam.section, True)
        curve = prof.outer_curve
        pts = curve.points2d if curve is not None else None
    except Exception:  # noqa: BLE001 - a section adapy cannot outline is oriented by the fallback
        return None
    if pts is None or len(pts) < 3:
        return None
    uv = np.asarray([(float(p[0]), float(p[1])) for p in pts], dtype=float)
    d = np.asarray(beam.n1.p, dtype=float) - np.asarray(frame.origin, dtype=float)
    node = np.array([float(np.dot(d, frame.yvec)), float(np.dot(d, frame.up))])
    return [uv], node


def spine_points(beam: Beam, drawing: CatalogueDrawing, fit: ProfileFit) -> tuple[np.ndarray, np.ndarray] | None:
    """Where the spine runs (both ends, model units) so that E3D, putting ``fit.jusline``'s p-line on it,
    draws ``drawing`` where adapy draws ``beam`` -- the node points themselves when that p-line is where
    adapy's node line runs, moved by the rest when it is not (an explicit ``e1`` / ``e2``, a line the
    catalogue has no p-line for). None without a JUSLINE or an outline to place it by.

    Per end: adapy's node point in the profile's (u, v) is placed in the drawn box by its fractions,
    as :func:`fit_profile` does, giving the catalogue point ``target`` that must land on the node line.
    E3D puts the p-line point ``P`` on the spine, so the spine runs through the node point plus
    ``P - target`` drawn back into (yvec, up) -- measured from the profile's own origin, so an offset
    along the member moves the spine with the solid."""
    from ada.api.beams.geom_beams import straight_beam_frame
    from ada.base.units import Units

    if fit.jusline is None or fit.jusline not in drawing.points or not drawing.loops:
        return None
    mine = adapy_profile(beam)
    if mine is None:
        return None
    a_shape = _shape(mine[0])
    k, m = fit.up_sign, (-1 if fit.lmirr else 1)
    drawn_shape = _shape([np.column_stack([k * m * lp[:, 0], k * lp[:, 1]]) for lp in drawing.loops])
    if a_shape is None or drawn_shape is None:
        return None
    frame = straight_beam_frame(beam)
    per_mm = 1000.0 if beam.units == Units.M else 1.0  # the drawing is in mm
    p = drawing.points[fit.jusline]
    p_drawn = np.array([k * m * p[0], k * p[1]])
    out = []
    for node_p, origin in ((beam.n1.p, frame.origin), (beam.n2.p, frame.end)):
        d = np.asarray(node_p, dtype=float) - np.asarray(origin, dtype=float)
        node = np.array([float(np.dot(d, frame.yvec)), float(np.dot(d, frame.up))])
        f = _fractions(node, a_shape[1], a_shape[2])
        du, dv = (p_drawn - (drawn_shape[1] + f * drawn_shape[2])) / per_mm
        out.append(np.asarray(origin, dtype=float) + (node[0] + du) * frame.yvec + (node[1] + dv) * frame.up)
    return out[0], out[1]


def fit_profile(beam: Beam, drawing: CatalogueDrawing, preferred_jusline: str | None = None) -> ProfileFit | None:
    """The YDIR sign, LMIRR and JUSLINE that make E3D draw ``drawing`` where adapy draws ``beam``, or
    None when either side has no outline to compare."""
    if not drawing.loops:
        return None
    mine = adapy_profile(beam)
    if mine is None:
        return None
    ada_loops, node = mine
    a_shape, c_shape = _shape(ada_loops), _shape(list(drawing.loops))
    if a_shape is None or c_shape is None:
        return None
    a_sig = _fractions(a_shape[0], a_shape[1], a_shape[2])

    scored = []
    for k, m in _CHOICES:
        drawn = [np.column_stack([k * m * lp[:, 0], k * lp[:, 1]]) for lp in drawing.loops]
        s = _shape(drawn)
        cost = float(np.abs(_fractions(s[0], s[1], s[2]) - a_sig).sum())
        scored.append((cost, k, m, s))
    best_cost = min(c for c, *_ in scored)
    cost, k, m, drawn_shape = next(t for t in scored if t[0] <= best_cost + _TIE)

    jusline = residual = None
    if drawing.points:
        # adapy's node line as a fraction of its box, placed in the drawn box, then back into the
        # catalogue's own (unmirrored) frame: drawn (u, v) = k * (m * x, y).
        f = _fractions(node, a_shape[1], a_shape[2])
        target_uv = drawn_shape[1] + f * drawn_shape[2]
        target = np.array([target_uv[0] / (k * m), target_uv[1] / k])
        dist = {name: float(np.linalg.norm(p - target)) for name, p in drawing.points.items()}
        jusline = min(dist, key=lambda n: (dist[n], n))
        if preferred_jusline in dist and dist[preferred_jusline] <= dist[jusline] + _PREFER_MM:
            jusline = preferred_jusline
        residual = dist[jusline]
    return ProfileFit(up_sign=k, lmirr=m < 0, jusline=jusline, residual_mm=residual, cost=cost)
