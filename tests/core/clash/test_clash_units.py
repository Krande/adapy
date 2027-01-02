"""A clash check's limits are lengths: the same model built in metres and in millimetres has the same contacts
and the same joints. Sizes are in metres for both; coordinates are in the model's own unit, which the result names."""

from __future__ import annotations

import numpy as np
import pytest

import ada
from ada.base.units import Units
from ada.clash import contacts, convex_contact, mesh_contacts, native_joints
from ada.clash.builtin_names import CONVEX_CONTACT_CHECKER
from ada.clash.contact_criteria import mesh_shape
from ada.clash.identify import run_clash_check
from ada.clash.options import ClashOptions
from ada.clash.result import parse_clash_result

needs_engine = pytest.mark.skipif(
    not (mesh_contacts.available() and convex_contact.available()), reason="needs an adacpp with its clash module"
)
PER_METRE = {"m": 1.0, "mm": 1000.0}


def _model(units: str, build) -> ada.Assembly:
    """What ``build(at, beam, plate)`` states in metres, built in ``units`` from the start."""
    k = PER_METRE[units]

    def at(*p):
        return tuple(round(c * k, 9) for c in p)

    def beam(name, p1, p2, sec):
        return ada.Beam(name, at(*p1), at(*p2), sec, units=units)

    def plate(name, z, points, t):
        return ada.Plate(name, [at(*p) for p in points], t * k, origin=at(0, 0, z), units=units)

    return ada.Assembly("a", units=units) / (ada.Part("p", units=units) / build(beam, plate))


def _members(beam, plate):
    """``post`` stands 3.5 mm above ``girder``, ``side`` runs 7 cm into it. ``near`` lies a 5 mm gap beside
    ``deck``, and ``corner`` shares only a strip of ``deck``'s edge, 1 mm wide and 0.1 m long."""
    return [
        beam("girder", (0, 0, 0), (2, 0, 0), "IPE300"),
        beam("post", (1, 0, 0.1535), (1, 0, 2.1535), "HEB200"),
        beam("side", (0.5, 0.002, 0), (0.5, 2, 0), "IPE300"),
        plate("deck", 5, [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01),
        plate("near", 5, [(1.005, 0), (2, 0), (2, 1), (1.005, 1)], 0.01),
        plate("corner", 5.01, [(-1, 0), (0.001, 0), (0.001, 0.1), (-1, 0.1)], 0.01),
    ]


def _checked(units: str, build, **options):
    return run_clash_check(_model(units, build), source_key="x", options=ClashOptions(**options))


def _sizes(joint) -> dict:
    c = joint.contact
    return {
        "depth": c.penetration_depth,
        "gap": c.gap,
        "margin": c.security_margin,
        "area": c.contact_area,
        "angle": c.incoming_angle_deg or 0.0,
    }


@needs_engine
def test_the_same_model_in_metres_and_millimetres_has_the_same_contacts():
    m, mm = (_checked(u, _members, checker=CONVEX_CONTACT_CHECKER) for u in ("m", "mm"))
    names = [[(x.name, x.role, x.end) for x in j.members] for j in m.joints]
    assert {frozenset(n for n, _, _ in row) for row in names} == {
        frozenset({"post", "girder"}),
        frozenset({"side", "girder"}),
        frozenset({"deck", "near"}),
    }
    assert [[(x.name, x.role, x.end) for x in j.members] for j in mm.joints] == names
    assert [j.id for j in mm.joints] == [j.id for j in m.joints]
    for a, b in zip(m.joints, mm.joints):
        assert (a.contact.units, b.contact.units) == ("m", "mm")
        in_m, in_mm = _sizes(a), _sizes(b)  # in metres for both
        assert in_mm == pytest.approx(in_m, rel=1e-4, abs=1e-6)
        assert in_mm["margin"] == mesh_contacts.DEFAULT_SECURITY_MARGIN
        # The points are in the members' unit: apart along the normal by the signed distance.
        apart = np.subtract(b.contact.near_points[1], b.contact.near_points[0]) @ b.contact.normal
        assert apart == pytest.approx(1000 * (in_m["gap"] - in_m["depth"]), rel=1e-4, abs=1e-3)
    (side,) = [j.contact.to_dict() for j in mm.joints if "side" in {x.name for x in j.members}]
    assert side["penetration_depth"] == pytest.approx(0.073, abs=1e-5), "73 mm into the other, in metres"


@needs_engine
def test_meshes_in_millimetres_are_judged_by_the_same_limits():
    def box(x0, x1):
        return np.array([[x, y, z] for x in (x0, x1) for y in (0, 0.2) for z in (0, 0.2)], dtype=float)

    boxes = [box(0, 2), box(2.005, 4)]
    (m,) = mesh_contacts.find_mesh_contacts(boxes).contacts
    shapes = [mesh_shape(1000 * v) for v in boxes]
    for given in (None, shapes, shapes.__getitem__):
        found = mesh_contacts.find_mesh_contacts([1000 * v for v in boxes], units="mm", shapes=given)
        (mm,) = found.contacts
        assert found.units is Units.MM
        assert mm.distance == pytest.approx(m.distance, rel=1e-4) and mm.gap == pytest.approx(0.005, rel=1e-4)
        assert mm.contact_area == pytest.approx(m.contact_area, rel=1e-4)
        assert np.ptp([p[1] for p in mm.patches[0].points1]) == pytest.approx(200, rel=1e-4)


@needs_engine
def test_a_run_over_the_glb_reaches_members_in_millimetres_in_their_unit(tmp_path):
    """The run is in metres, as the GLB is; the points a builder gets are in the unit of the members it gets,
    the depth and the gap in metres."""
    read = {}
    for units in ("m", "mm"):
        model = _model(units, _members)
        model.to_gltf(tmp_path / "m.glb")
        glb = (tmp_path / "m.glb").read_bytes()
        run = contacts.check_glb(glb, target={"kind": "file", "source_key": "m.ifc"}, glb_key="m.glb")
        run, unbound = contacts.annotate_applicable(run, model)
        assert unbound == 0
        by_id, problems = contacts.founds_by_id(run, model, [c.id for c in run.contacts])
        assert problems == {}
        k = PER_METRE[units]
        read[units] = {
            tuple(x.name for x in f.members): (
                f.contact.units,
                f.contact.gap,
                f.contact.penetration_depth,
                f.centre[2] / k,
                dict(f.ends or {}),
            )
            for f in by_id.values()
        }
    assert read["m"].keys() == read["mm"].keys() and ("post", "girder") in read["m"]
    for pair, (unit, *lengths, ends) in read["mm"].items():
        assert unit == "mm" and ends == read["m"][pair][-1]
        assert lengths == pytest.approx(read["m"][pair][1:-1], abs=1e-5)


def _frame(beam, plate):
    """``over`` crosses ``low`` 50 mm above it; ``edge`` stands 0.4 mm off the edge of ``flat``."""
    return [
        beam("low", (0, 0, 0), (2, 0, 0), "IPE300"),
        beam("over", (1, -1, 0.05), (1, 1, 0.05), "IPE300"),
        beam("far", (1.5, -1, 0.15), (1.5, 1, 0.15), "IPE300"),
        plate("flat", 5, [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01),
        beam("b", (0, 0, 9), (1, 0, 9), "IPE300"),
    ]


@pytest.mark.parametrize("compiled", [True, False])
def test_the_same_model_in_metres_and_millimetres_has_the_same_joints_by_axes(monkeypatch, compiled):
    if compiled and not native_joints.available():
        pytest.skip("needs an adacpp with the compiled joint pass")
    monkeypatch.setattr(native_joints, "available", lambda: compiled)
    m, mm = (_checked(u, _frame, passes=("beam-beam",)) for u in ("m", "mm"))
    assert [[x.name for x in j.members] for j in m.joints] == [["low", "over"]]
    assert [j.id for j in mm.joints] == [j.id for j in m.joints]
    assert np.allclose(mm.joints[0].centre, np.multiply(m.joints[0].centre, 1000), atol=1e-6)
    assert (m.units, mm.units) == ("m", "mm")
    assert parse_clash_result(mm.to_json()).units == "mm"


def test_plates_in_millimetres_meet_within_the_same_length():
    def model(units):
        k = PER_METRE[units]
        flat = ada.Plate("flat", [(0, 0), (k, 0), (k, k), (0, k)], 0.01 * k, units=units)
        upright = ada.Plate(  # its lower edge in the plane of ``flat``, 0.4 mm off its side
            "upright",
            [(0, 0), (k, 0), (k, k), (0, k)],
            0.01 * k,
            origin=(0, -0.0004 * k, 0),
            xdir=(1, 0, 0),
            normal=(0, -1, 0),
            units=units,
        )
        return ada.Assembly("a", units=units) / (ada.Part("p", units=units) / [flat, upright])

    m, mm = (
        run_clash_check(model(u), source_key="x", options=ClashOptions(passes=("plate-plate",))) for u in PER_METRE
    )
    assert len(m.joints) == 1 and [j.id for j in mm.joints] == [j.id for j in m.joints]


def test_members_of_different_units_are_refused():
    a = ada.Beam("a", (0, 0, 0), (1, 0, 0), "IPE300")
    b = ada.Beam("b", (0, 0, 0), (0, 1000, 0), "IPE300", units="mm")
    with pytest.raises(ValueError, match="different units"):
        mesh_contacts.find_member_contacts([a, b])
