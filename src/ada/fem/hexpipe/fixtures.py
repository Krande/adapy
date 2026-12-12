"""Synthetic multi-plate joints (made-up geometry, metres) used as gate tests and demos.

Built solely from plain :class:`~ada.fem.hexpipe.models.PlateSpec` data and, for the tapered
cutter, :class:`~ada.fem.hexpipe.geom.facade.Kernel` (no gmsh or direct kernel imports).
"""

from __future__ import annotations

import numpy as np

from ada.geom.booleans import BoolOpEnum

from .geom.facade import Kernel
from .models import PlateSpec

X, Y, Z = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)
NX, NY, NZ = (-1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, -1.0)


def rect(w: float, h: float, x0: float = 0.0, y0: float = 0.0) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h))


def circle(cx: float, cy: float, r: float) -> tuple[tuple[float, ...], ...]:
    """A circular hole as four quarter arcs (corners with ``r < 0`` are arc centres)."""
    c = (cx, cy, -r)
    return ((cx + r, cy), c, (cx, cy + r), c, (cx - r, cy), c, (cx, cy - r), c)


def stiffened_panel() -> list[PlateSpec]:
    """A deck plate with a T-stiffener (web + flange) along it and a transverse bracket."""
    deck = PlateSpec("deck", (0.0, 0.0, 0.0), X, Z, 0.020, rect(1.2, 0.8), z_offset=-0.020)
    web = PlateSpec("web", (0.1, 0.4 + 0.006, 0.0), X, NY, 0.012, ((0.0, 0.0), (0.9, 0.0), (0.9, 0.25), (0.0, 0.25)))
    flange = PlateSpec("flange", (0.1, 0.4 - 0.075, 0.25), X, Z, 0.016, rect(0.9, 0.15))
    bracket = PlateSpec("bracket", (0.55 - 0.005, 0.4 + 0.006, 0.0), Y, X, 0.010, ((0.0, 0.0), (0.3, 0.0), (0.0, 0.2)))
    return [deck, web, flange, bracket]


def gusset_brace() -> list[PlateSpec]:
    """A chord flange with a filleted gusset + bolt hole and a 45-degree brace doubler."""
    chord = PlateSpec("chord", (0.0, 0.0, 0.0), X, Z, 0.025, rect(1.0, 0.4, 0.0, -0.2), z_offset=-0.025)
    gx = ((0.15, 0.0), (0.85, 0.0), (0.85, 0.12, 0.15), (0.5, 0.45), (0.15, 0.12, 0.15))
    gusset = PlateSpec("gusset", (0.0, 0.006, 0.0), X, NY, 0.012, gx, holes=(circle(0.5, 0.2, 0.03),))
    c45 = 0.5**0.5
    doubler = PlateSpec("doubler", (0.30, 0.006, 0.17), (c45, 0.0, c45), Y, 0.012, rect(0.25, 0.08, 0.0, -0.04))
    return [chord, gusset, doubler]


def tube_stub() -> list[PlateSpec]:
    """A base plate with a square hollow stub (four walls meeting in a closed ring)."""
    base = PlateSpec("base", (0.0, 0.0, 0.0), X, Z, 0.020, rect(0.8, 0.8), z_offset=-0.020)
    a, t, h = 0.3, 0.012, 0.4
    lo = 0.4 - a / 2
    walls = [
        PlateSpec("wall_s", (lo, lo, 0.0), X, Y, t, ((0.0, 0.0), (a, 0.0), (a, -h), (0.0, -h))),
        PlateSpec("wall_n", (lo, lo + a - t, 0.0), X, Y, t, ((0.0, 0.0), (a, 0.0), (a, -h), (0.0, -h))),
        PlateSpec("wall_w", (lo, lo + t, 0.0), Y, X, t, ((0.0, 0.0), (a - 2 * t, 0.0), (a - 2 * t, h), (0.0, h))),
        PlateSpec(
            "wall_e", (lo + a - t, lo + t, 0.0), Y, X, t, ((0.0, 0.0), (a - 2 * t, 0.0), (a - 2 * t, h), (0.0, h))
        ),
    ]
    return [base, *walls]


def _wedge_cutter(kernel: Kernel, x0: float, x1: float, y0: float, y1: float, z_lo: float, z_hi: float) -> str:
    """BREP text of a wedge removing the top of a plate from ``z_hi`` at ``x0`` down to ``z_lo``
    at ``x1``, plus the flat step beyond ``x1``."""
    bk = kernel.backend
    pts = [
        (x0, y0, z_hi),
        (x1, y0, z_lo),
        (x1, y0, z_hi + 0.05),
        (x0, y0, z_hi + 0.05),
    ]
    loop = [(pts[i], pts[(i + 1) % 4]) for i in range(4)]
    face = bk.face_from_loops([loop])
    wedge = bk.extrude(face, (0.0, y1 - y0, 0.0))
    m = np.eye(4)
    m[:3, 3] = [x1 + 0.5, 0.5 * (y0 + y1), z_lo + 0.05]
    tail = bk.transform(bk.make_box(1.0, y1 - y0, 0.1), m)
    combined = bk.fuse_unify(wedge, tail) or bk.boolean(BoolOpEnum.UNION, wedge, tail)
    solids = bk.solids(combined) or [combined]
    return kernel.cells_to_brep(solids) if len(solids) > 1 else bk.serialize(solids[0])


def tapered_splice(kernel: Kernel | None = None) -> list[PlateSpec]:
    """A 30 mm plate thinned to 20 mm by a 1:4 taper (a cutter), with a stiffener across the taper."""
    k = kernel if kernel is not None else Kernel()
    t, t2 = 0.030, 0.020
    cutter = _wedge_cutter(k, 0.40, 0.40 + 4 * (t - t2), -0.1, 0.7, t2, t)
    plate = PlateSpec("plate", (0.0, 0.0, 0.0), X, Z, t, rect(1.0, 0.6), cutters=(cutter,))
    stiff = PlateSpec("stiffener", (0.6, 0.3 + 0.006, t2), X, NY, 0.012, rect(0.3, 0.15))
    return [plate, stiff]


GATE_CASES = ("stiffened_panel", "gusset_brace", "tube_stub", "tapered_splice")


def gate_case(name: str, kernel: Kernel | None = None) -> list[PlateSpec]:
    """Return the ``PlateSpec`` list of one synthetic gate case by name."""
    if name == "stiffened_panel":
        return stiffened_panel()
    if name == "gusset_brace":
        return gusset_brace()
    if name == "tube_stub":
        return tube_stub()
    if name == "tapered_splice":
        return tapered_splice(kernel)
    raise KeyError(f"unknown gate case: {name!r} (one of {GATE_CASES})")
