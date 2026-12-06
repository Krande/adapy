"""Routed pipes through steel: the penetration detail, keeping out of doorways, and keeping clear
of stiffeners (ada.topo_model.penetration, ada.topo_model.compile.door_walkways, ada.topo_model._grid)."""

from __future__ import annotations

import numpy as np
import pytest

import ada
from ada.api.systems.base import PipingSystem
from ada.topo_model._grid import beam_boxes, occupy_envelope
from ada.topo_model.compile import build_procedural_assembly, door_walkways
from ada.topo_model.penetration import (
    PipePenetrationDetail,
    pipe_penetration,
    plate_penetrations,
)
from ada.topology import CellGrid
from ada.topology.entities import TopoSpace

# --- the detail -------------------------------------------------------------------------------


def test_detail_sizes_follow_the_pipe_and_the_plate():
    d = PipePenetrationDetail()
    r = 0.1143 / 2  # DN 100
    assert 2 * d.hole_radius(r) == pytest.approx(0.1143 + 0.04)
    assert d.sleeve_wall(0.006) == pytest.approx(0.006)
    assert d.sleeve_wall(0.003) == pytest.approx(0.006)  # never thinner than 6 mm
    assert d.sleeve_wall(0.012) == pytest.approx(0.012)  # as thick as the plate
    assert d.has_collar(r)
    assert not d.has_collar(0.02)  # a small hole: sleeve only
    # collar: half the hole diameter wide (at least 50 mm), round the sleeve
    assert d.collar_outer_radius(r, 0.008) == pytest.approx(d.hole_radius(r) + 0.008 + d.hole_radius(r))


def test_detail_options_from_the_document():
    d = PipePenetrationDetail.from_options({"clearance": 0.01, "collar_width": 0.1, "nonsense": 1})
    assert (d.clearance, d.collar_width) == (0.01, 0.1)
    assert PipePenetrationDetail.from_options(None) == PipePenetrationDetail()


def test_pipe_penetration_puts_the_collar_on_the_stiffened_side():
    part, hole = pipe_penetration("p", (0, 0, 1), (0, 0, 1), 0.05, 0.01, face_low=-0.005, stiffened_side=-1)
    names = sorted(s.name for s in part.shapes)
    assert names == ["p_collar", "p_sleeve"]
    collar = next(s for s in part.shapes if s.name == "p_collar")
    assert max(float(collar.p1[2]), float(collar.p2[2])) <= 1.0 - 0.005 + 1e-9  # below the plate
    assert hole.r == pytest.approx(0.07)
    assert part.metadata["penetration"]["hole_diameter"] == pytest.approx(0.14)


# --- penetrating an external structure's plates ------------------------------------------------


def _deck_with_stiffener(stiffener_y: float):
    deck = ada.Plate("deck", [(0, 0), (2, 0), (2, 2), (0, 2)], 0.008, origin=(0, 0, 1))
    stiff = ada.Beam("stiff", (0, stiffener_y, 1), (2, stiffener_y, 1), "HP140x8", up=(0, 0, -1))
    return deck, stiff


def _riser(x: float, y: float) -> PipingSystem:
    s = PipingSystem("L1", pipe_radius=0.05)
    s.routed_path = [ada.Point(x, y, 0.2), ada.Point(x, y, 1.8)]
    return s


def test_a_pipe_through_a_plate_gets_a_hole_sleeve_and_collar():
    deck, stiff = _deck_with_stiffener(1.6)
    system = _riser(1.0, 0.8)
    parts, crossings = plate_penetrations([system], [deck], [stiff])
    assert len(parts) == 1 and len(crossings) == 1
    assert crossings[0].point == pytest.approx([1.0, 0.8, 1.004])
    assert len(deck.booleans) == 1  # the hole
    assert parts[0].metadata["penetration"]["plate"] == "deck"
    assert "cuts" not in parts[0].metadata["penetration"]
    assert not getattr(system, "route_warnings", [])


def test_a_hole_that_would_cut_a_stiffener_is_reported():
    deck, stiff = _deck_with_stiffener(0.85)
    system = _riser(1.0, 0.8)
    parts, _ = plate_penetrations([system], [deck], [stiff])
    assert parts[0].metadata["penetration"]["cuts"] == ["stiff"]
    assert "cuts stiff" in system.route_warnings[0].message


def test_a_run_along_a_plate_is_not_a_penetration():
    deck, _ = _deck_with_stiffener(1.6)
    s = PipingSystem("L1", pipe_radius=0.05)
    s.routed_path = [ada.Point(0.2, 0.5, 1.3), ada.Point(1.8, 0.5, 1.3)]
    assert plate_penetrations([s], [deck]) == ([], [])


# --- structure as obstacles --------------------------------------------------------------------


def test_beam_boxes_are_the_solid_not_the_centred_line():
    _, stiff = _deck_with_stiffener(1.0)
    ((lo, hi, axis, plate_axis, name),) = beam_boxes([stiff])
    assert (axis, plate_axis, name) == (0, 1, "stiff")
    # The box is the solid's (an engine that hangs its profiles off the line, as an external engine may,
    # gets the side they are on), and spans the profile's height.
    from ada.cad import active_backend

    solid = active_backend().bbox(stiff.solid_occ())
    assert list(lo) == pytest.approx(solid[:3]) and list(hi) == pytest.approx(solid[3:])
    assert hi[2] - lo[2] == pytest.approx(0.14, abs=0.005)


def test_only_a_beam_wholly_inside_equipment_is_its_frame():
    _, stiff = _deck_with_stiffener(1.0)
    whole = [(np.array([-1, -1, 0.0]), np.array([3, 3, 2.0]))]
    part = [(np.array([-1, -1, 0.0]), np.array([1, 3, 2.0]))]
    assert beam_boxes([stiff], exclude=whole) == []
    assert len(beam_boxes([stiff], exclude=part)) == 1


def test_envelope_blocks_the_outside_and_the_outer_walls_not_the_inside():
    spaces = [
        TopoSpace(NAME="A", X=0, Y=0, Z=0, DX=2, DY=2, DZ=2),
        TopoSpace(NAME="B", X=2, Y=0, Z=0, DX=2, DY=2, DZ=2),
    ]
    grid = CellGrid.from_bounds((0, 0, -0.5), (4, 2, 3.5), spacing=0.5)
    occupy_envelope(grid, spaces)

    def occ(x, y, z):
        idx = (grid.x_list.index(x), grid.y_list.index(y), grid.z_list.index(z))
        return grid.has_geometry(idx)

    assert not occ(1.0, 1.0, 1.0)  # inside
    assert not occ(2.0, 1.0, 1.0)  # the wall the two rooms share
    assert occ(0.0, 1.0, 1.0)  # outer wall
    assert occ(1.0, 1.0, -0.5)  # below the floor
    assert not occ(1.0, 1.0, 3.0)  # above the roof stays open


# --- doors -------------------------------------------------------------------------------------

UI_DOOR = {"X": 5.85, "Y": 1.85, "Z": 0.0, "DX": 0.3, "DY": 1.3, "DZ": 2.6, "USE_GLOBAL_COORDS": True}


def test_door_walkway_reaches_out_of_the_wall_on_both_sides():
    spaces = [TopoSpace(NAME="W", X=0, Y=0, Z=0, DX=6, DY=5, DZ=3.5)]
    ((lo, hi, name),) = door_walkways([{"NAME": "D1", "SUBTYPE": "door", **UI_DOOR}], spaces, 1.0)
    assert name == "D1_walkway"
    assert lo == pytest.approx([4.85, 1.85, 0.0])
    assert hi == pytest.approx([7.15, 3.15, 2.6])
    window = {"NAME": "W1", "SUBTYPE": "window", **UI_DOOR}
    hatch = {"NAME": "H1", "SUBTYPE": "door", "X": 1, "Y": 1, "Z": 3.35, "DX": 1.95, "DY": 1.95, "DZ": 0.3,
             "USE_GLOBAL_COORDS": True}  # fmt: skip
    assert door_walkways([window, hatch], spaces, 1.0) == []


def _walkway_entries(path, walkways):
    pts = [np.array([float(v) for v in p]) for p in path]
    out = []
    for a, b in zip(pts, pts[1:]):
        for t in np.linspace(0, 1, 80):
            q = a + (b - a) * t
            out += [name for lo, hi, name in walkways if np.all(q > np.array(lo)) and np.all(q < np.array(hi))]
    return out


def test_no_run_passes_through_a_doorway(example_files):
    """The two-storey demo, doors where the builder puts them (centred in the +X walls, 1.3 x 2.6
    m): the line Tank -> Pump crosses that wall, and must do it beside the door."""
    from tests.core.cadit.dexpi.test_bind_3d import demo_doc_3d

    from ada.cadit.dexpi.bind import bind_dexpi

    doc = demo_doc_3d()
    doc["openings"] = [
        {"NAME": f"D{i}", "SUBTYPE": "door", **UI_DOOR, "Z": z} for i, z in enumerate((0.0, 3.5), start=1)
    ]
    doc = bind_dexpi(example_files / "dexpi_files" / "two_storey_module_3d_proteus.xml", doc).doc
    a = build_procedural_assembly(doc)
    spaces = [TopoSpace(**s) for s in doc["spaces"]]
    walkways = door_walkways(doc["openings"], spaces)
    assert len(walkways) == 2
    paths = {s.name: s.routed_path for s in a.systems}
    assert set(paths) == {"100/1", "101/1", "102/1"}
    for name, path in paths.items():
        assert _walkway_entries(path, walkways) == [], name
    # The runs through the deck between the floors get their detail (this engine builds the decks).
    pens = [p for p in a.get_all_parts_in_assembly() if "penetration" in p.metadata]
    assert len(pens) == 2
    assert [p.metadata["penetration"]["hole_diameter"] for p in pens] == pytest.approx([0.0889 + 0.04] * 2)
