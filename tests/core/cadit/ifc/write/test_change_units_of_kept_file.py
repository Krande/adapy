"""The unit of a model is changed after ifcopenshell read or wrote it: the IFC file it keeps follows.

What is written is measured with ifcopenshell, not with adapy's own reader."""

from __future__ import annotations

import re

import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.guid
import ifcopenshell.util.unit
import numpy as np
import pytest

import ada
from ada.cadit.ifc import store as ifc_store_module
from ada.cadit.ifc.units_conversion import convert_length_units_in_place

WRITERS = [None, "ifcopenshell", "native"]
DIRECTIONS = [("m", "mm"), ("mm", "m")]
PER_METRE = {"m": 1.0, "mm": 1000.0}


def _sizes(source) -> dict[str, tuple]:
    """The corners, in metres, of the bounding box of each product with a body, by its name."""
    f = source if isinstance(source, ifcopenshell.file) else ifcopenshell.open(str(source))
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    sizes = {}
    for product in f.by_type("IfcProduct"):
        if product.Representation is None or product.is_a("IfcOpeningElement"):
            continue
        verts = np.reshape(ifcopenshell.geom.create_shape(settings, product).geometry.verts, (-1, 3))
        sizes[product.Name] = (*verts.min(axis=0), *verts.max(axis=0))
    return sizes


def _box(name: str, units: str, x: float = 0.0, side: float = 1.0) -> ada.PrimBox:
    k = PER_METRE[units]
    return ada.PrimBox(name, (x * k, 0, 0), ((x + side) * k, side * k, side * k), units=units)


def _model(units: str, level: float) -> ada.Assembly:
    """A box, a beam, and a plate with a hole, in a part that is moved up by ``level`` metres."""
    k = PER_METRE[units]
    plate = ada.Plate("plate", [(0, 0), (2 * k, 0), (2 * k, k), (0, k)], 0.02 * k, units=units)
    hole = ada.PrimCyl("hole", (k, 0.5 * k, -k), (k, 0.5 * k, k), 0.1 * k, units=units)
    plate.add_boolean(hole)
    beam = ada.Beam("beam", (0, 2 * k, 0), (3 * k, 2 * k, 0), "IPE300", units=units, metadata={"props": {"ratio": 0.5}})
    part = ada.Part("part", units=units, placement=ada.Placement((0, 0, level * k)))
    return ada.Assembly("model", units=units) / (part / [_box("box", units), beam, plate])


def _level(how: str, writer: str | None) -> float:
    """How high the part of the model is: 0 where a file is written from objects that were read, as a beam's own
    placement does not follow a change of its unit, and the file that is kept has no part in that."""
    return 0.0 if how == "native" or (how == "ifcopenshell" and writer == "native") else 5.0


def _kept(units: str, how: str, tmp_path, writer="ifcopenshell", level=5.0) -> ada.Assembly:
    """The model with what ``how`` leaves it: read by a reader, or written once by ``writer``."""
    model = _model(units, level)
    path = tmp_path / "source.ifc"
    model.to_ifc(path, writer=writer)
    return model if how == "written" else ada.from_ifc(path, units=units, reader=how)


@pytest.mark.parametrize("twice", [False, True], ids=["once", "twice"])
@pytest.mark.parametrize("before,after", DIRECTIONS)
@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("how", ["ifcopenshell", "native", "written"])
def test_sizes_after_a_change_of_unit(tmp_path, how, writer, before, after, twice):
    level = _level(how, writer)
    model = _kept(before, how, tmp_path, writer=writer if how == "written" else "ifcopenshell", level=level)
    expected = _sizes(tmp_path / "source.ifc")
    assert expected["box"] == pytest.approx((0, 0, level, 1, 1, level + 1))

    for units in (after, before) if twice else (after,):
        model.units = units
        out = tmp_path / f"{units}.ifc"
        model.to_ifc(out, writer=writer)

        written = ifcopenshell.open(str(out))
        assert ifcopenshell.util.unit.calculate_unit_scale(written) == pytest.approx(1 / PER_METRE[units])
        sizes = _sizes(written)
        assert sizes.keys() == expected.keys()
        for name, corners in expected.items():
            assert sizes[name] == pytest.approx(corners, abs=2e-4), name


@pytest.mark.parametrize("before,after", DIRECTIONS)
@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("how", ["ifcopenshell", "written"])
def test_sizes_with_objects_added_changed_and_removed_in_between(tmp_path, how, writer, before, after):
    level = _level(how, writer)
    model = _kept(before, how, tmp_path, level=level)
    part = model.get_by_name("part")
    expected = _sizes(tmp_path / "source.ifc")
    for number, units in enumerate((after, before)):
        k = PER_METRE[units]
        part.add_shape(_box(f"early{number}", model.units.value, x=10.0))
        model.units = units
        part.add_shape(_box(f"late{number}", units, x=20.0))
        part.add_beam(ada.Beam(f"new{number}", (0, 0, 0), (0, 0, k), "IPE300", units=units))  # a section in the file
        x = 0.5 + number
        drill = ada.PrimCyl(f"drill{number}", (x * k, 0.5 * k, -k), (x * k, 0.5 * k, k), 0.1 * k, units=units)
        model.get_by_name("plate").add_boolean(drill)
        if number == 0:
            model.get_by_name("box").remove()

        out = tmp_path / f"{units}.ifc"
        model.to_ifc(out, writer=writer)

        expected[f"early{number}"] = (10, 0, level, 11, 1, level + 1)
        expected[f"late{number}"] = (20, 0, level, 21, 1, level + 1)
        sizes = _sizes(out)
        for name, corners in expected.items():
            if name != "box":  # removed: what becomes of it in the file is not the unit's business
                assert sizes[name] == pytest.approx(corners, abs=2e-4), name
        bottom, top = np.reshape(sizes[f"new{number}"], (2, 3))
        assert (bottom[2], top[2]) == pytest.approx((level, level + 1))
        assert sorted(top - bottom) == pytest.approx([0.15, 0.3, 1.0], abs=2e-4)


def _foreign_file(units: str, schema: str = "IFC4") -> ifcopenshell.file:
    """A small file with what adapy does not write itself: a type, quantities, typed properties, values with a unit of
    their own, a derived unit that shares the length unit, and a place on a map."""
    k = PER_METRE[units]
    f = ifcopenshell.file(schema=schema)
    new = f.create_entity
    guid = ifcopenshell.guid.new
    prefix = "MILLI" if units == "mm" else None
    length = new("IfcSIUnit", UnitType="LENGTHUNIT", Prefix=prefix, Name="METRE")
    area = new("IfcSIUnit", UnitType="AREAUNIT", Prefix=prefix, Name="SQUARE_METRE")
    volume = new("IfcSIUnit", UnitType="VOLUMEUNIT", Prefix=prefix, Name="CUBIC_METRE")
    mass = new("IfcSIUnit", UnitType="MASSUNIT", Prefix="KILO", Name="GRAM")
    per_length = new(
        "IfcDerivedUnit",
        Elements=[new("IfcDerivedUnitElement", mass, 1), new("IfcDerivedUnitElement", length, -1)],
        UnitType="MASSPERLENGTHUNIT",
    )
    size = new("IfcDimensionalExponents", 1, 0, 0, 0, 0, 0, 0)
    metre = new("IfcSIUnit", UnitType="LENGTHUNIT", Name="METRE")
    inch = new(
        "IfcConversionBasedUnit",
        Dimensions=size,
        UnitType="LENGTHUNIT",
        Name="inch",
        ConversionFactor=new("IfcMeasureWithUnit", new("IfcLengthMeasure", 0.0254), metre),
    )

    origin = new("IfcCartesianPoint", (0.0, 0.0, 0.0))
    axes = new("IfcAxis2Placement3D", origin)
    context = new("IfcGeometricRepresentationContext", "Body", "Model", 3, 1e-5 * k, axes)
    project = new(
        "IfcProject",
        GlobalId=guid(),
        Name="project",
        RepresentationContexts=[context],
        UnitsInContext=new("IfcUnitAssignment", [length, area, volume, per_length]),
    )
    site = new("IfcSite", GlobalId=guid(), Name="site", RefElevation=12.0 * k)
    new("IfcRelAggregates", GlobalId=guid(), RelatingObject=project, RelatedObjects=[site])
    crs = new("IfcProjectedCRS", Name="EPSG:25832", MapUnit=metre)
    new("IfcMapConversion", context, crs, 5000.0, 6000.0, 7.0, 1.0, 0.0, 1.0 / k)

    def solid(x, y, z):
        centre = new("IfcAxis2Placement2D", new("IfcCartesianPoint", (0.0, 0.0)))
        profile = new("IfcRectangleProfileDef", "AREA", "profile", centre, x * k, y * k)
        body = new("IfcExtrudedAreaSolid", profile, axes, new("IfcDirection", (0.0, 0.0, 1.0)), z * k)
        return new(
            "IfcProductDefinitionShape",
            None,
            None,
            [new("IfcShapeRepresentation", context, "Body", "SweptSolid", [body])],
        )

    at = new("IfcAxis2Placement3D", new("IfcCartesianPoint", (3.0 * k, 4.0 * k, 5.0 * k)))
    proxy = new(
        "IfcBuildingElementProxy",
        GlobalId=guid(),
        Name="proxy",
        ObjectPlacement=new("IfcLocalPlacement", None, at),
        Representation=solid(1.0, 2.0, 3.0),
    )
    opening = new(
        "IfcOpeningElement",
        GlobalId=guid(),
        Name="opening",
        ObjectPlacement=new("IfcLocalPlacement", proxy.ObjectPlacement, axes),
        Representation=solid(0.5, 0.5, 1.0),
    )
    new("IfcRelVoidsElement", GlobalId=guid(), RelatingBuildingElement=proxy, RelatedOpeningElement=opening)
    new("IfcRelContainedInSpatialStructure", GlobalId=guid(), RelatedElements=[proxy], RelatingStructure=site)
    kind = new("IfcBuildingElementProxyType", GlobalId=guid(), Name="kind", PredefinedType="NOTDEFINED")
    new("IfcRelDefinesByType", GlobalId=guid(), RelatedObjects=[proxy], RelatingType=kind)
    steel = new("IfcMaterial", "steel")
    new("IfcRelAssociatesMaterial", GlobalId=guid(), RelatedObjects=[proxy], RelatingMaterial=steel)
    density = new("IfcPropertySingleValue", "MassDensity", None, new("IfcMassDensityMeasure", 7850.0))
    new("IfcMaterialProperties", Name="Pset_MaterialCommon", Properties=[density], Material=steel)

    def single(name, measure, value, unit=None):
        return new("IfcPropertySingleValue", name, None, new(measure, value), unit)

    values = [
        single("length", "IfcPositiveLengthMeasure", 1.5 * k),
        single("area", "IfcAreaMeasure", 2.5 * k**2),
        single("volume", "IfcVolumeMeasure", 3.5 * k**3),
        single("ratio", "IfcRatioMeasure", 0.25),
        single("number", "IfcReal", 42.0),
        single("weight", "IfcMassPerLengthMeasure", 9.0),
        single("inches", "IfcLengthMeasure", 10.0, inch),
        new("IfcPropertyListValue", "list", None, [new("IfcLengthMeasure", v * k) for v in (1.0, 2.0)]),
        new("IfcPropertyListValue", "list_in_inches", None, [new("IfcLengthMeasure", 4.0)], inch),
        new("IfcPropertyBoundedValue", "bounds", None, new("IfcLengthMeasure", 8.0 * k), new("IfcLengthMeasure", k)),
        new(
            "IfcPropertyTableValue",
            "table",
            None,
            [new("IfcLengthMeasure", 6.0 * k)],
            [new("IfcLengthMeasure", 7.0)],
            DefinedUnit=inch,
        ),
    ]
    properties = new("IfcPropertySet", GlobalId=guid(), Name="properties", HasProperties=values)
    quantities = new(
        "IfcElementQuantity",
        GlobalId=guid(),
        Name="quantities",
        Quantities=[
            new("IfcQuantityLength", "q_length", None, None, 3.0 * k),
            new("IfcQuantityLength", "q_inches", None, inch, 5.0),
            new("IfcQuantityArea", "q_area", None, None, 2.0 * k**2),
            new("IfcQuantityVolume", "q_volume", None, None, 6.0 * k**3),
            new("IfcQuantityCount", "q_count", None, None, 7),
            new("IfcQuantityWeight", "q_weight", None, None, 8.0),
        ],
    )
    for definition in (properties, quantities):
        new(
            "IfcRelDefinesByProperties",
            GlobalId=guid(),
            RelatedObjects=[proxy],
            RelatingPropertyDefinition=definition,
        )
    return f


def _assert_foreign_content(f: ifcopenshell.file, units: str) -> None:
    k = PER_METRE[units]
    prefix = "MILLI" if units == "mm" else None

    (assignment,) = f.by_type("IfcUnitAssignment")
    stated = {unit.UnitType: unit for unit in assignment.Units}
    assert len(assignment.Units) == 4
    assert [stated[t].Prefix for t in ("LENGTHUNIT", "AREAUNIT", "VOLUMEUNIT")] == [prefix] * 3

    properties = {p.Name: p for p in f.by_type("IfcProperty")}
    single = {name: p.NominalValue.wrappedValue for name, p in properties.items() if p.is_a("IfcPropertySingleValue")}
    assert single["length"] == pytest.approx(1.5 * k)
    assert properties["length"].NominalValue.is_a() == "IfcPositiveLengthMeasure"
    assert single["area"] == pytest.approx(2.5 * k**2)
    assert single["volume"] == pytest.approx(3.5 * k**3)
    unchanged = ("ratio", "number", "weight", "inches", "MassDensity")
    assert [single[name] for name in unchanged] == [0.25, 42.0, 9.0, 10.0, 7850.0]
    assert properties["inches"].Unit.ConversionFactor.ValueComponent.wrappedValue == 0.0254
    assert [v.wrappedValue for v in properties["list"].ListValues] == pytest.approx([k, 2.0 * k])
    assert properties["list_in_inches"].ListValues[0].wrappedValue == 4.0
    assert properties["bounds"].UpperBoundValue.wrappedValue == pytest.approx(8.0 * k)
    assert properties["bounds"].LowerBoundValue.wrappedValue == pytest.approx(k)
    assert properties["table"].DefiningValues[0].wrappedValue == pytest.approx(6.0 * k)
    assert properties["table"].DefinedValues[0].wrappedValue == 7.0

    quantities = {q.Name: q[3] for q in f.by_type("IfcPhysicalSimpleQuantity")}
    assert quantities == pytest.approx(
        {
            "q_length": 3.0 * k,
            "q_inches": 5.0,
            "q_area": 2.0 * k**2,
            "q_volume": 6.0 * k**3,
            "q_count": 7,
            "q_weight": 8.0,
        }
    )
    site = next(s for s in f.by_type("IfcSite") if s.Name == "site")
    assert site.RefElevation == pytest.approx(12.0 * k)
    assert f.by_type("IfcGeometricRepresentationContext", include_subtypes=False)[0].Precision == pytest.approx(
        1e-5 * k
    )

    # A map in metres: where the model is on it stays, and the scale to it follows the model
    (on_map,) = f.by_type("IfcMapConversion")
    assert (on_map.Eastings, on_map.Northings, on_map.OrthogonalHeight) == (5000.0, 6000.0, 7.0)
    assert on_map.Scale == pytest.approx(1.0 / k)
    assert on_map.TargetCRS.MapUnit.Prefix is None


@pytest.mark.parametrize("before,after", DIRECTIONS)
def test_what_only_the_source_file_has_is_kept_and_converted(tmp_path, before, after):
    path = tmp_path / "foreign.ifc"
    source = _foreign_file(before)
    _assert_foreign_content(source, before)
    source.write(str(path))
    # 9 kg for each length unit the derived unit names, whatever the lengths are in
    names = ("IfcDerivedUnit", "IfcSIUnit")
    weight_scale = ifcopenshell.util.unit.get_unit_scale(source.by_type(names[0])[0])
    expected = _sizes(source)
    assert expected["proxy"] == pytest.approx((2.5, 3, 5, 3.5, 5, 8))

    model = ada.from_ifc(path, units=before, reader="ifcopenshell")
    for units in (after, before, after):
        model.units = units
        out = tmp_path / f"{units}.ifc"
        model.to_ifc(out)
        written = ifcopenshell.open(str(out))

        _assert_foreign_content(written, units)
        assert _sizes(written)["proxy"] == pytest.approx(expected["proxy"])
        assert ifcopenshell.util.unit.get_unit_scale(written.by_type(names[0])[0]) == pytest.approx(weight_scale)
        kinds = {root.GlobalId: root.is_a() for root in written.by_type("IfcRoot")}
        assert {root.GlobalId: root.is_a() for root in source.by_type("IfcRoot")}.items() <= kinds.items()
        (proxy,) = written.by_type("IfcBuildingElementProxy")
        assert proxy.IsTypedBy[0].RelatingType.Name == "kind"
        assert proxy.HasAssociations[0].RelatingMaterial.Name == "steel"
        assert proxy.HasOpenings[0].RelatedOpeningElement.Name == "opening"
        assert proxy.ContainedInStructure[0].RelatingStructure.Name == "site"
    assert len(written.by_type(names[1])) <= len(source.by_type(names[1])) + 1  # not one more for each change


@pytest.mark.parametrize("writer", WRITERS)
def test_the_file_and_its_entities_stay_the_ones_they_were(tmp_path, writer):
    """Whoever holds an entity of the file (an owner history, a product) has one of the file that is written."""
    model = _kept("m", "ifcopenshell", tmp_path, level=_level("ifcopenshell", writer))
    store = model.ifc_store
    f = store.f
    held = {entity.id(): entity for entity in f}
    guids = {root.GlobalId for root in f.by_type("IfcRoot")}

    model.units = "mm"
    model.to_ifc(tmp_path / "out.ifc", writer=writer)

    assert model.ifc_store is store and store.f is f
    written = ifcopenshell.open(str(tmp_path / "out.ifc"))
    if writer != "native":
        assert guids <= {root.GlobalId for root in written.by_type("IfcRoot")}
    for number, entity in held.items():
        assert f.by_id(number) == entity
    beam = next(e for e in held.values() if e.is_a("IfcBeam"))
    assert np.allclose(_sizes(f)["beam"], _sizes(written)["beam"], atol=2e-4)
    assert beam.Name == "beam"


def test_the_file_is_converted_once_and_only_when_it_is_needed(tmp_path, monkeypatch):
    model = _kept("m", "ifcopenshell", tmp_path)
    calls = []

    def counted(f, units):
        calls.append(units.value)
        convert_length_units_in_place(f, units)

    monkeypatch.setattr(ifc_store_module, "convert_length_units_in_place", counted)
    before = model.ifc_store.f.to_string()

    model.units = "mm"
    model.units = "m"
    assert model.ifc_store.f.to_string() == before
    assert calls == []

    model.units = "mm"
    model.units = "m"
    model.units = "mm"
    assert calls == []
    assert ifcopenshell.util.unit.calculate_unit_scale(model.ifc_store.f) == pytest.approx(0.001)
    model.to_ifc(tmp_path / "out.ifc")
    assert calls == ["mm"]


def test_there_and_back_gives_the_same_file():
    f = _foreign_file("m")
    text = f.to_string()
    for units in (ada.Units.MM, ada.Units.M):
        convert_length_units_in_place(f, units)

    def numbers(spf):
        return [float(v) for v in re.findall(r"(?<![#\w.])-?\d+\.\d*(?:E[-+]?\d+)?", spf.split("DATA;")[1])]

    def rest(spf):
        return re.findall(r"^#\d+=(\w+)", spf, flags=re.M)

    assert rest(f.to_string())[: len(rest(text))] == rest(text)
    assert numbers(f.to_string()) == pytest.approx(numbers(text), rel=1e-12)


def test_a_map_by_property_sets_in_ifc2x3():
    f = ifcopenshell.file(schema="IFC2X3")
    metre = f.create_entity("IfcSIUnit", UnitType="LENGTHUNIT", Name="METRE")
    f.create_entity("IfcProject", GlobalId="p", UnitsInContext=f.create_entity("IfcUnitAssignment", [metre]))

    def single(name, measure, value):
        return f.create_entity("IfcPropertySingleValue", name, None, f.create_entity(measure, value))

    crs = [single("MapUnit", "IfcIdentifier", "METRE")]
    conversion = [single("Eastings", "IfcLengthMeasure", 5000.0)]
    f.create_entity("IfcPropertySet", GlobalId="a", Name="ePSet_ProjectedCRS", HasProperties=crs)
    f.create_entity("IfcPropertySet", GlobalId="b", Name="ePSet_MapConversion", HasProperties=conversion)

    convert_length_units_in_place(f, ada.Units.MM)

    values = {p.Name: p.NominalValue.wrappedValue for p in f.by_type("IfcPropertySingleValue")}
    assert values == {"MapUnit": "METRE", "Eastings": 5000.0, "Scale": pytest.approx(0.001)}


@pytest.mark.parametrize(
    "surface,point,line",
    [
        ("IfcPlane", (2000.0, 3000.0), (3000.0, 4000.0)),
        ("IfcCylindricalSurface", (2.0, 3000.0), (3.0, 4000.0)),
        ("IfcSphericalSurface", (2.0, 3.0), (3.0, 4.0)),
    ],
)
def test_parameters_on_a_surface_are_converted_where_they_are_lengths(surface, point, line):
    """The points of a curve on a surface are its parameters: angles around a cylinder, and lengths along it."""
    f = ifcopenshell.file(schema="IFC4")
    new = f.create_entity
    metre = new("IfcSIUnit", UnitType="LENGTHUNIT", Name="METRE")
    new("IfcProject", GlobalId="p", UnitsInContext=new("IfcUnitAssignment", [metre]))
    place = new("IfcAxis2Placement3D", new("IfcCartesianPoint", (1.0, 1.0, 1.0)))
    basis = new(surface, place) if surface == "IfcPlane" else new(surface, place, 0.5)
    vector = new("IfcVector", new("IfcDirection", (0.6, 0.8)), 5.0)
    new("IfcPcurve", basis, new("IfcLine", new("IfcCartesianPoint", (2.0, 3.0)), vector))

    convert_length_units_in_place(f, ada.Units.MM)

    (pcurve,) = f.by_type("IfcPcurve")
    assert pcurve.ReferenceCurve.Pnt.Coordinates == pytest.approx(point)
    vector = pcurve.ReferenceCurve.Dir
    assert np.multiply(_unit(vector.Orientation.DirectionRatios), vector.Magnitude) == pytest.approx(line)
    assert pcurve.BasisSurface.Position.Location.Coordinates == (1000.0, 1000.0, 1000.0)


def _unit(ratios) -> np.ndarray:
    return np.asarray(ratios) / np.linalg.norm(ratios)


def test_a_file_in_inches_follows_to_the_unit_of_the_model():
    f = _foreign_file("m")
    (assignment,) = f.by_type("IfcUnitAssignment")
    inch = f.by_type("IfcConversionBasedUnit")[0]
    assignment.Units = (inch, *assignment.Units[1:])

    convert_length_units_in_place(f, ada.Units.MM)

    assert ifcopenshell.util.unit.calculate_unit_scale(f) == pytest.approx(0.001)
    quantities = {q.Name: q[3] for q in f.by_type("IfcPhysicalSimpleQuantity")}
    assert quantities["q_length"] == pytest.approx(3.0 * 25.4)
    assert quantities["q_inches"] == 5.0
    assert quantities["q_area"] == pytest.approx(2.0e6)  # was in square metres
    assert inch.ConversionFactor.ValueComponent.wrappedValue == 0.0254
