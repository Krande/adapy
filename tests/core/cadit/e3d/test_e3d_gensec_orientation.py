"""Round trip of a beam's orientation through the E3D macro: the GENSEC lines the writer emits,
turned into E3D's section frame and profile by E3D's own convention (implemented here), must put
the profile exactly where adapy draws it.

E3D's convention, as the POINSP's WTRANS rows give it on exported members:

- Z runs from the first POINSP to the second; Y is the SPINE's YDIR made square to Z and turned by
  BANG (Y = cos(b) Y0 - sin(b) X0); X = Y x Z.
- LMIRR mirrors the profile in X, and an L / R justification line goes with it.
- The catalogue outline, LMIRR false: an angle's flange is at -Y reaching to +X, a bulb flat's bulb
  at +Y reaching to +X, a channel's web at -X with its flanges to +X.
"""

from __future__ import annotations

import math
import re

import numpy as np
import pytest

import ada
from ada.api.beams.geom_beams import straight_beam_frame
from ada.cadit.e3d.write_mac import E3DWriter, gensec_orientation
from ada.sections.categories import BaseTypes
from ada.sections.profiles import build_section_profile

_AXES = {
    "E": np.array([1.0, 0, 0]),
    "W": np.array([-1.0, 0, 0]),
    "N": np.array([0, 1.0, 0]),
    "S": np.array([0, -1.0, 0]),
    "U": np.array([0, 0, 1.0]),
    "D": np.array([0, 0, -1.0]),
}
_ORI = re.compile(r"^([ENWSUD])(?:(\d+)([ENWS]))?(?:(\d+)([UD]))?$")


def _direction(text: str) -> np.ndarray:
    """An E3D direction as the writer spells it (``U``, ``W``, ``E45N``, ``N45W30U``): each
    ``<angle><axis>`` turns the direction so far that many degrees towards that axis."""
    m = _ORI.match(text.strip())
    assert m, f"not a direction: {text!r}"
    v = _AXES[m.group(1)]
    for ang, ax in ((m.group(2), m.group(3)), (m.group(4), m.group(5))):
        if ang:
            a = math.radians(float(ang))
            v = math.cos(a) * v + math.sin(a) * _AXES[ax]
    return v / np.linalg.norm(v)


def _enu(text: str) -> np.ndarray:
    m = re.match(r"E (-?[\d.]+)mm N (-?[\d.]+)mm U (-?[\d.]+)mm", text.strip())
    return np.array([float(m.group(i)) for i in (1, 2, 3)]) / 1000.0


def _gensec(pml: str) -> dict:
    """The orientation-bearing lines of one GENSEC block."""
    g = {"bang": 0.0, "lmirr": False, "poinsp": []}
    in_spine = False
    for line in pml.splitlines():
        word, _, rest = line.strip().partition(" ")
        key = word.upper()
        if key == "NEW" and rest.upper() == "SPINE":
            in_spine = True
        elif key == "GTYPE":
            g["gtype"] = rest.strip()
        elif key == "JUSLINE":
            g["jusl"] = rest.strip().upper()
        elif key in ("BANGLE", "BANG"):
            g["bang"] = float(rest)
        elif key == "LMIRR":
            g["lmirr"] = rest.strip().upper() == "TRUE"
        elif key == "YDIR":
            g["ydir"] = _direction(rest)
        elif key == "POSITION":
            (g["poinsp"] if in_spine else g.setdefault("pos", [])).append(_enu(rest))
    return g


def _e3d_frame(g: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    p1, p2 = g["poinsp"]
    z = (p2 - p1) / np.linalg.norm(p2 - p1)
    y0 = g["ydir"] - np.dot(g["ydir"], z) * z
    y0 /= np.linalg.norm(y0)
    x0 = np.cross(y0, z)
    b = math.radians(g["bang"])
    y = math.cos(b) * y0 - math.sin(b) * x0
    return np.cross(y, z), y, z


def _e3d_outline(gtype: str, uv: np.ndarray) -> np.ndarray:
    """E3D's catalogue outline (LMIRR false) of the profile adapy draws as ``uv``: an angle's is
    adapy's own (flange at -Y to +X), a bulb flat's has the bulb at +Y (to +X)."""
    if gtype == "HP":
        return np.column_stack([uv[:, 0], -uv[:, 1]])
    return uv.copy()


def _jusl_point(jusl: str, xy: np.ndarray, lmirr: bool) -> np.ndarray:
    """The justification line's point in the (mirrored) outline's own coordinates."""
    (x0, y0), (x1, y1) = xy.min(axis=0), xy.max(axis=0)
    if jusl == "NA":
        return xy.mean(axis=0)
    side = {"L": x0, "R": x1, "C": (x0 + x1) / 2}[jusl[0]]
    if lmirr and jusl[0] in "LR":
        side = x1 if jusl[0] == "L" else x0
    height = {"TOP": y1, "BOT": y0, "BOTTOM": y0}[jusl[1:]]
    return np.array([side, height])


def _adapy_world(beam: ada.Beam) -> np.ndarray:
    fr = straight_beam_frame(beam)
    prof = build_section_profile(beam.section, True)
    uv = np.array([(p[0], p[1]) for p in prof.outer_curve.points2d])
    return uv, np.array([fr.origin + u * fr.yvec + v * fr.up for u, v in uv]), fr


_DIRECTIONS = {
    "+X": ((0, 0, 0), (2, 0, 0)),
    "-X": ((2, 0, 0), (0, 0, 0)),
    "+Y": ((0, 0, 0), (0, 2, 0)),
    "-Y": ((0, 2, 0), (0, 0, 0)),
    "+Z": ((0, 0, 0), (0, 0, 2)),
    "-Z": ((0, 0, 2), (0, 0, 0)),
    "XY": ((0, 0, 0), (2, 2, 0)),
    "XZ": ((0, 0, 0), (2, 0, 2)),
}


def _ups(p1, p2) -> list[tuple[float, float, float]]:
    """Up vectors square to the beam: both ways along two axes square to it, and 45 degrees."""
    x = np.subtract(p2, p1, dtype=float)
    x /= np.linalg.norm(x)
    out = []
    for cand in ((0, 0, 1), (0, 0, -1), (1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (-1, 1, 0), (-1, 0, 1)):
        c = np.asarray(cand, dtype=float)
        c /= np.linalg.norm(c)
        if abs(np.dot(c, x)) < 1e-9:
            out.append(tuple(c))
    return out


_CASES = [
    (sec, d, up)
    for sec in ("HP220x10", "HP180x8", "L100x10", "UNP200", "TG300x500x20x32", "IPE300", "SHS200x10")
    for d, (p1, p2) in _DIRECTIONS.items()
    for up in _ups(p1, p2)
]


@pytest.mark.parametrize("sec,direction,up", _CASES)
def test_the_macro_puts_the_profile_where_adapy_draws_it(sec, direction, up):
    p1, p2 = _DIRECTIONS[direction]
    beam = ada.Beam("bm", p1, p2, sec, up=up)
    g = _gensec(E3DWriter().create_beam_pml(beam))
    x, y, z = _e3d_frame(g)
    uv, adapy_pts, fr = _adapy_world(beam)

    if beam.section.type != BaseTypes.ANGULAR:
        # E3D's (X, Y) is adapy's (yvec, up), so the profile is drawn in adapy's plane, either way up
        assert np.allclose(z, fr.xvec, atol=1e-6)
        assert np.allclose(y, fr.up, atol=1e-6), (g["ydir"], fr.up)
        assert np.allclose(x, fr.yvec, atol=1e-6)
        assert not g["lmirr"] and g["bang"] == 0
        return

    xy = _e3d_outline(g["gtype"], uv)
    if g["lmirr"]:
        xy[:, 0] *= -1
    line = _jusl_point(g["jusl"], xy, g["lmirr"])
    e3d_pts = np.array([p1 + (px - line[0]) * x + (py - line[1]) * y for px, py in xy])

    # the same outline, the same way round: equal point sets once the justification is set aside
    e3d_c = e3d_pts - e3d_pts.mean(axis=0)
    ada_c = adapy_pts - adapy_pts.mean(axis=0)
    for p in ada_c:
        assert np.min(np.linalg.norm(e3d_c - p, axis=1)) < 1e-4, (sec, direction, up, g)
    # and the justification line is adapy's profile origin: the web tip at the back of the web
    ada_origin = fr.origin - adapy_pts.mean(axis=0)
    e3d_origin = np.asarray(p1, dtype=float) - e3d_pts.mean(axis=0)
    assert np.allclose(
        ada_origin - np.dot(ada_origin, fr.up) * fr.up, e3d_origin - np.dot(e3d_origin, fr.up) * fr.up, atol=1e-4
    )


@pytest.mark.parametrize(
    "sec,gtype,ydir_sign,lmirr,jusl",
    [
        ("HP220x10", "HP", -1, True, "LBOT"),
        ("L100x10", "L", 1, False, "LTOP"),
        ("L100x10", "LEQ", 1, False, "LTOP"),
        # the catalogue's family decides: an adapy L matched to an E3D angle spelled ANGL
        ("L100x10", "ANGL", 1, False, "LTOP"),
        ("UNP200", "UNP", 1, False, None),
        ("IPE300", "IPE", 1, False, None),
    ],
)
def test_orientation_by_profile_family(sec, gtype, ydir_sign, lmirr, jusl):
    beam = ada.Beam("bm", (0, 0, 0), (1, 0, 0), sec, up=(0, 0, 1))
    ori = gensec_orientation(beam, gtype)
    assert np.allclose(ori.ydir, ydir_sign * np.asarray(beam.up, dtype=float))
    assert ori.lmirr is lmirr and ori.jusline == jusl


def test_a_bulb_flat_is_mirrored_not_rolled():
    pml = E3DWriter().create_beam_pml(ada.Beam("bm", (0, 0, 0), (0, 1, 0), "HP220x10", up=(0, 0, -1)))
    lines = [ln.strip() for ln in pml.splitlines()]
    assert "LMIRR TRUE" in lines and "ydir U" in lines and "JUSLINE LBOT" in lines
    assert not any(ln.lower().startswith("bang") for ln in lines)
