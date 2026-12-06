"""Round trip of a beam's orientation through the E3D macro.

The GENSEC lines the writer emits are turned into what E3D draws -- by E3D's convention, implemented
here, and the CATALOGUE ENTRY'S OWN DRAWING of the section (its outline and where each p-line sits)
-- and that must be exactly where adapy draws the beam: the same outline, the same way round, the
same place across the spine.

E3D's convention (the POINSP's WTRANS rows on exported members):

- Z runs from the first POINSP to the second; Y is the SPINE's YDIR made square to Z and turned by
  BANG (Y = cos(b) Y0 - sin(b) X0); X = Y x Z.
- LMIRR mirrors the profile, and its p-lines, in X.
- The JUSLINE's point of the (mirrored) profile is put on the spine. A JUSLINE the catalogue has
  no p-line of is a failure here (E3D quietly centres the section instead).

The catalogues are synthetic and come in every handedness: the same section drawn as adapy draws
it, upside down, mirrored, and both -- one bulb flat with its bulb at +Y, another at -Y -- and with
two unrelated sets of p-line names, so the writer cannot pass by assuming a convention or a name.
"""

from __future__ import annotations

import math
import re

import numpy as np
import pytest

import ada
from ada.api.beams.geom_beams import straight_beam_frame
from ada.cadit.e3d.write_mac import E3DWriter, gensec_orientation
from ada.sections.profiles import build_section_profile

_AXES = {
    "E": np.array([1.0, 0, 0]),
    "W": np.array([-1.0, 0, 0]),
    "N": np.array([0, 1.0, 0]),
    "S": np.array([0, -1.0, 0]),
    "U": np.array([0, 0, 1.0]),
    "D": np.array([0, 0, -1.0]),
}


def _direction(text: str) -> np.ndarray:
    """An E3D direction (``U``, ``W``, ``E 45 N``, ``N 26.565 W 35.264 U``): each ``<angle> <axis>``
    turns the direction so far that many degrees towards that axis."""
    toks = text.split()
    assert toks and toks[0] in _AXES and len(toks) % 2 == 1, f"not a direction: {text!r}"
    v = _AXES[toks[0]]
    for ang, ax in zip(toks[1::2], toks[2::2]):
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
            g["jusl"] = rest.strip()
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


def _adapy(beam: ada.Beam):
    """adapy's outline (u, v metres), its world points at the start, and the frame."""
    fr = straight_beam_frame(beam)
    prof = build_section_profile(beam.section, True)
    uv = np.array([(p[0], p[1]) for p in prof.outer_curve.points2d])
    return uv, np.array([fr.origin + u * fr.yvec + v * fr.up for u, v in uv]), fr


#: Two unrelated p-line naming schemes over one grid of the section: columns left / centroid /
#: centre / right of its box, rows bottom / centroid / middle / top -- as a catalogue has lines on
#: its box and on its neutral axes.
_NAMES = {
    "lr": (("L", "G", "C", "R"), ("BOT", "NA", "MID", "TOP")),
    "web": (("P", "Q", "W", "S"), ("BF", "NW", "MW", "TW")),
}


def _centroid(xy: np.ndarray) -> np.ndarray:
    x, y = xy[:, 0], xy[:, 1]
    x1, y1 = np.roll(x, -1), np.roll(y, -1)
    c = x * y1 - x1 * y
    a = c.sum() / 2
    return np.array([((x + x1) * c).sum(), ((y + y1) * c).sum()]) / (6 * a)


def _catalogue(beam: ada.Beam, a: int, b: int, names: str, shift=(13.0, -7.0)) -> dict:
    """A catalogue drawing of ``beam``'s section: adapy's outline (mm) as ``(a u, b v)`` -- so a=-1
    is mirrored and b=-1 upside down -- moved off the origin, with p-lines named by ``names``."""
    uv, _, _ = _adapy(beam)
    xy = np.column_stack([a * uv[:, 0], b * uv[:, 1]]) * 1000.0 + np.asarray(shift)
    lo, hi = xy.min(axis=0), xy.max(axis=0)
    g = _centroid(xy)
    cols, rows = (lo[0], g[0], (lo[0] + hi[0]) / 2, hi[0]), (lo[1], g[1], (lo[1] + hi[1]) / 2, hi[1])
    cn, rn = _NAMES[names]
    points = {f"{cn[c]}{rn[r]}": [cols[c], rows[r]] for r in range(4) for c in range(4)}
    return {"loops": [xy.tolist()], "points": points, "draws_solid": True}


def _drawn_by_e3d(g: dict, drawing: dict) -> np.ndarray:
    """Where E3D draws the outline at the start of the member, world metres."""
    assert g["jusl"] in drawing["points"], f"JUSLINE {g['jusl']} is no p-line of the catalogue"
    x, y, _ = _e3d_frame(g)
    m = -1.0 if g["lmirr"] else 1.0
    jx, jy = drawing["points"][g["jusl"]]
    p1 = g["pos"][0] + g["poinsp"][0]
    return np.array([p1 + m * (px - jx) / 1000.0 * x + (py - jy) / 1000.0 * y for px, py in drawing["loops"][0]])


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
    """Up vectors square to the beam: both ways along the axes square to it, 45 degrees, and skew ones
    (the last four) whose E3D directions are no whole number of degrees."""
    x = np.subtract(p2, p1, dtype=float)
    x /= np.linalg.norm(x)
    out = []
    for cand in ((0, 0, 1), (0, 0, -1), (1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (-1, 1, 0), (-1, 0, 1),
                 (0, -7, 1), (0, 1, 3), (1, 0, 3), (-1, 1, 3)):  # fmt: skip
        c = np.asarray(cand, dtype=float)
        c /= np.linalg.norm(c)
        if abs(np.dot(c, x)) < 1e-9:
            out.append(tuple(c))
    return out


#: The handedness of a catalogue: (a, b) for (x, y) = (a u, b v) of adapy's outline.
_HANDS = {"as-adapy": (1, 1), "upside-down": (1, -1), "mirrored": (-1, 1), "rotated": (-1, -1)}
_SECTIONS = ("HP220x10", "HP180x8", "L100x10", "UNP200", "TG300x500x20x32", "IPE300", "SHS200x10")


def _beam(sec, direction, up, at_web_tip: bool) -> ada.Beam:
    p1, p2 = _DIRECTIONS[direction]
    beam = ada.Beam("bm", p1, p2, sec, up=up)
    if at_web_tip:
        # A stated zero offset puts the profile's origin on the node line -- an angle's or a bulb
        # flat's web tip, as a stiffener sits on its plate -- where no offset puts its centroid there.
        beam = ada.Beam("bm", p1, p2, sec, up=up, e1=(0.0, 0.0, 0.0), e2=(0.0, 0.0, 0.0))
    return beam


_CASES = [
    (sec, d, up, hand, names, tip)
    for sec in _SECTIONS
    for d, (p1, p2) in _DIRECTIONS.items()
    for up in _ups(p1, p2)
    for hand in _HANDS
    for names, tip in (("lr", False), ("web", True))
]


@pytest.mark.parametrize("sec,direction,up,hand,names,at_tip", _CASES)
def test_e3d_draws_the_catalogue_profile_where_adapy_draws_the_beam(sec, direction, up, hand, names, at_tip):
    beam = _beam(sec, direction, up, at_tip)
    drawing = _catalogue(beam, *_HANDS[hand], names)
    writer = E3DWriter(beam_geometry_map={beam.section.name: drawing})
    g = _gensec(writer.create_beam_pml(beam))
    assert g["bang"] == 0
    _, adapy_pts, fr = _adapy(beam)
    e3d_pts = _drawn_by_e3d(g, drawing)
    # the same outline, the same way round, in the same place across the member (both at its start
    # plane: compare across, not along)
    plane = lambda p: np.column_stack([p @ fr.yvec, p @ fr.up])  # noqa: E731
    a, e = plane(adapy_pts), plane(e3d_pts)
    for p in a:
        assert np.min(np.linalg.norm(e - p, axis=1)) < 1e-3, (sec, direction, up, hand, g)


@pytest.fixture(params=["centroid", "origin"])
def no_offset_reference(request):
    """``Config().geom_beam_no_offset_reference``, put back as it was afterwards."""
    import os

    from ada.config import Config

    env = "ADA_GEOM_BEAM_NO_OFFSET_REFERENCE"
    before = os.environ.get(env)
    try:
        Config().update_config_globally("geom_beam_no_offset_reference", request.param)
        yield request.param
    finally:
        if before is None:
            os.environ.pop(env, None)
            Config().reload_config()
        else:
            Config().update_config_globally("geom_beam_no_offset_reference", before)


#: The p-line row a beam that states no offset has on its node line, by reference and section (the "lr" rows:
#: BOT, NA = centroid, MID = box middle, TOP). An I's centroid is its middle.
_NO_OFFSET_ROW = {
    "centroid": {"HP220x10": "NA", "L100x10": "NA", "TG300x500x20x32": "NA", "IPE300": "NA"},
    "origin": {"HP220x10": "TOP", "L100x10": "TOP", "TG300x500x20x32": "MID", "IPE300": "MID"},
}


@pytest.mark.parametrize("sec", list(_NO_OFFSET_ROW["centroid"]))
@pytest.mark.parametrize("hand", list(_HANDS))
def test_the_jusline_of_a_beam_with_no_offset_follows_the_config(sec, hand, no_offset_reference):
    beam = ada.Beam("bm", (0, 0, 0), (2, 0, 0), sec, up=(0, 0, 1))
    drawing = _catalogue(beam, *_HANDS[hand], "lr")
    g = _gensec(E3DWriter(beam_geometry_map={sec: drawing}).create_beam_pml(beam))
    # the chosen line is on the row the config puts on the node line
    row = _NO_OFFSET_ROW[no_offset_reference][sec]
    if _HANDS[hand][1] < 0 and row in ("TOP", "BOT"):
        row = "BOT" if row == "TOP" else "TOP"  # an upside-down catalogue has adapy's top as its bottom
    assert drawing["points"][g["jusl"]][1] == pytest.approx(drawing["points"][f"C{row}"][1], abs=0.5), g["jusl"]
    # and E3D draws it where adapy does
    _, adapy_pts, fr = _adapy(beam)
    plane = lambda p: np.column_stack([p @ fr.yvec, p @ fr.up])  # noqa: E731
    a, e = plane(adapy_pts), plane(_drawn_by_e3d(g, drawing))
    for p in a:
        assert np.min(np.linalg.norm(e - p, axis=1)) < 1e-3


@pytest.mark.parametrize("sec, gtype", [("HP220x10", "HP"), ("L100x10", "L")])
def test_the_gtype_fallback_jusline_of_a_beam_with_no_offset_follows_the_config(sec, gtype, no_offset_reference):
    beam = ada.Beam("bm", (0, 0, 0), (2, 0, 0), sec, up=(0, 0, 1))
    g = _gensec(E3DWriter(beam_gtype_map={sec: gtype}).create_beam_pml(beam))
    tip = gensec_orientation(beam, gtype).jusline  # the web tip: the profile origin
    assert g["jusl"] == ("NA" if no_offset_reference == "centroid" else tip)
    # a stated zero offset is the profile origin either way
    stated = ada.Beam("bm", (0, 0, 0), (2, 0, 0), sec, up=(0, 0, 1), e1=(0, 0, 0), e2=(0, 0, 0))
    assert _gensec(E3DWriter(beam_gtype_map={sec: gtype}).create_beam_pml(stated))["jusl"] == tip


def test_the_old_bulb_flat_rule_fails_against_a_catalogue_drawn_the_other_way():
    """The regression this test is for: a GTYPE rule (YDIR -up, LMIRR, LBOT) measured on one
    catalogue put every bulb at the wrong end, and on a line the other catalogue does not have."""
    beam = ada.Beam("bm", (0, 0, 0), (0, 2, 0), "HP220x10", up=(0, 0, -1))
    drawing = _catalogue(beam, 1, 1, "web")
    ori = gensec_orientation(beam, "HP")
    assert ori.jusline not in drawing["points"]
    # the catalogue's drawing decides instead: here it is adapy's own way round
    g = _gensec(E3DWriter(beam_geometry_map={"HP220x10": drawing}).create_beam_pml(beam))
    assert not g["lmirr"] and np.allclose(g["ydir"], beam.up)


def test_a_section_without_a_catalogue_drawing_is_flagged_in_the_header():
    a = ada.Assembly("A") / (ada.Part("P") / ada.Beam("bm", (0, 0, 0), (1, 0, 0), "HP220x10", up=(0, 0, 1)))
    mac = E3DWriter().write_macro(a)
    assert "WARNING: HP220x10" in mac.split("new GENSEC")[0]


def test_an_entry_that_draws_nothing_is_flagged_in_the_header():
    beam = ada.Beam("bm", (0, 0, 0), (1, 0, 0), "TG300x500x20x32", up=(0, 0, 1))
    a = ada.Assembly("A") / (ada.Part("P") / beam)
    mac = E3DWriter(
        beam_geometry_map={"TG300x500x20x32": {"loops": [], "points": {}, "draws_solid": False}}
    ).write_macro(a)
    assert "draws no solid" in mac.split("new GENSEC")[0]


def test_a_jusline_off_the_node_line_moves_the_spine_and_says_so():
    beam = ada.Beam("bm", (0, 0, 0), (1, 0, 0), "SHS200x10", up=(0, 0, 1))
    drawing = _catalogue(beam, 1, 1, "lr")
    for k in [k for k in drawing["points"] if k[0] in "GC" or k[1:] in ("NA", "MID")]:
        del drawing["points"][k]  # nothing on the box's centre lines: the nearest line is a corner
    a = ada.Assembly("A") / (ada.Part("P") / beam)
    mac = E3DWriter(beam_geometry_map={"SHS200x10": drawing}).write_macro(a)
    assert re.search(r"NOTE: SHS200x10 .*a spine runs off its node line", mac)
    # ... 141 mm off, along the box's diagonal, so the box is still drawn where adapy draws it
    g = _gensec(E3DWriter(beam_geometry_map={"SHS200x10": drawing}).create_beam_pml(beam))
    assert np.linalg.norm(g["pos"][0]) == pytest.approx(0.1414, abs=1e-3)
    _, adapy_pts, fr = _adapy(beam)
    plane = lambda p: np.column_stack([p @ fr.yvec, p @ fr.up])  # noqa: E731
    a_, e = plane(adapy_pts), plane(_drawn_by_e3d(g, drawing))
    for p in a_:
        assert np.min(np.linalg.norm(e - p, axis=1)) < 1e-3


def _drawn_at_end(g: dict, drawing: dict) -> np.ndarray:
    """Where E3D draws the outline at the END of the member, world metres."""
    x, y, _ = _e3d_frame(g)
    m = -1.0 if g["lmirr"] else 1.0
    jx, jy = drawing["points"][g["jusl"]]
    p2 = g["pos"][0] + g["poinsp"][1]
    return np.array([p2 + m * (px - jx) / 1000.0 * x + (py - jy) / 1000.0 * y for px, py in drawing["loops"][0]])


#: Explicit offsets along the local y, the local z, both, and at one end only (metres, local).
_OFFSETS = {"y": ((0.05, 0.0), (0.05, 0.0)), "z": ((0.0, 0.05), (0.0, 0.05)), "yz": ((0.05, 0.05), (0.05, 0.05)),
            "one_end": ((0.0, 0.05), (0.0, 0.0))}  # fmt: skip


@pytest.mark.parametrize("sec", ("HP220x10", "L100x10", "TG300x500x20x32", "IPE300", "UNP200", "SHS200x10"))
@pytest.mark.parametrize("direction", ("+X", "XY", "XZ", "+Z"))
@pytest.mark.parametrize("hand", list(_HANDS))
@pytest.mark.parametrize("offset", list(_OFFSETS))
def test_an_explicit_offset_is_drawn_where_adapy_draws_the_beam_at_both_ends(sec, direction, hand, offset):
    # The writer used to put the nearest p-line on the node line and leave the rest: a 50 mm offset
    # was drawn up to 50 mm off. The spine now runs where that p-line must be, end by end.
    p1, p2 = _DIRECTIONS[direction]
    up = _ups(p1, p2)[0]
    probe = ada.Beam("bm", p1, p2, sec, up=up)
    (y1, z1), (y2, z2) = _OFFSETS[offset]
    e1 = tuple(y1 * np.asarray(probe.yvec) + z1 * np.asarray(probe.up))
    e2 = tuple(y2 * np.asarray(probe.yvec) + z2 * np.asarray(probe.up))
    beam = ada.Beam("bm", p1, p2, sec, up=up, e1=e1, e2=e2)
    drawing = _catalogue(beam, *_HANDS[hand], "lr")
    g = _gensec(E3DWriter(beam_geometry_map={beam.section.name: drawing}).create_beam_pml(beam))
    fr = straight_beam_frame(beam)
    uv, _, _ = _adapy(beam)
    plane = lambda p: np.column_stack([p @ fr.yvec, p @ fr.up])  # noqa: E731
    for origin, e3d_pts in ((fr.origin, _drawn_by_e3d(g, drawing)), (fr.end, _drawn_at_end(g, drawing))):
        a = plane(np.array([origin + u * fr.yvec + v * fr.up for u, v in uv]))
        e = plane(e3d_pts)
        for p in a:
            assert np.min(np.linalg.norm(e - p, axis=1)) < 1e-3, (sec, direction, hand, offset, g)


def test_an_inclined_member_s_centroid_shift_is_square_to_it(no_offset_reference):
    # up = global Z is not square to a brace at 30 degrees: the centroid shift of an angle / bulb flat
    # went along it, sliding the member 61 mm along its axis and leaving its centroid 16 mm off the line.
    a, b = math.radians(30), math.radians(20)
    p2 = (2 * math.cos(a) * math.cos(b), 2 * math.cos(a) * math.sin(b), 2 * math.sin(a))
    beam = ada.Beam("bm", (0, 0, 0), p2, "HP200x10", up=(0, 0, 1))
    fr = straight_beam_frame(beam)
    d = np.asarray(fr.origin) - np.asarray(beam.n1.p, dtype=float)
    assert abs(float(d @ fr.xvec)) < 1e-9  # no slide along the member
    uv, _, _ = _adapy(beam)
    centroid = _centroid(uv)
    node = np.array([float(-d @ fr.yvec), float(-d @ fr.up)])
    # the shift is across the depth only (the centroid's height, Cgz), square to the member
    if no_offset_reference == "centroid":
        assert node[1] == pytest.approx(centroid[1], abs=1e-6)
    else:
        assert node[1] == pytest.approx(0.0, abs=1e-6)
    assert node[0] == pytest.approx(0.0, abs=1e-6)


def test_a_tapered_member_is_flagged_as_written_with_its_start_section():
    beam = ada.BeamTapered("bm", (0, 0, 0), (2, 0, 0), "IG600x300x20x30", "IG400x300x20x30", up=(0, 0, 1))
    a = ada.Assembly("A") / (ada.Part("P") / beam)
    mac = E3DWriter().write_macro(a)
    assert "WARNING: tapered IG600x300x20x30 -> IG400x300x20x30" in mac.split("new GENSEC")[0]


@pytest.mark.parametrize("just", ("TOS", "flush_top", "flush_bottom"))
def test_a_round_bar_takes_a_justification_on_its_radius(just):
    beam = ada.Beam("bm", (0, 0, 0), (1, 0, 0), "CIRC50", up=(0, 0, 1), justification=just)
    fr = straight_beam_frame(beam)  # raised TypeError: float(None) for its h
    d = np.asarray(fr.origin) - np.asarray(beam.n1.p, dtype=float)
    assert abs(float(d @ fr.up)) == pytest.approx(0.05, abs=1e-9)


def test_a_skew_ydir_is_written_to_a_thousandth_of_a_degree():
    up = np.array([0.0, -1.0, 7.0]) / math.sqrt(50.0)
    g = _gensec(E3DWriter().create_beam_pml(ada.Beam("bm", (0, 0, 0), (1, 0, 0), "IPE300", up=tuple(up))))
    assert np.degrees(np.arccos(np.clip(np.dot(g["ydir"], up), -1, 1))) < 1e-3


@pytest.mark.parametrize(
    "xdir, normal",
    [((1, 0, 0), (0, -1, 3)), ((1, 1, 0), (-1, 1, 5)), ((0, 1, 0), (2, 0, -7))],
)
def test_a_sloped_panel_s_ori_is_its_own_axes_to_a_thousandth_of_a_degree(xdir, normal):
    pl = ada.Plate("pl", points=((0, 0), (1, 0), (1, 1), (0, 1)), t=0.01, xdir=xdir, normal=normal)
    m = re.search(r"ORI Y is (.+) and Z is (.+)", E3DWriter().create_plate_pml(pl))
    y, z = _direction(m.group(1)), _direction(m.group(2))
    for got, want in ((y, pl.poly.ydir), (z, pl.poly.normal)):
        want = np.asarray(want, dtype=float) / np.linalg.norm(want)
        assert np.degrees(np.arccos(np.clip(np.dot(got, want), -1, 1))) < 1e-3
