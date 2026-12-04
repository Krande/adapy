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


@pytest.mark.parametrize(
    "origin,xdir,normal",
    [
        ((0, 0, 3), (1, 0, 0), (0, 0, 1)),  # deck, steel above
        ((3.9, 0, -1.3), (0, 1, 0), (0, 0, -1)),  # double-bottom plate, steel below
        ((0, 2, 0), (1, 0, 0), (0, -1, 0)),  # wall facing south
    ],
)
def test_panel_steel_is_on_adapy_s_side(origin, xdir, normal):
    t = 0.008
    pl = ada.Plate("p", [(0, 0), (0.65, 0), (0.65, 3.9), (0, 3.9)], t, origin=origin, xdir=xdir, normal=normal)
    mac = E3DWriter().create_plate_pml(pl, name="/P")
    ori = next(line for line in mac.splitlines() if line.startswith("ORI"))
    sjus = re.search(r"^SJUS (\w+)", mac, re.MULTILINE).group(1)
    heig = float(re.search(r"^HEIG ([\d.]+)mm", mac, re.MULTILINE).group(1))
    z = _ori_z(ori)
    start = E3D_STEEL_FROM[sjus] * heig  # mm along the panel's +Z, from the plane
    e3d_steel = sorted([start * z.dot(normal), (start + heig) * z.dot(normal)])
    assert e3d_steel == pytest.approx([0.0, t * 1000]), f"{sjus} with Z {z} puts the steel at {e3d_steel} mm"
