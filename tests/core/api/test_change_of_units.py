"""A model made in one length unit and changed to the other is the model made in the other: every length on every
object, whatever holds it. Found by walking the objects, so a length that is added to one later is compared too."""

from __future__ import annotations

import re
from enum import Enum
from numbers import Number

import numpy as np
import pytest

import ada
import ada.geom.curves as geo_cu
from ada.api.containers import Materials
from ada.api.curves import ArcSegment, CurveOpen3d, CurvePoly2d, LineSegment
from ada.api.fasteners import IntermittentSpec
from ada.api.mass import MassPoint
from ada.api.primitives.primitive_face import PrimFace
from ada.api.transforms import Instance
from ada.base.units import Units
from ada.config import Config
from ada.core.guid import create_guid
from ada.fem import Bc, Elem, FemSection, FemSet, LoadGravity, StepImplicitStatic
from ada.param_models.basic_structural_components import Door, Window

SQUARE = [(0, 0), (1, 0), (1, 1), (0, 1)]


def _one_of_everything(units: str) -> ada.Assembly:
    """The same model in either unit: lengths are written in metres and go through ``s``"""
    f = {"m": 1.0, "mm": 1000.0}[units]
    u = dict(units=units)

    def s(*lengths):
        return tuple(float(c) * f for c in lengths)

    def points(pts):
        return [s(*p) for p in pts]

    def section(name, sec_type, **dimensions):
        return ada.Section(name, sec_type, **{k: v * f for k, v in dimensions.items()}, **u)

    def frame(*origin):
        return ada.Placement(s(*origin), xdir=(0, 1, 0), zdir=(0, 0, 1))

    flanges = dict(w_top=0.15, w_btn=0.15, t_w=0.0071, t_ftop=0.0107, t_fbtn=0.0107)
    beam_i = section("I300", "IPE", h=0.3, r=0.015, **flanges)
    beam_i2 = section("I200", "IPE", h=0.2, r=0.015, **flanges)
    box = section("box", "BOX", h=0.2, w_top=0.2, w_btn=0.2, t_w=0.01, t_ftop=0.01, t_fbtn=0.01, r=0.015, r_inner=0.01)
    poly = ada.Section("poly", "POLY", outer_poly=CurvePoly2d(points([(0, 0), (0.1, 0), (0.1, 0.2)])), **u)

    part = ada.Part("part", placement=frame(1, 2, 3), **u)
    part.add_section(section("unused", "IPE", h=0.4, r=0.01, **flanges))

    straight = ada.Beam("straight", s(0, 0, 0), s(4, 0, 0), box, e1=s(0, 0, 0.1), e2=s(0, 0.05, 0), **u)
    straight.placement = frame(0.1, 0.2, 0.3)
    straight.add_boolean(ada.PrimBox("box_cut", s(1, -0.1, -0.05), s(1.2, 0.1, 0.05), placement=frame(0, 0, 0.01), **u))
    straight.add_boolean(ada.BoolHalfSpace(s(3.9, 0, 0), (1, 0, 0), name="end_cut", plane_geo_width=f, **u))
    path = geo_cu.IndexedPolyCurve([geo_cu.Edge(s(0, 7, 0), s(3, 7, 0)), geo_cu.Edge(s(3, 7, 0), s(3, 8, 0))])
    arc = geo_cu.ArcLine(ada.Point(*s(0, 9, 0)), ada.Point(*s(1, 9.5, 0)), ada.Point(*s(2, 9, 0)))
    for beam in (
        straight,
        ada.Beam("outline", s(0, 1, 0), s(4, 1, 0), poly, **u),
        ada.BeamTapered("tapered", s(0, 2, 0), s(4, 2, 0), beam_i, beam_i2, **u),
        ada.BeamRevolve("revolved", ada.CurveRevolve(s(0, 3, 0), s(2, 5, 0), 2 * f, (0, 0, 1)), beam_i, **u),
        ada.BeamSweep("swept", [s(0, 6, 0), s(3, 6, 0, 0.5), s(3, 8, 0)], beam_i, **u),
        ada.BeamSweep("swept_exactly", path, beam_i, **u),
        ada.BeamCurved("curved", s(0, 9, 0), s(2, 9, 0), arc, beam_i, **u),
    ):
        part.add_beam(beam)

    corners = [s(0, 0), s(1, 0), s(1, 1, 0.1), s(0, 1)]
    part.add_plate(ada.Plate("plate", corners, 0.01 * f, origin=s(0, 0, 2), placement=frame(0.1, 0, 0), **u))

    tube = section("tube", "PIPE", r=0.1, wt=0.005)
    pipe = ada.Pipe("pipe", points([(0, 0, 0), (1, 0, 0), (1, 1, 0), (1, 1, 2)]), tube, place=frame(0, 0, 4), **u)
    part.add_pipe(pipe)

    wall = ada.Wall("wall", points([(0, 0, 5), (5, 0, 5), (5, 5, 5)]), 3 * f, 0.15 * f, frame(1, 0, 0), "LEFT", **u)
    wall.add_insert(Window("window", *s(1.5, 1, 0.15), **u), 0, *s(1, 1.2))
    wall.add_insert(Door("door", *s(1, 2, 0.15), **u), 1, *s(1, 0))
    part.add_wall(wall)

    flat = dict(normal=(0, 0, 1), xdir=(1, 0, 0), **u)
    for shape in (
        ada.PrimBox("box", s(0, 0, 0), s(1, 1, 1), origin=s(1, 1, 1), mass=5, cog=s(0.5, 0.5, 0.4), **u),
        ada.PrimCyl("cylinder", s(0, 0, 0), s(0, 0, 1), 0.2 * f, mass=3, cog=s(0, 0, 0.5), **u),
        ada.PrimCone("cone", s(0, 0, 0), s(0, 0, 1), 0.2 * f, **u),
        ada.PrimSphere("sphere", s(0, 0, 1), 0.3 * f, **u),
        ada.PrimExtrude("extrusion", points(SQUARE), 0.5 * f, origin=s(0, 0, 1), **flat),
        ada.PrimRevolve("revolution", points([(1, 0), (2, 0), (2, 1), (1, 1)]), 90.0, origin=s(0, 1, 0), **flat),
        ada.PrimSweep("sweep", [s(0, 0, 0), s(0, 0, 1, 0.2), s(1, 0, 1)], points([(0, 0), (0.1, 0), (0.1, 0.1)]), **u),
        PrimFace("face", points(SQUARE), origin=s(0, 0, 1), **flat),
    ):
        part.add_shape(shape)

    # Made without a unit: they are in the one of the part
    part.add_mass(MassPoint("mass", s(1, 2, 3), 10.0, radius=0.2 * f))
    groove = points([(0, 0), (0.01, 0), (0, 0.01)])
    spacing = IntermittentSpec(0.2 * f, 0.1 * f)
    part.add_weld(
        ada.Weld("fillet", s(0, 0, 0), s(1, 0, 0), xdir=(0, 1, 0), throat=0.005 * f, leg1=0.006 * f, groove=groove)
    )
    line = CurveOpen3d([s(0, 0, 0), s(1, 0, 0, 0.2), s(1, 1, 0)])
    part.add_weld(ada.Weld("swept", sweep_curve=line, xdir=(0, 0, 1), throat=0.005 * f, intermittent=spacing))

    equipment = ada.Equipment("pump", 100.0, s(0, 0, 0.5), s(1, 1, 0), *s(2, 1, 1), **u)
    equipment.add_port(ada.Port("in", s(0.5, 0, 0.2), (1, 0, 0)))
    part.add_part(equipment)
    part.instances["pump"] = Instance(equipment, [frame(5, 5, 0)])
    return ada.Assembly("a", **u) / part


#: What is not a length, names a thing by chance, or is made from the rest again when it is asked for
NOT_COMPARED = {
    "_guid",
    "guid",
    "_hash",
    "_id",
    "_parent",
    "_refs",
    "_elem_refs",
    "_idmap",
    "_ifc_store",
    "_bbox",
    "_bbox_inputs",
    "_occ_cache",
    "_abs_memo",
    "_direction",
    "_computed_placement",
    "_raw_points",
    "_seg_index",
    "rot_matrix",
    "_xdir",
    "_ydir",
    "_zdir",
    "_tol",
    "_welds_for_cache",
}


def _differences(a, b, path="", seen=None, atol=None) -> list[str]:
    """Where ``a`` is not ``b``, to a micrometre: the points of a pipe are rounded to 1e-6 of the unit it is made in."""
    seen = set() if seen is None else seen
    atol = 1.1e-6 * ada.Units.get_scale_factor("m", b.units) if atol is None else atol
    if (id(a), id(b)) in seen or isinstance(a, (ada.Material, Materials)):
        return []
    for built_late in (a, b):
        if isinstance(built_late, CurveOpen3d):
            _ = built_late.segments
        elif hasattr(built_late, "_ensure_built"):
            built_late._ensure_built()
    if callable(a) or (a is None and b is None):
        return []
    if a is None or b is None or (isinstance(a, (bool, str, Enum)) and a != b):
        return [f"{path}: {a} / {b}"]
    if isinstance(a, (bool, str, Enum)):
        return []
    if isinstance(a, (Number, np.ndarray)):
        va, vb = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
        same = va.shape == vb.shape and np.allclose(va, vb, rtol=1e-7, atol=atol)
        return [] if same else [f"{path}: {a} / {b}"]
    seen.add((id(a), id(b)))
    if isinstance(a, dict):
        pairs = [(f"{path}[{k}]", v, b.get(k)) for k, v in a.items()]
    elif isinstance(a, (list, tuple)):
        if len(a) != len(b):
            return [f"{path}: {len(a)} / {len(b)} of them"]
        pairs = [(f"{path}[{getattr(x, 'name', i)}]", x, y) for i, (x, y) in enumerate(zip(a, b))]
    else:
        # Node._units of a plate's outline is only put right when the node gets into a part
        skipped = NOT_COMPARED | ({"_units"} if isinstance(a, ada.Node) else set())
        pairs = [(f"{path}.{k}", v, vars(b).get(k)) for k, v in getattr(a, "__dict__", {}).items() if k not in skipped]
    return [d for where, x, y in pairs for d in _differences(x, y, where, seen, atol)]


@pytest.mark.parametrize("units, other", [("m", "mm"), ("mm", "m")])
def test_a_changed_model_is_the_one_made_in_the_other_unit(units, other):
    model = _one_of_everything(units)
    assert _differences(model, _one_of_everything(other)) != []

    model.units = other
    assert _differences(model, _one_of_everything(other)) == []

    model.units = units
    assert _differences(model, _one_of_everything(units)) == []


def test_material_values_are_si_in_either_unit():
    a = _one_of_everything("m")
    before = [(m.model.E, m.model.rho, m.model.sig_y) for p in a.get_all_subparts() for m in p.materials]
    a.units = "mm"
    assert [(m.model.E, m.model.rho, m.model.sig_y) for p in a.get_all_subparts() for m in p.materials] == before


def _meshed(kind: str, parts: int = 1) -> ada.Assembly:
    """A cantilever in m: two beams with offsets, one of them tapered, or a plate"""
    flanges = dict(t_w=0.0056, t_ftop=0.0085, t_fbtn=0.0085, r=0.012)
    a = ada.Assembly("a")
    for i in range(parts):
        part = a.add_part(ada.Part(f"p{i}"))
        if kind == "line":
            small = ada.Section("small", "IPE", h=0.2, w_top=0.1, w_btn=0.1, **flanges)
            deep = ada.Section("deep", "IPE", h=0.3, w_top=0.15, w_btn=0.15, **flanges)
            part.add_beam(ada.Beam("straight", (0, i, 0), (2, i, 0), small, e1=(0, 0, 0.1), e2=(0, 0, 0.1)))
            part.add_beam(ada.BeamTapered("tapered", (2, i, 0), (4, i, 0), deep, small))
        else:
            part.add_plate(ada.Plate("pl", SQUARE, 0.01, origin=(0, 2 * i, 0)))
        part.fem = part.to_fem_obj(0.5, kind)
        held = part.fem.add_set(FemSet(f"held{i}", [n for n in part.fem.nodes if abs(n.p[0]) < 1e-9], "nset"))
        a.fem.add_bc(Bc(f"fix{i}", held, [1, 2, 3, 4, 5, 6]))
    a.fem.add_step(StepImplicitStatic("static", nl_geom=False)).add_load(LoadGravity("g"))
    return a


def _deck(a: ada.Assembly, fem_format: str, folder) -> dict[str, bytes]:
    a.to_fem("deck", fem_format, scratch_dir=folder, overwrite=True)
    files = {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}
    assert files
    # The assembly several parts are merged into for the deck is a new one, with a new guid, each time
    return {name: re.sub(rb'"assembly_guid": "[^"]*"', b"", data) for name, data in files.items()}


@pytest.mark.parametrize("parts", [1, 2])
@pytest.mark.parametrize("kind", ["line", "shell"])
@pytest.mark.parametrize("fem_format", ["code_aster", "calculix", "usfos"])
def test_a_mesh_gives_the_same_deck_when_its_model_changes_unit(fem_format, kind, parts, tmp_path):
    """No writer of an FE deck converts material values, so a mesh in m fits them and one in mm would not."""
    a = _meshed(kind, parts)
    first = _deck(a, fem_format, tmp_path / "first")
    for i, units in enumerate(("mm", "m", "mm")):
        a.units = units
        assert _deck(a, fem_format, tmp_path / f"{i}") == first


def test_a_mesh_made_after_the_change_is_in_the_new_unit():
    a = _meshed("line")
    a.units = "mm"
    part = a.parts["p0"]
    old = part.fem
    part.fem = part.to_fem_obj(500, "line")
    assert (old.units, old.nodes.to_np_array()[:, 0].max()) == (Units.M, 4.0)
    assert (part.fem.units, part.fem.nodes.to_np_array()[:, 0].max()) == (Units.MM, 4000.0)
    assert sorted(fs.section.h for fs in old.sections) == pytest.approx([0.2, 0.3])
    assert sorted(fs.section.h for fs in part.fem.sections) == pytest.approx([200, 300])


def _mesh_of_one_section() -> tuple[ada.Part, ada.Section]:
    """A mesh built by hand: two elements with an FEM section each, and a section no beam uses"""
    part = ada.Part("p")
    sec = part.add_section(ada.Section("s", "IPE", h=0.2, w_top=0.1, w_btn=0.1, t_w=0.005, t_ftop=0.008, t_fbtn=0.008))
    nodes = [part.fem.nodes.add(ada.Node((i, 0, 0), i + 1)) for i in range(3)]
    for i in range(2):
        elem = part.fem.add_elem(Elem(i + 1, nodes[i : i + 2], "LINE"))
        elset = part.fem.add_set(FemSet(f"e{i}", [elem], "elset"))
        part.fem.add_section(FemSection(f"fs{i}", "line", elset, ada.Material("S355"), sec, local_z=(0, 0, 1)))
    return part, sec


def test_a_mesh_has_one_copy_of_a_section_only_it_uses():
    part, sec = _mesh_of_one_section()
    area = sec.properties.Ax
    part.units = "mm"
    meshed = {id(fs.section): fs.section for fs in part.fem.sections}
    assert len(meshed) == 1
    (own,) = meshed.values()
    assert (own.h, own.units, own.properties.Ax, own.id, own.name) == (0.2, Units.M, area, sec.id, "s")
    assert own.properties.parent is own
    assert (sec.h, sec.units) == (200, Units.MM)
    assert sec.properties.Ax == pytest.approx(area * 1e6)


def test_a_section_given_to_a_mesh_later_stays_with_it():
    part, sec = _mesh_of_one_section()
    other = part.add_section(ada.Section("other", "TUB", r=0.1, wt=0.01))
    part.fem.sections[0].section = other
    part.units = "mm"
    assert [fs.section.units for fs in part.fem.sections] == [Units.M, Units.M]
    assert part.fem.sections[0].section.r == 0.1


@pytest.mark.parametrize("array_backed", [True, False])
def test_beams_made_from_a_mesh_leave_it_when_they_are_converted(array_backed, monkeypatch):
    monkeypatch.setattr(Config(), "meshing_array_backed", array_backed)
    part, _ = _mesh_of_one_section()
    part.create_objects_from_fem()
    part.units = "mm"
    assert [n.p[0] for n in part.fem.nodes] == [0, 1, 2]
    assert [bm.n2.p[0] for bm in part.beams] == [1000, 2000]
    assert [fs.section.h for fs in part.fem.sections] == [0.2, 0.2]


def test_sections_that_are_one_are_merged_into_it():
    a = ada.Assembly("a")
    guid = create_guid()
    dimensions = dict(h=0.2, w_top=0.1, w_btn=0.1, t_w=0.005, t_ftop=0.008, t_fbtn=0.008)
    for i in range(2):
        sec = ada.Section("s", "IPE", guid=guid, **dimensions)
        part = a.add_part(ada.Part(f"p{i}"))
        for j in range(3):
            part.add_beam(ada.Beam(f"b{i}{j}", (0, i, j), (1, i, j), sec))
        part.fem = part.to_fem_obj(0.5, "line")
    a.move_all_mats_and_sec_here_from_subparts()
    (sec,) = a.sections
    assert all(bm.section is sec for part in a.parts.values() for bm in part.beams)
    assert all(fs.section is sec for part in a.parts.values() for fs in part.fem.sections)


def test_what_two_objects_hold_is_converted_once():
    curve = CurvePoly2d(SQUARE, origin=(0, 0, 2), normal=(0, 0, 1), xdir=(1, 0, 0))
    shared = ada.Placement((1, 0, 0))
    arc = ada.CurveRevolve((0, 3, 0), (2, 5, 0), 2.0, (0, 0, 1))
    line = CurveOpen3d([(0, 0, 0), (1, 0, 0), (1, 1, 0)])
    sec = ada.Section("s", "BOX", h=0.2, w_top=0.2, w_btn=0.2, t_w=0.01, t_ftop=0.01, t_fbtn=0.01, r=0.02, r_inner=0.01)
    plates = [ada.Plate(f"pl{i}", curve, 0.01) for i in range(2)]
    walls = [ada.Wall(f"w{i}", [(0, 0, 0), (1, 0, 0)], 1.0, 0.1, shared) for i in range(2)]
    beams = [ada.BeamRevolve(f"bm{i}", arc, sec) for i in range(2)]
    welds = [ada.Weld(f"we{i}", sweep_curve=line, xdir=(0, 0, 1), throat=0.005) for i in range(2)]
    part = ada.Part("p")
    for obj in (*plates, *walls, *beams, *welds):
        part.add_object(obj)

    (ada.Assembly("a") / part).units = "mm"
    assert [pl.poly.get_area() for pl in plates] == pytest.approx([1e6] * 2)
    assert [pl.poly.origin.tolist() for pl in plates] == [[0, 0, 2000]] * 2
    assert [w.placement.origin.tolist() for w in walls] == [[1000, 0, 0]] * 2
    assert [bm.curve.radius for bm in beams] == [2000] * 2
    assert [we.sweep_curve.points3d[-1].tolist() for we in welds] == [[1000, 1000, 0]] * 2
    assert (sec.h, sec.r_inner) == pytest.approx((200, 10))


def test_an_outline_made_from_segments_keeps_its_arc():
    p = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
    arc = ArcSegment(p[2], p[3], midpoint=(0.5, 1.2, 0))
    plate = ada.Plate.from_segments(
        "pl", [LineSegment(p[0], p[1]), LineSegment(p[1], p[2]), arc, LineSegment(p[3], p[0])], 0.01
    )
    area = plate.poly.get_area()
    plate.units = "mm"
    assert sum(isinstance(seg, ArcSegment) for seg in plate.poly.segments3d) == 1
    assert plate.poly.get_area() == pytest.approx(area * 1e6)


def test_the_nodes_of_a_part_are_found_where_they_are_now():
    part = ada.Part("p", units="mm")
    part.add_plate(ada.Plate("pl", [(0, 0), (1000, 0), (1000, 1000), (0, 1000)], 10, units="mm"))
    part.add_beam(ada.Beam("bm", (1000, 1000, 0), (1000, 1000, 3000), "IPE300", units="mm"))
    part.units = "m"
    beam = part.beams.from_name("bm")
    assert beam.n1.p.tolist() == [1, 1, 0]
    assert part.nodes.get_by_volume((1, 1, 0)) == [beam.n1]
    assert part.nodes.add(ada.Node((1, 1, 0))) is beam.n1


def test_a_mass_and_a_weld_with_a_unit_are_converted_into_the_part():
    part = ada.Part("p", units="mm")
    mass = part.add_mass(MassPoint("m", (1, 2, 3), 10.0, units="m"))
    weld = part.add_weld(ada.Weld("w", (0, 0, 0), (1, 0, 0), xdir=(0, 1, 0), throat=0.005, units="m"))
    assert mass.cog.tolist() == [1000, 2000, 3000]
    assert mass.mass == 10.0
    assert (weld.p2.p.tolist(), weld.throat, weld.geometry.extrude_depth) == ([1000, 0, 0], 5.0, 1000.0)


@pytest.mark.parametrize("name", ["w_top", "w_btn", "wt", "r", "r_inner"])
def test_a_new_dimension_gives_new_section_properties(name):
    if name == "wt":
        sec, value = ada.Section("s", "TUB", r=0.1, wt=0.01), 0.02
    else:
        walls = dict(t_w=0.01, t_ftop=0.01, t_fbtn=0.01)
        sec = ada.Section("s", "BOX" if name.startswith("r") else "IPE", h=0.3, w_top=0.15, w_btn=0.15, **walls)
        value = 0.02 if name.startswith("r") else 0.3
    _ = sec.properties
    setattr(sec, name, value)
    dimensions = {k: getattr(sec, k) for k in ("h", "w_top", "w_btn", "t_w", "t_ftop", "t_fbtn", "r", "r_inner", "wt")}
    assert sec.properties == ada.Section("fresh", sec.type, **dimensions).properties


def test_a_copied_section_has_every_dimension():
    dimensions = dict(h=0.2, w_top=0.2, w_btn=0.2, t_w=0.01, t_ftop=0.01, t_fbtn=0.01, r=0.02, r_inner=0.01)
    sec = ada.Section("s", "BOX", **dimensions)
    assert sec.copy_to("copy").equal_props(sec)
