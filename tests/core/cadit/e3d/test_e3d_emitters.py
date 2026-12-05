"""Conventions of the E3D writer (:mod:`ada.cadit.e3d.emitters`): which form an object is written in,
picked per kind, and the plate cuts written as negative primitives under the PANEL."""

from __future__ import annotations

import re

import numpy as np
import pytest

import ada
from ada.cadit.e3d.emitters import conventions_for, register_emitter, resolve_emitter
from ada.cadit.e3d.needs import e3d_needs
from ada.cadit.e3d.write_mac import E3DWriter

_NUM = r"(-?\d+(?:\.\d+)?)"


def _tapered():
    return ada.BeamTapered("bm", (0, 0, 0), (2, 0, 0), "IG600x300x20x30", "IG400x300x20x30", up=(0, 0, 1))


def _model(*objs):
    return ada.Assembly("A") / (ada.Part("P") / list(objs))


def _pos(text: str) -> np.ndarray:
    m = re.search(rf"POS E {_NUM}mm N {_NUM}mm U {_NUM}mm", text)
    return np.array([float(v) for v in m.groups()])


def test_a_taper_is_written_with_its_start_section_unless_told_otherwise():
    mac = E3DWriter().write_macro(_model(_tapered()))
    assert mac.count("new GENSEC") == 1
    assert "WARNING: tapered IG600x300x20x30 -> IG400x300x20x30" in mac.split("new GENSEC")[0]


def test_the_segments_convention_writes_two_stepped_gensecs_and_marks_them():
    w = E3DWriter(conventions={"tapered_beam": "segments"})
    mac = w.write_macro(_model(_tapered()))
    assert mac.count("new GENSEC") == 2
    assert "SPREF IG600x300x20x30" in mac and "SPREF IG400x300x20x30" in mac
    assert re.search(r"--\* /bm is written as tapered_beam=segments: /bm-S1 /bm-S2 \*--", mac)
    # ... and what it needs from the catalogue is both sections
    assert [s.key for s in e3d_needs(_model(_tapered()), w).sections] == ["IG400x300x20x30", "IG600x300x20x30"]
    assert [s.key for s in e3d_needs(_model(_tapered())).sections] == ["IG600x300x20x30"]


def test_a_registered_convention_is_picked_by_name_and_an_unknown_one_is_an_error():
    def as_plate(beam, ctx):
        return [
            ada.Plate(f"{beam.name}-W", [(0, 0), (2, 0), (2, 0.5), (0, 0.5)], 0.02, normal=(0, 1, 0), xdir=(1, 0, 0))
        ]

    register_emitter("tapered_beam", "test-plates", as_plate)
    assert "test-plates" in conventions_for("tapered_beam")
    w = E3DWriter(conventions={"tapered_beam": "test-plates"})
    mac = w.write_macro(_model(_tapered()))
    assert "new GENSEC" not in mac and "new PANEL /bm-W" in mac
    assert [p.key for p in e3d_needs(_model(_tapered()), w).panels] == ["PL20"]
    with pytest.raises(ValueError, match="no E3D convention 'nope'"):
        resolve_emitter("tapered_beam", {"tapered_beam": "nope"}, None)


def test_an_emitter_given_directly_wins_and_may_write_pml():
    w = E3DWriter(conventions={"tapered_beam": "segments"}, emitters={"tapered_beam": lambda b, ctx: f"-- {ctx.name}"})
    assert "-- /bm" in w.write_macro(_model(_tapered()))


def _plate_with_cuts(normal, xdir):
    """A 2 x 1 m, 10 mm plate at (10, 20, 5) with a round, a rectangular and a triangular hole, the
    cuts placed in the plate's own frame and turned into world coordinates."""
    pl = ada.Plate("pl1", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.01, origin=(10, 20, 5), normal=normal, xdir=xdir)
    o = np.array([10.0, 20, 5])
    n = np.asarray(normal, float) / np.linalg.norm(normal)
    x = np.asarray(xdir, float) / np.linalg.norm(xdir)
    y = np.cross(n, x)

    def w(u, v, t):
        return tuple(o + u * x + v * y + t * n)

    pl.add_boolean(ada.PrimCyl("h1", w(0.5, 0.5, -0.1), w(0.5, 0.5, 0.1), 0.1))
    pl.add_boolean(
        ada.PrimExtrude(
            "h3", [(0, 0), (0.2, 0), (0.1, 0.2)], 0.3, normal=tuple(n), origin=w(1.6, 0.3, -0.15), xdir=tuple(x)
        )
    )
    return pl


@pytest.mark.parametrize("normal, xdir", [((0, 0, 1), (1, 0, 0)), ((0, 1, 0), (1, 0, 0)), ((1, 1, 1), (1, -1, 0))])
def test_plate_cuts_are_written_as_negatives_in_the_panel_s_frame(normal, xdir):
    mac = E3DWriter().write_macro(_model(_plate_with_cuts(normal, xdir)))
    panel = mac.split("new PANEL")[1]
    after_loop = panel.split("SJUS UBOT")[1]
    ncyl = after_loop.split("new NCYL")[1].split("END")[0]
    np.testing.assert_allclose(_pos(ncyl), [500, 500, 0], atol=0.02)  # the cylinder's centre, in the plate
    assert "DIAM 200mm" in ncyl and "HEIG 200mm" in ncyl and "Z is U" in ncyl
    nxtr = after_loop.split("new NXTR")[1]
    np.testing.assert_allclose(_pos(nxtr), [1600, 300, -150], atol=0.02)
    assert "HEIG 300mm" in nxtr and nxtr.count("new VERT\n") == 3 and "POS E 200mm N 0mm U 0mm" in nxtr
    # the negatives are the PANEL's: the PLOOP is left before the first one
    assert re.search(r"END\s+END\s+new NCYL", after_loop)


def test_a_box_cut_is_an_nbox_at_its_centre():
    pl = ada.Plate("pl2", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.01, origin=(0, 0, 0), normal=(0, 0, 1), xdir=(1, 0, 0))
    pl.add_boolean(ada.PrimBox("h2", (1.0, 0.2, -0.1), (1.3, 0.6, 0.1)))
    nbox = E3DWriter().write_macro(_model(pl)).split("new NBOX")[1].split("END")[0]
    np.testing.assert_allclose(_pos(nbox), [1150, 400, 0], atol=0.02)
    assert "XLEN 300mm" in nbox and "YLEN 400mm" in nbox and "ZLEN 200mm" in nbox


def test_the_none_convention_leaves_cuts_out_and_says_so():
    mac = E3DWriter(conventions={"plate_boolean": "none"}).write_macro(_model(_plate_with_cuts((0, 0, 1), (1, 0, 0))))
    assert "new NCYL" not in mac and "plate cut-outs are not written" in mac


def test_a_plate_need_says_its_material_family_for_the_matcher():
    pl = ada.Plate("pl", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01, mat="S355")
    assert e3d_needs(_model(pl)).panels[0].material_family == "steel"


def test_a_section_given_as_a_rectangular_outline_is_asked_for_as_a_flat_bar():
    from ada.api.curves import CurvePoly2d
    from ada.sections.categories import BaseTypes

    outline = CurvePoly2d(
        [(0, -0.006), (0, 0), (0.04, 0), (0.04, -0.006)], origin=(0, 0, 0), xdir=(1, 0, 0), normal=(0, 0, 1)
    )
    sec = ada.Section("FB_outline", sec_type=BaseTypes.POLY, outer_poly=outline)
    need = e3d_needs(_model(ada.Beam("bm", (0, 0, 0), (1, 0, 0), sec))).sections[0]
    assert need.type == BaseTypes.FLATBAR.value == "FB"
    assert need.dims_mm == pytest.approx({"h": 6.0, "w_top": 40.0, "w_btn": 40.0})


def test_a_part_that_says_its_e3d_level_keeps_it():
    from ada.cadit.e3d.placement import placement_plan

    stru = ada.Part("S")
    stru.metadata["e3d_level"] = "STRU"
    frmw = ada.Part("F")
    frmw.metadata["e3d_level"] = "FRMW"
    sub = ada.Part("B")
    sub.metadata["e3d_level"] = "SBFR"
    sub.add_beam(ada.Beam("bm", (0, 0, 0), (1, 0, 0), "IPE300"))
    frmw.add_part(sub)
    stru.add_part(frmw)
    asm = ada.Assembly("A")
    asm.add_part(stru)  # by depth alone S would be a ZONE, F a STRU, B a FRMW
    levels = {p.path.rsplit("/", 1)[-1] or "A": p.level for p in placement_plan(asm) if not p.implicit}
    assert levels == {"A": "SITE", "S": "STRU", "F": "FRMW", "B": "SBFR"}
    assert [p.level for p in placement_plan(asm) if p.implicit] == ["ZONE"]  # the level between, made


def test_a_full_turn_revolve_cut_is_written_as_an_nrev_about_its_axis():
    import re

    from ada.cadit.e3d.write_mac import E3DWriter

    pl = ada.Plate("pl", [(-0.1, -0.1), (0.1, -0.1), (0.1, 0.1), (-0.1, 0.1)], 0.03)
    # a counterbore-like groove: radial along x, axial along y of the profile plane, turned about global z
    prof = [(0.0, -0.005), (0.06, -0.005), (0.06, 0.02), (0.025, 0.02), (0.025, 0.0), (0.0, 0.0)]
    pl.add_boolean(ada.PrimRevolve("rev", prof, 360.0, origin=(0, 0, 0.01), xdir=(1, 0, 0), normal=(0, -1, 0)))
    mac = E3DWriter().write_macro(_model(pl))
    rev = mac.split("new NREV")[1].split("new PAVERT")[0]
    assert "ANGL 360" in rev
    verts = [tuple(float(v) for v in m.groups()) for m in re.finditer(r"VERT\s+POS E (-?[\d.]+)mm N (-?[\d.]+)mm", rev)]
    # written (axial, radial): profile point (u, v) mm is E v, N u (adapy may run the loop either way)
    assert set(verts) == {(-5.0, 0.0), (-5.0, 60.0), (20.0, 60.0), (20.0, 25.0), (0.0, 25.0), (0.0, 0.0)}


def test_a_partial_revolve_cut_is_left_out_and_said():
    from ada.cadit.e3d.write_mac import E3DWriter

    pl = ada.Plate("pl", [(-0.1, -0.1), (0.1, -0.1), (0.1, 0.1), (-0.1, 0.1)], 0.03)
    pl.add_boolean(
        ada.PrimRevolve(
            "rev",
            [(0, 0), (0.05, 0), (0.05, 0.01), (0, 0.01)],
            90.0,
            origin=(0, 0, 0),
            xdir=(1, 0, 0),
            normal=(0, -1, 0),
        )
    )
    mac = E3DWriter().write_macro(_model(pl))
    assert "new NREV" not in mac and "less than a full turn" in mac
