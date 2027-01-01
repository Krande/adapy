"""A clash check of parts with a placement: joints and contacts are where the members' meshes are."""

import numpy as np
import pytest

import ada
from ada import Placement
from ada.api.member_frames import MemberFrames
from ada.clash import ClashOptions, native_joints, run_clash_check
from ada.clash.builtin_specs import register_builtin_specs
from ada.clash.detail import build_joint, joints_by_id

BEAMS_ONLY = ClashOptions(include_plate_joints=False)
MIRRORED = {"xdir": (-1, 0, 0), "ydir": (0, 1, 0), "zdir": (0, 0, 1)}


@pytest.fixture(params=[pytest.param("compiled", marks=pytest.mark.adacpp), "python"])
def beam_pass(request, monkeypatch):
    """Both ways beam joints are found: ada-cpp's pass, and the one used without it."""
    if request.param == "python":
        monkeypatch.setattr(native_joints, "available", lambda: False)
    else:
        assert native_joints.available()
    return request.param


def _turned(degrees, origin=(0, 0, 0), axis=(0, 0, 1)):
    return Placement.from_axis_angle(axis, degrees, origin)


def _pair(placement, start, end):
    """b1 along x in an unplaced part, b2 in a placed one."""
    model = ada.Assembly("model")
    model.add_part(ada.Part("p1")).add_beam(ada.Beam("b1", (0, 0, 0), (5, 0, 0), "IPE300"))
    model.add_part(ada.Part("p2", placement=placement)).add_beam(ada.Beam("b2", start, end, "IPE300"))
    return model


def _joints(model):
    return run_clash_check(model, source_key="m", options=BEAMS_ONLY).joints


@pytest.mark.parametrize(
    "placement, start, end, centres",
    [
        pytest.param(Placement((5, 0, 0)), (0, 0, 0), (0, 5, 0), [(5, 0, 0)], id="moved"),
        pytest.param(Placement((5, 10, 0)), (0, -10, 0), (0, -20, 0), [(5, 0, 0)], id="moved-onto-it"),
        pytest.param(Placement((0, 0, 50)), (0, 0, 0), (0, 5, 0), [], id="moved-away"),
        pytest.param(_turned(90, (5, 0, 0)), (0, 0, 0), (5, 0, 0), [(5, 0, 0)], id="moved-and-turned"),
        pytest.param(_turned(90), (0, 0, 0), (5, 0, 0), [(0, 0, 0)], id="only-turned"),
        pytest.param(Placement((5, 0, 0), **MIRRORED), (0, 0, 0), (0, 5, 0), [(5, 0, 0)], id="mirrored"),
        pytest.param(Placement((9, 0, 0), **MIRRORED), (4, 0, 0), (4, 5, 0), [(5, 0, 0)], id="mirrored-onto-it"),
    ],
)
def test_the_joint_is_where_the_placed_members_meet(beam_pass, placement, start, end, centres):
    joints = _joints(_pair(placement, start, end))
    assert [j.centre for j in joints] == [pytest.approx(c, abs=1e-6) for c in centres]
    assert all(j.type_key == "2|BEAM:I:GIRDER+BEAM:I:GIRDER|perpendicular" for j in joints)


def test_a_beam_its_part_stands_upright_is_a_column(beam_pass):
    (joint,) = _joints(_pair(_turned(-90, axis=(0, 1, 0)), (0, 0, 0), (5, 0, 0)))
    assert joint.type_key == "2|BEAM:I:COLUMN+BEAM:I:GIRDER|perpendicular"
    assert joint.applicable == ()  # the built-in gusset is between two girders


#: A frame in world coordinates: two bays of columns, girders along x and y, and a brace.
FRAME = {
    "c1": ((0, 0, 0), (0, 0, 4)),
    "c2": ((6, 0, 0), (6, 0, 4)),
    "c3": ((0, 5, 0), (0, 5, 4)),
    "gx1": ((0, 0, 4), (6, 0, 4)),
    "gy1": ((0, 0, 4), (0, 5, 4)),
    "gy2": ((3, 0, 4), (3, 5, 4)),
    "gx2": ((0, 5, 4), (6, 5, 4)),
    "br1": ((0, 0, 0), (6, 0, 4)),
}


def _frame(*placements_of_parts):
    """:data:`FRAME`, dealt out over parts, each below the placements given for it (outermost first): every
    member's nodes are in its part's system, chosen so that the frame is the same in the world."""
    model = ada.Assembly("model")
    owners = []
    for i, placements in enumerate(placements_of_parts):
        part = model
        to_world = np.eye(4)
        for k, placement in enumerate(placements):
            part = part.add_part(ada.Part(f"p{i}_{k}", placement=placement))
            to_world = to_world @ placement.get_matrix4x4()
        owners.append((part, np.linalg.inv(to_world)))
    for n, (name, ends) in enumerate(FRAME.items()):
        part, to_local = owners[n % len(owners)]
        start, end = (tuple((to_local @ np.array([*p, 1.0]))[:3]) for p in ends)
        part.add_beam(ada.Beam(name, start, end, "IPE300"))
    return model


@pytest.mark.parametrize(
    "parts",
    [
        pytest.param([[Placement((20, 3, -7))], [Placement((-4, 0, 0))]], id="moved"),
        pytest.param([[_turned(30, (2, 1, 0))], [_turned(90, (0, 0, 3), (1, 0, 0))]], id="turned"),
        pytest.param([[_turned(90, (5, 0, 0)), Placement((1, 2, 3)), _turned(25)], [Placement()]], id="nested"),
        pytest.param([[Placement((8, 0, 0), **MIRRORED)], [_turned(90), Placement(**MIRRORED)]], id="mirrored"),
    ],
)
def test_a_frame_has_the_same_joints_however_its_parts_are_placed(beam_pass, parts):
    register_builtin_specs()

    def joints(model):
        return {
            j.id: (j.type_key, [s.spec for s in j.applicable], pytest.approx(j.centre, abs=1e-5))
            for j in _joints(model)
        }

    unplaced = joints(_frame([Placement()]))
    assert len(unplaced) >= 4
    placed = joints(_frame(*parts))
    assert placed.keys() == unplaced.keys()
    for ident, (type_key, specs, centre) in unplaced.items():
        assert placed[ident][:2] == (type_key, specs)
        assert placed[ident][2].expected == centre


@pytest.mark.adacpp
@pytest.mark.parametrize(
    "placement",
    [Placement(), Placement((20, 0, 0)), _turned(30, (20, 3, 0)), Placement((20, 0, 0), **MIRRORED)],
    ids=["unplaced", "moved", "turned", "mirrored"],
)
def test_a_contact_has_the_roles_end_and_angle_of_the_unplaced_members(placement):
    from ada.clash.contact_criteria import member_shape
    from ada.clash.mesh_contacts import find_member_contacts

    part = ada.Assembly("model").add_part(ada.Part("p", placement=placement))
    post = part.add_beam(ada.Beam("post", (0, 0, 0), (0, 0, 6), "BG300x300x10x10"))
    brace = part.add_beam(ada.Beam("brace", (0.15, 0, 3), (4, 0, 3), "BG200x200x8x8"))

    (contact,) = find_member_contacts([post, brace]).found
    assert contact.roles == {"brace": "incoming", "post": "landing"}
    assert contact.ends == {"brace": "start"}
    assert contact.contact.incoming_angle_deg == pytest.approx(0.0, abs=1e-3)

    start, end = member_shape(brace).ends
    bounds = brace.to_trimesh().bounds
    for p in (start, end):
        assert np.all(p >= bounds[0] - 1e-6) and np.all(p <= bounds[1] + 1e-6)


def test_a_plates_anchor_is_its_centroid_in_the_world():
    from ada.clash.convex_contact import _anchors

    part = ada.Assembly("model").add_part(ada.Part("p", placement=_turned(90, (10, 0, 0))))
    plate = part.add_plate(ada.Plate("pl", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.01))
    (first, end), _ = _anchors(plate, MemberFrames())
    assert end is None
    assert first == pytest.approx((9.5, 1.0, 0.0), abs=1e-6)


def test_a_placement_is_resolved_once_for_each_part(monkeypatch):
    model = ada.Assembly("model")
    beams = []
    for i in range(3):
        part = model.add_part(ada.Part(f"p{i}", placement=Placement((10 * i, 0, 0))))
        beams += [part.add_beam(ada.Beam(f"b{i}_{k}", (0, k, 0), (5, k, 0), "IPE300")) for k in range(20)]
    asked = []
    resolve = ada.Beam.world_matrix
    monkeypatch.setattr(ada.Beam, "world_matrix", lambda self: asked.append(self.name) or resolve(self))

    frames = MemberFrames()
    for beam in beams:
        frames.ends(beam)
    assert len(asked) == 3


def test_an_unplaced_members_values_are_its_own():
    beam = ada.Assembly("model").add_part(ada.Part("p")).add_beam(ada.Beam("b", (0, 0, 0), (1, 2, 3), "IPE300"))
    frames = MemberFrames()
    assert frames.ends(beam) == (beam.n1.p, beam.n2.p)
    assert frames.ends(beam)[0] is beam.n1.p
    assert frames.xvec(beam) is beam.xvec


def test_the_mesher_still_finds_a_joint_along_a_placed_beam():
    """It asks the beam for the points where joints are, in the beam's own system."""
    model = ada.Assembly("model")
    part = model.add_part(ada.Part("p", placement=_turned(90, (20, 0, 0))))
    girder = part.add_beam(ada.Beam("g1", (0, 0, 0), (5, 0, 0), "IPE300"))
    part.add_beam(ada.Beam("g2", (2, 0, 0), (2, 4, 0), "IPE300"))
    model.connections.find()
    (joint,) = model.connections
    assert tuple(joint.centre) == pytest.approx((20, 2, 0), abs=1e-6)
    (point,) = girder.connection_props.calc_con_points()
    assert tuple(point) == pytest.approx((2, 0, 0), abs=1e-6)


@pytest.mark.parametrize(
    "spec, section", [("builtin.girder_gusset", "IPE300"), ("builtin.box_joint", "BG300x300x10x10")]
)
def test_a_joint_of_placed_members_is_refused_rather_than_detailed_in_the_wrong_place(spec, section):
    from ada.api.connections.spec import get_registered
    from ada.clash.detail import JointNotBuilt

    def build(placement):
        part = ada.Assembly("model").add_part(ada.Part("p", placement=placement))
        part.add_beam(ada.Beam("g1", (0, 0, 0), (5, 0, 0), section))
        part.add_beam(ada.Beam("g2", (2, 0, 0), (2, 4, 0), section))
        ((ident, found),) = joints_by_id(part.get_assembly(), BEAMS_ONLY).items()
        return build_joint(get_registered(spec), found, joint_id=ident), found

    (built_by, _), _ = build(Placement())
    assert built_by == spec
    with pytest.raises(JointNotBuilt, match="g1, g2: in a part with a placement"):
        build(Placement((20, 0, 0)))
