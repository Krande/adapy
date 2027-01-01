"""Plates in parts with a placement: what they touch, and where, is what it is in the world."""

import numpy as np
import pytest

import ada
from ada import Placement
from ada.api.connections.spec import (
    ConnectionSpec,
    MemberCriteria,
    MemberKind,
    MemberRole,
    RegisteredConnection,
)
from ada.api.member_frames import MemberFrames
from ada.clash import ClashOptions, run_clash_check
from ada.clash.detail import JointNotBuilt, build_joint, joints_by_id
from ada.core.clash_check import (
    BeamMidspanIndex,
    filter_away_beams_along_plate_edges,
    find_beams_connected_to_plate,
    find_edge_connected_perpendicular_plates,
    find_plates_that_share_only_1_edge,
)

MIRRORED_X = {"xdir": (-1, 0, 0), "ydir": (0, 1, 0), "zdir": (0, 0, 1)}
MIRRORED_Z = {"xdir": (1, 0, 0), "ydir": (0, 1, 0), "zdir": (0, 0, -1)}
#: A plate that stands along y: its outline is y by z, its normal is +x.
UPRIGHT = {"xdir": (0, 1, 0), "zdir": (1, 0, 0)}


def _turned(degrees, origin=(0, 0, 0), axis=(0, 0, 1)):
    return Placement.from_axis_angle(axis, degrees, origin)


def _deck(name="deck"):
    """x from 1 to 5, y from 0 to 4, at z = 0."""
    return ada.Plate(name, [(0, 0), (4, 0), (4, 4), (0, 4)], 0.01, orientation=Placement((1, 0, 0)))


def _wall(name, x):
    """Stands on z = 0 at ``x``, y from 0 to 4."""
    return ada.Plate(name, [(0, 0), (4, 0), (4, 3), (0, 3)], 0.01, orientation=Placement((x, 0, 0), **UPRIGHT))


def _part(model, *placements):
    """A part below ``placements``, outermost first."""
    part = model
    for k, placement in enumerate(placements):
        part = part.add_part(ada.Part(f"{part.name}_{k}", placement=placement))
    return part


def _names(mapping):
    return {(pl.name, other.name) for pl, others in mapping.items() for other in others}


@pytest.mark.parametrize(
    "placements, deck_origin, wall_origin",
    [
        pytest.param([], (1, 0, 0), (3, 0, 0), id="unplaced"),
        pytest.param([Placement((0, 0, 10))], (1, 0, 10), (3, 0, 10), id="moved-along-the-deck-normal"),
        pytest.param([Placement((7, 0, 0))], (8, 0, 0), (10, 0, 0), id="moved-along-the-wall-normal"),
        pytest.param([_turned(90)], (0, 1, 0), (0, 3, 0), id="only-turned"),
        pytest.param([_turned(30, (10, 0, 2))], (10.8660254, 0.5, 2), (12.5980762, 1.5, 2), id="moved-and-turned"),
        pytest.param([_turned(90, axis=(0, 1, 0))], (0, 0, -1), (0, 0, -3), id="deck-stood-upright"),
        pytest.param([Placement((5, 0, 0), **MIRRORED_X)], (4, 0, 0), (2, 0, 0), id="mirrored-along-the-deck"),
        pytest.param([Placement((0, 0, 6), **MIRRORED_Z)], (1, 0, 6), (3, 0, 6), id="mirrored-along-its-normal"),
        pytest.param(
            # (1, 0, 0) is mirrored and moved to (-1, 0, 5), then turned and moved to (10, -1, 5)
            [_turned(90, (10, 0, 0)), Placement((0, 0, 5), **MIRRORED_X)],
            (10, -1, 5),
            (10, -3, 5),
            id="nested",
        ),
    ],
)
def test_plates_have_the_same_contacts_however_their_part_is_placed(placements, deck_origin, wall_origin):
    model = ada.Assembly("model")
    part = _part(model, *placements)
    plates = [part.add_plate(p) for p in (_deck(), _wall("mid", 3), _wall("end", 5))]
    part.add_beam(ada.Beam("on", (1, 1, 0), (5, 1, 0), "IPE200"))
    part.add_beam(ada.Beam("beside", (1, 4.5, 0), (5, 4.5, 0), "IPE200"))

    contacts = find_edge_connected_perpendicular_plates(plates)
    assert _names(contacts.mid_span_connected) == {("deck", "mid")}
    assert _names(contacts.edge_connected) == {("deck", "end"), ("end", "deck")}

    joints = {
        frozenset(m.name for m in j.members): j.centre
        for j in run_clash_check(model, source_key="m").joints
        if j.origin in ("plate-plate", "plate-beam")
    }
    assert joints == {
        frozenset({"deck", "mid"}): pytest.approx(deck_origin, abs=1e-6),
        frozenset({"deck", "end"}): pytest.approx(deck_origin, abs=1e-6),
        frozenset({"deck", "on"}): pytest.approx(deck_origin, abs=1e-6),
        frozenset({"mid", "on"}): pytest.approx(wall_origin, abs=1e-6),
    }


@pytest.mark.parametrize(
    "placements, orientation",
    [
        pytest.param([Placement((3, 0, 10))], UPRIGHT, id="moved"),
        # its outline is x by z here; turned, x is y
        pytest.param([_turned(90, (3, 0, 10))], {"xdir": (1, 0, 0), "zdir": (0, -1, 0)}, id="turned"),
        pytest.param([Placement((3, 0, 10), **MIRRORED_X)], UPRIGHT, id="mirrored"),
        pytest.param([Placement((5, 0, 4)), Placement((-2, 0, 6))], UPRIGHT, id="nested"),
        # across the deck, from (3, 0) to (1, 3.46)
        pytest.param([_turned(30, (3, 0, 10))], UPRIGHT, id="askew"),
    ],
)
def test_a_wall_its_placement_puts_on_the_deck_is_found(placements, orientation):
    model = ada.Assembly("model")
    deck = _part(model, Placement((0, 0, 10))).add_plate(_deck())
    outline = [(0, 0), (4, 0), (4, 3), (0, 3)]
    wall = ada.Plate("wall", outline, 0.01, orientation=Placement((0, 0, 0), **orientation))
    _part(model.add_part(ada.Part("walls")), *placements).add_plate(wall)

    contacts = find_edge_connected_perpendicular_plates([deck, wall])
    assert _names(contacts.mid_span_connected) == {("deck", "wall")}
    assert _names(contacts.edge_connected) == set()

    (joint,) = run_clash_check(model, source_key="m").joints
    assert joint.centre == pytest.approx((1, 0, 10), abs=1e-6)


@pytest.mark.parametrize(
    "placement, start, end",
    [
        pytest.param(Placement((0, 0, 8)), (1, 1, 2), (5, 1, 2), id="moved"),
        # (x, y) is turned to (-y, x)
        pytest.param(_turned(90, (0, 0, 10)), (1, -1, 0), (1, -5, 0), id="turned"),
        pytest.param(Placement((0, 0, 10), **MIRRORED_X), (-1, 1, 0), (-5, 1, 0), id="mirrored"),
    ],
)
def test_a_beam_its_placement_puts_on_the_deck_is_found(placement, start, end):
    model = ada.Assembly("model")
    deck = _part(model, Placement((0, 0, 10))).add_plate(_deck())
    beam = model.add_part(ada.Part("beams", placement=placement)).add_beam(ada.Beam("b", start, end, "IPE200"))
    np.testing.assert_allclose(BeamMidspanIndex([beam]).mids[id(beam)], (3, 1, 10), atol=1e-6)
    assert find_beams_connected_to_plate(deck, [beam]) == [beam]


def test_a_beam_whose_own_coordinates_are_on_the_deck_but_that_is_elsewhere_is_not_found():
    model = ada.Assembly("model")
    deck = _part(model, Placement()).add_plate(_deck())
    part = model.add_part(ada.Part("beams", placement=_turned(180)))
    beam = part.add_beam(ada.Beam("b", (1, 1, 0), (5, 1, 0), "IPE200"))
    assert find_beams_connected_to_plate(deck, [beam]) == []


def test_plates_whose_own_coordinates_touch_but_that_are_apart_are_not_found():
    model = ada.Assembly("model")
    deck = _part(model, Placement()).add_plate(_deck())
    moved = model.add_part(ada.Part("moved", placement=Placement((20, 0, 0)))).add_plate(_wall("moved", 3))
    assert find_edge_connected_perpendicular_plates([deck, moved]).mid_span_connected == {}

    # This search asks for an edge in the deck's plane only. Tilted about x, the wall has one corner left in it.
    tilted = model.add_part(ada.Part("tilted", placement=_turned(30, axis=(1, 0, 0)))).add_plate(_wall("tilted", 3))
    assert find_plates_that_share_only_1_edge([deck, tilted]) == {}


def test_plates_of_two_tilted_parts_meet_in_a_model_in_millimetres():
    """An axis of a placement is kept to 8 decimals, which is a tenth of a micrometre at 30 m: more than the
    millionth of a unit that is a micrometre in metres."""
    mm = ada.Units.MM
    model = ada.Assembly("model", units=mm)
    tilt = 30
    decks = model.add_part(ada.Part("decks", placement=_turned(tilt, axis=(0, 1, 0)), units=mm))
    deck = decks.add_plate(ada.Plate("deck", [(0, 0), (40e3, 0), (40e3, 4e3), (0, 4e3)], 10, units=mm))
    # 30 000 mm up the slope of the deck
    foot = (25980.76211353316, 0, -15000)
    walls = model.add_part(ada.Part("walls", placement=_turned(tilt, foot, axis=(0, 1, 0)), units=mm))
    outline = [(0, 0), (4e3, 0), (4e3, 3e3), (0, 3e3)]
    wall = walls.add_plate(ada.Plate("wall", outline, 10, orientation=Placement(**UPRIGHT), units=mm))

    contacts = find_edge_connected_perpendicular_plates([deck, wall])
    assert _names(contacts.mid_span_connected) == {("deck", "wall")}


def test_a_beam_along_an_edge_is_told_by_where_it_is():
    model = ada.Assembly("model")
    deck = _part(model, Placement()).add_plate(_deck())
    part = model.add_part(ada.Part("beams", placement=_turned(90)))
    # (x, y) is turned to (-y, x): from (1, 0) to (5, 0) is the deck's edge, and from (1, 2) to (5, 2) is not
    edge = part.add_beam(ada.Beam("edge", (0, -1, 0), (0, -5, 0), "IPE200"))
    middle = part.add_beam(ada.Beam("middle", (2, -1, 0), (2, -5, 0), "IPE200"))
    # the same edge the other way
    back = part.add_beam(ada.Beam("back", (0, -5, 0), (0, -1, 0), "IPE200"))
    # and one that is on the deck's edge only by its own coordinates
    own = part.add_beam(ada.Beam("own", (1, 0, 0), (5, 0, 0), "IPE200"))
    assert filter_away_beams_along_plate_edges(deck, [edge, middle, back, own]) == [middle, own]


def test_an_unplaced_plates_values_are_its_own():
    plate = ada.Assembly("model").add_part(ada.Part("p")).add_plate(_deck())
    frames = MemberFrames()
    assert frames.point(plate, plate.poly.origin) is plate.poly.origin
    assert frames.direction(plate, plate.poly.normal) is plate.poly.normal
    assert np.array_equal(frames.points(plate, plate.poly.points3d), np.asarray(plate.poly.points3d))


def test_a_detail_of_placed_plates_is_refused_with_their_names():
    roles = [MemberCriteria(role=r, kind=MemberKind.PLATE) for r in (MemberRole.LANDING, MemberRole.INCOMING)]
    spec = ConnectionSpec(name="test.plate_to_plate", roles=roles)
    registered = RegisteredConnection(spec=spec, fn=lambda **kwargs: pytest.fail("built"))

    model = ada.Assembly("model")
    part = model.add_part(ada.Part("p", placement=Placement((0, 0, 10))))
    part.add_plate(_deck())
    part.add_plate(_wall("wall", 3))
    ((ident, found),) = joints_by_id(model, ClashOptions()).items()
    with pytest.raises(JointNotBuilt, match="deck, wall: in a part with a placement"):
        build_joint(registered, found, joint_id=ident)
