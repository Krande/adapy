"""Which side of its PLOOP plane E3D puts a panel's steel, against where adapy has it.

adapy extrudes a plate from its outline along +normal: the steel is [0, t]. E3D places a PLOOP's
steel by SJUS relative to the panel's Z (ORI): a ...BOT justification has the plane as the bottom
face, steel [0, t] along +Z; a ...TOP one the top face, steel [-t, 0]. (Measured on E3D's own
drawings of hundreds of exported panels; an import written with UTOP showed its deck plates a
whole thickness on the wrong side.) The macro's panel lines, read back through that rule, must land
the steel where adapy draws it -- for plates facing up, down and sideways.
"""

import re

import numpy as np
import pytest

import ada
from ada.cadit.e3d.write_mac import E3DWriter

#: E3D SJUS -> where the steel starts, in thicknesses along the panel's +Z.
E3D_STEEL_FROM = {"BOTT": 0.0, "DBOT": 0.0, "UBOT": 0.0, "TOP": -1.0, "UTOP": -1.0, "DTOP": -1.0}

_DIRS = {"E": (1, 0, 0), "W": (-1, 0, 0), "N": (0, 1, 0), "S": (0, -1, 0), "U": (0, 0, 1), "D": (0, 0, -1)}


def _ori_z(line: str) -> np.ndarray:
    z = re.search(r"Z is (\w+)", line).group(1)
    return np.array(_DIRS[z], dtype=float)


@pytest.mark.parametrize("t", [0.008, 0.0077])
@pytest.mark.parametrize(
    "origin,xdir,normal",
    [
        ((0, 0, 3), (1, 0, 0), (0, 0, 1)),  # deck, steel above
        ((3.9, 0, -1.3), (0, 1, 0), (0, 0, -1)),  # double-bottom plate, steel below
        ((0, 2, 0), (1, 0, 0), (0, -1, 0)),  # wall facing south
    ],
)
def test_panel_steel_is_on_adapy_s_side(origin, xdir, normal, t):
    pl = ada.Plate("p", [(0, 0), (0.65, 0), (0.65, 3.9), (0, 3.9)], t, origin=origin, xdir=xdir, normal=normal)
    mac = E3DWriter().create_plate_pml(pl, name="/P")
    ori = next(line for line in mac.splitlines() if line.startswith("ORI"))
    sjus = re.search(r"^SJUS (\w+)", mac, re.MULTILINE).group(1)
    heig = float(re.search(r"^HEIG ([\d.]+)mm", mac, re.MULTILINE).group(1))
    z = _ori_z(ori)
    start = E3D_STEEL_FROM[sjus] * heig  # mm along the panel's +Z, from the plane
    e3d_steel = sorted([start * z.dot(normal), (start + heig) * z.dot(normal)])
    assert e3d_steel == pytest.approx([0.0, t * 1000]), f"{sjus} with Z {z} puts the steel at {e3d_steel} mm"


_ENU = re.compile(r"E (-?[\d.]+)mm N (-?[\d.]+)mm U (-?[\d.]+)mm")


def test_panel_keeps_its_exact_thickness_and_points():
    """A 7.7 mm plate is a 7.7 mm panel (``HEIG 7.7mm``, not the whole-mm 8), and the panel's
    position and vertices keep their sub-mm coordinates."""
    origin = (1.23456, -0.0004, 2.5)
    pts = [(0, 0), (0.6504, 0), (0.6504, 3.9001), (0, 3.9001)]
    pl = ada.Plate("p", pts, 0.0077, origin=origin, xdir=(1, 0, 0), normal=(0, 0, 1))
    mac = E3DWriter().create_plate_pml(pl, name="/P")

    assert re.search(r"^HEIG 7\.7mm$", mac, re.MULTILINE), mac

    pos = next(line for line in mac.splitlines() if line.startswith("POSITION"))
    got = [float(v) for v in _ENU.search(pos).groups()]
    assert got == pytest.approx([1234.56, -0.4, 2500.0], abs=0.005)

    verts = sorted(tuple(float(v) for v in m.groups()) for m in _ENU.finditer(mac.split("new PLOOP", 1)[1]))
    want = sorted((x * 1000, y * 1000, 0.0) for x, y in pts)
    assert np.allclose(verts, want, atol=0.005), verts


@pytest.mark.parametrize(
    "value,text",
    [(7.7, "7.7"), (8.0, "8"), (7.999999999, "8"), (10.25, "10.25"), (-1300.004, "-1300"), (-0.001, "0"), (0.0, "0")],
)
def test_fmt_mm(value, text):
    from ada.cadit.e3d.write_mac import fmt_mm

    assert fmt_mm(value) == text
