import numpy as np
import pytest

import ada
from ada import Assembly, Beam, Part, PrimBox


def test_bbox_viz():
    blist = []
    ypos = 0

    for sec in ["IPE300", "HP200x10", "TUB300x30", "TUB300/200x20"]:
        bm = Beam(sec, (0, ypos, 0), (0, ypos, 1), sec)
        blist += [Part(sec + "_Z") / [bm, PrimBox("Bbox_Z_" + sec, *bm.bbox().minmax, color="red", opacity=0.5)]]
        bm = Beam(sec, (0, ypos, 2), (1, ypos, 2), sec)
        blist += [Part(sec + "_X") / [bm, PrimBox("Bbox_X_" + sec, *bm.bbox().minmax, color="red", opacity=0.5)]]
        bm = Beam("bm_" + sec + "_Y", (ypos, 0, 3), (ypos, 1, 3), sec)
        blist += [Part(sec + "_Y") / [bm, PrimBox("Bbox_Y_" + sec, *bm.bbox().minmax, color="red", opacity=0.5)]]
        bm = Beam("bm_" + sec + "_XYZ", (ypos, ypos, 4), (ypos + 1, ypos + 1, 5), sec)
        blist += [Part(sec + "_XYZ") / [bm, PrimBox("Bbox_XYZ_" + sec, *bm.bbox().minmax, color="red", opacity=0.5)]]
        ypos += 1

    a = Assembly() / blist
    _ = a.to_ifc(file_obj_only=True)


@pytest.mark.parametrize(
    "sec, minmax",
    [
        ("IPE300", ((-0.075, -0.15, 0.0), (0.075, 0.15, 1.0))),
        ("TUB300x30", ((-0.3, -0.3, 0.0), (0.3, 0.3, 1.0))),
    ],
)
def test_beam_bbox(sec, minmax):
    bm = Beam("my_beam", (0, 0, 0), (0, 0, 1), sec)
    assert bm.bbox().minmax == minmax


@pytest.mark.parametrize("sec", ["IPE300", "UNP200x10", "TG200x100x10x15", "L200x100x10"])
@pytest.mark.parametrize("units", ["m", "mm"])
def test_the_box_of_a_beam_with_an_eccentricity_is_that_of_its_solid(pinned_backend, sec, units):
    bm = Beam("bm", (0, 0, 0), (2, 0, 0), sec, up=(0, 0, 1), e1=(0, 0.05, 0.1), e2=(0, 0.05, 0.1))
    bm.units = units
    solid = pinned_backend.bbox(bm.solid_occ(), optimal=True, use_mesh=False)
    k = 1.0 if units == "m" else 1000.0
    assert [c / k for p in bm.bbox().minmax for c in p] == pytest.approx([c / k for c in solid], abs=1e-6)
    assert list(bm.e1) == pytest.approx([0, 0.05 * k, 0.1 * k])


TAPERS = {
    "channel": ("UNP100x10", "UNP300x10"),
    "I": ("IPE200", "IPE300"),
    "T": ("TG300x200x10x20", "TG500x300x10x20"),
    "box": ("BG200x200x10x10", "BG400x300x10x10"),
    "tube": ("TUB100x10", "TUB200x10"),
    "round bar": ("CIRC100", "CIRC200"),
}
TAPERED_AT = {
    "no offset": {},
    "offset": dict(e1=(0, 0.03, 0.05), e2=(0, 0.03, 0.05)),
    "flush top": dict(taper_type="flush"),
    "flush bottom": dict(taper_type="flush_bottom"),
}


@pytest.mark.parametrize("ends", [(0, 1), (1, 0)], ids=["growing", "shrinking"])
@pytest.mark.parametrize("at", TAPERED_AT)
@pytest.mark.parametrize("kind", TAPERS)
def test_the_box_of_a_tapered_beam_is_that_of_its_solid(kind, at, ends, pinned_backend):
    """Each end has its own section. Both had the first one: 0.1 m high for a channel from 100 to 300 mm."""
    if kind in ("tube", "round bar") and at.startswith("flush"):
        pytest.skip("a round taper has no flush solid")
    first, last = (TAPERS[kind][i] for i in ends)
    bm = ada.BeamTapered("bm", (0, 0, 0), (2, 0, 0), first, last, up=(0, 0, 1), **TAPERED_AT[at])
    solid = np.reshape(pinned_backend.bbox(bm.solid_occ(), optimal=True, use_mesh=False), (2, 3))
    np.testing.assert_allclose([bm.bbox().p1, bm.bbox().p2], solid, atol=1e-4)


def test_a_taper_with_no_solid_has_the_box_of_its_two_sections():
    bm = ada.BeamTapered("bm", (0, 0, 0), (2, 0, 0), "L100x10", "L200x10", up=(0, 0, 1))
    straight = [ada.Beam("bm", (0, 0, 0), (2, 0, 0), s, up=(0, 0, 1)).bbox() for s in ("L100x10", "L200x10")]
    low, high = np.min([b.p1 for b in straight], axis=0), np.max([b.p2 for b in straight], axis=0)
    np.testing.assert_allclose([bm.bbox().p1, bm.bbox().p2], [low, high], atol=1e-4)
