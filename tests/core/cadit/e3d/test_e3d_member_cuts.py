"""Member cuts in the E3D macro (``beam_boolean``): a beam's cuts as negative primitives that cut its
GENSEC -- under a TMPL of a FIXING on the member's datum chain, with ``NAPP 2`` -- placed in world
coordinates and turned in the FIXING's frame."""

from __future__ import annotations

import re

import numpy as np
import pytest

import ada
from ada.cadit.e3d.emitters import member_cut_frame
from ada.cadit.e3d.write_mac import E3DWriter


def _cols(frame):
    return [np.round(frame[:, i], 6).tolist() for i in range(3)]


@pytest.mark.parametrize(
    "start, end, ydir, x, y, z",
    [
        # horizontal along X, up Z: X is -Y
        ((0, 0, 0), (2, 0, 0), (0, 0, 1), (0, -1, 0), (1, 0, 0), (0, 0, 1)),
        # along Y (whatever the member's roll: BANG does not turn the frame): X is +X
        ((0, 0, 0), (0, 2, 0), (0, 0, 1), (1, 0, 0), (0, 1, 0), (0, 0, 1)),
        # inclined 3-4-5 in XZ: Z is the up made square to the member
        ((0, 0, 0), (1.6, 0, 1.2), (0, 0, 1), (0, -1, 0), (0.8, 0, 0.6), (-0.6, 0, 0.8)),
        # vertical, YDIR along X: X is +Y
        ((0, 0, 0), (0, 0, 3), (1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 0, 0)),
    ],
    ids=["horizontal", "along-y", "inclined", "vertical"],
)
def test_the_cut_frame_is_the_member_axis_and_its_squared_ydir(start, end, ydir, x, y, z):
    assert _cols(member_cut_frame(start, end, ydir)) == [list(x), list(y), list(z)]


def _beam_with(*prims, start=(0, 0, 0), end=(2, 0, 0)):
    bm = ada.Beam("bm", start, end, "IPE300", up=(0, 0, 1))
    for p in prims:
        bm.add_boolean(p)
    return bm, ada.Assembly("A") / (ada.Part("P") / [bm])


def _after_gensec(mac: str) -> str:
    return mac.split("new GENSEC /bm")[1]


def test_a_box_cut_is_written_on_the_member_s_datum_chain_cutting_the_gensec():
    bm, model = _beam_with(ada.PrimBox("cut", (0.95, -0.05, -0.05), (1.05, 0.05, 0.05)))
    text = _after_gensec(E3DWriter().write_macro(model))
    chain = ["new JLDATU", "ZDIS 1000mm", "new PLDATU", "POSL NA", "new FIXING", "CUTP U", "new TMPL", "new NBOX"]
    at = [text.index(s) for s in chain]
    assert at == sorted(at)
    nbox = text.split("new NBOX")[1].split("END")[0]
    assert "NAPP 2" in nbox and "OBST 2" in nbox and "LEVE 0 10" in nbox
    assert "POS E 1000mm N 0mm U 0mm WRT /*" in nbox  # its centre, in world coordinates
    # the box's X (world X) is the frame's +Y, its Z (world Z) the frame's Z: Y is then -X
    assert "ORI Y is W and Z is U" in nbox
    assert all(f"{d}LEN 100mm" in nbox for d in "XYZ")
    # ... and back to the member's owner, so the next element is not made inside the template
    assert re.search(r"END\s+/bm\s+END", text)


def test_cylinder_and_extrusion_cuts_are_ncyl_and_nxtr_with_the_same_attributes():
    cyl = ada.PrimCyl("hole", (1.0, -0.1, 0.0), (1.0, 0.1, 0.0), 0.05)
    slot = ada.PrimExtrude("slot", [(-0.15, -0.03), (0.15, -0.03), (0.15, 0.03), (-0.15, 0.03)], 0.2,
                           normal=(0, 1, 0), origin=(0.6, -0.1, 0.0), xdir=(1, 0, 0))  # fmt: skip
    _, model = _beam_with(cyl, slot)
    text = _after_gensec(E3DWriter().write_macro(model))
    assert text.count("new JLDATU") == 1  # one datum chain carries every cut of the member
    ncyl = text.split("new NCYL")[1].split("END")[0]
    assert "NAPP 2" in ncyl and "DIAM 100mm" in ncyl and "HEIG 200mm" in ncyl
    assert "POS E 1000mm N 0mm U 0mm WRT /*" in ncyl
    nxtr = text.split("new NXTR")[1]
    assert "NAPP 2" in nxtr.split("new LOOP")[0] and "POS E 600mm N -100mm U 0mm WRT /*" in nxtr
    assert nxtr.count("new VERT") == 4


def test_a_rolled_member_s_cut_is_turned_in_the_same_frame():
    # along Y, rolled 90 degrees: the FIXING frame is still (X: +X, Y: +Y, Z: +Z)
    bm = ada.Beam("bm", (4, 0, 0), (4, 2, 0), "IPE300", up=(1, 0, 0))
    bm.add_boolean(ada.PrimBox("cut", (4.13, 0.95, -0.02), (4.17, 1.05, 0.02)))
    text = _after_gensec(E3DWriter().write_macro(ada.Assembly("A") / (ada.Part("P") / [bm])))
    nbox = text.split("new NBOX")[1].split("END")[0]
    assert "POS E 4150mm N 1000mm U 0mm WRT /*" in nbox


def test_the_none_convention_leaves_member_cuts_out_and_says_so():
    _, model = _beam_with(ada.PrimBox("cut", (0.95, -0.05, -0.05), (1.05, 0.05, 0.05)))
    mac = E3DWriter(conventions={"beam_boolean": "none"}).write_macro(model)
    assert "new JLDATU" not in mac and "member cuts are not written" in mac
