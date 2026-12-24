"""A cut stays in its host when the units change: read back from STEP, the host has the same volume in metres."""

from __future__ import annotations

import math

import pytest

import ada
from ada.cad import active_backend

pytestmark = pytest.mark.adacpp


def _hosts():
    """name -> (host, its volume without the cut, None where only the change matters)"""
    square = [(0, 0), (1, 0), (1, 1), (0, 1)]
    turned = ada.Placement(origin=(2, 3, 1), xdir=(0, 1, 0), zdir=(0, 0, 1))
    imported = ada.Shape("h", ada.PrimBox("q", (0, 0, 0), (1, 1, 1)).solid_geom())
    return {
        "box": (ada.PrimBox("h", (0, 0, 0), (1, 1, 1)), 1.0),
        "placed_box": (ada.PrimBox("h", (0, 0, 0), (1, 1, 1), placement=turned), 1.0),
        "cylinder": (ada.PrimCyl("h", (0.5, 0.5, 0), (0.5, 0.5, 1), 0.6), math.pi * 0.36),
        "extrusion": (ada.PrimExtrude("h", square, 1), 1.0),
        "revolve": (ada.PrimRevolve("h", square, 180, origin=(0, 0, 0), normal=(0, 0, 1), xdir=(1, 0, 0)), None),
        "geometry": (imported, 1.0),
        "plate": (ada.Plate("h", square, 1), 1.0),
        "beam": (ada.Beam("h", (0, 0.5, 0.5), (1, 0.5, 0.5), "BG1000x1000x500x500"), 1.0),
    }


def _cut(k=1.0, units="m"):
    return ada.PrimBox("cut", (0.2 * k, 0.2 * k, -0.5 * k), (0.5 * k, 0.5 * k, 2 * k), units=units)


def _volume(model, path, writer):
    model.to_stp(path, writer=writer)
    backend = active_backend()
    solids = [s for d in backend.read_step_shapes(path.read_bytes(), "M") for s in backend.solids(d.shape)]
    assert len(solids) == 1
    return backend.volume(solids[0])


@pytest.mark.parametrize("writer", ["occ", "stream"])
@pytest.mark.parametrize("built_before", [False, True])
@pytest.mark.parametrize("name", list(_hosts()))
def test_a_cut_stays_when_the_units_change(tmp_path, name, built_before, writer):
    host, whole = _hosts()[name]
    if name == "placed_box":
        host.add_boolean(ada.PrimBox("cut", (0.2, 0.2, -0.5), (0.5, 0.5, 2), placement=host.placement))
    else:
        host.add_boolean(_cut())
    a = ada.Assembly("a") / (ada.Part("p") / [host])
    want = _volume(a, tmp_path / "m.stp", writer)
    if whole is not None:
        assert want == pytest.approx(whole - 0.09, rel=1e-6)
    for units in ("mm", "m"):
        if built_before:
            host.solid_occ()  # as a bounding box or a clash check does: the body is kept by the guid
        a.units = units
        assert _volume(a, tmp_path / f"{units}.stp", writer) == pytest.approx(want, rel=1e-6)


def test_a_cut_made_in_millimetres(tmp_path):
    host = ada.PrimBox("h", (0, 0, 0), (1000, 1000, 1000), units="mm")
    host.add_boolean(_cut(1000.0, "mm"))
    host.units = "m"
    a = ada.Assembly("a") / (ada.Part("p") / [host])
    assert _volume(a, tmp_path / "m.stp", "occ") == pytest.approx(0.91, rel=1e-6)


@pytest.mark.parametrize("writer", ["occ", "stream"])
def test_a_half_space_moves_with_the_units(tmp_path, writer):
    host = ada.PrimBox("h", (0, 0, 0), (1, 1, 1))
    host.add_boolean(ada.BoolHalfSpace((0, 0, 0.3), (0, 0, 1)))
    a = ada.Assembly("a") / (ada.Part("p") / [host])
    want = _volume(a, tmp_path / "m.stp", writer)
    assert want == pytest.approx(0.3, rel=1e-6)
    a.units = "mm"
    assert _volume(a, tmp_path / "mm.stp", writer) == pytest.approx(want, rel=1e-6)
