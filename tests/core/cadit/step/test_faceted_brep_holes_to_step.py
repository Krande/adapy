"""An IfcFacetedBrep with a hole in two of its faces, through from_ifc to STEP and back to IFC.

As the body of its product it is read as faces on planes. Mapped or cut by a half space, the ifcopenshell reader gives
a FacetedBrep of plain polygons, which a CAD kernel builds."""

from importlib.metadata import version

import ifcopenshell
import ifcopenshell.guid
import pytest

import ada

old_reader = pytest.mark.skipif(
    tuple(int(n) for n in version("ada-cpp").split(".")[:2]) < (0, 63),
    reason="the reader of an older ada-cpp states the plane of a face against its outline",
)


def _tube_file(path, hole_first=False, use="body"):
    """A block of 2 x 2 x 1 m at (5, 2, 1) with a square hole of 0.6 m through it; ``use``: how its product has it"""
    f = ifcopenshell.file(schema="IFC4")

    def new(name, *args, **kwargs):
        return f.create_entity(name, *args, **kwargs)

    def ring(half, z):
        return [(-half, -half, z), (half, -half, z), (half, half, z), (-half, half, z)]

    top, bottom, hole_top, hole_bottom = ring(1.0, 1.0), ring(1.0, 0.0), ring(0.3, 1.0), ring(0.3, 0.0)
    faces = [[top, hole_top[::-1]], [bottom[::-1], hole_bottom]]
    for i in range(4):
        j = (i + 1) % 4
        faces.append([[bottom[i], bottom[j], top[j], top[i]]])
        faces.append([[hole_top[i], hole_top[j], hole_bottom[j], hole_bottom[i]]])
    points = {p: new("IfcCartesianPoint", p) for loops in faces for loop in loops for p in loop}

    def face(loops):
        kinds = ["IfcFaceOuterBound"] + ["IfcFaceBound"] * (len(loops) - 1)
        bounds = [new(kind, new("IfcPolyLoop", [points[p] for p in loop]), True) for kind, loop in zip(kinds, loops)]
        return new("IfcFace", bounds[::-1] if hole_first else bounds)

    def axes(at):
        return new("IfcAxis2Placement3D", new("IfcCartesianPoint", at))

    context = new("IfcGeometricRepresentationContext", None, "Model", 3, 1e-5, axes((0.0, 0.0, 0.0)), None)
    units = new("IfcUnitAssignment", [new("IfcSIUnit", None, "LENGTHUNIT", None, "METRE")])
    guid = ifcopenshell.guid.new
    project = new("IfcProject", guid(), Name="P", RepresentationContexts=[context], UnitsInContext=units)
    site = new("IfcSite", guid(), Name="S")
    new("IfcRelAggregates", guid(), RelatingObject=project, RelatedObjects=[site])
    body = new("IfcFacetedBrep", new("IfcClosedShell", [face(loops) for loops in faces]))
    if use == "clipped":  # the upper half is cut away
        half_space = new("IfcHalfSpaceSolid", new("IfcPlane", axes((0.0, 0.0, 0.5))), False)
        body = new("IfcBooleanClippingResult", "DIFFERENCE", body, half_space)
    shape = new("IfcShapeRepresentation", context, "Body", "Clipping" if use == "clipped" else "Brep", [body])
    if use == "mapped":
        target = new("IfcCartesianTransformationOperator3D", None, None, new("IfcCartesianPoint", (0.0, 0.0, 0.0)), 1.0)
        item = new("IfcMappedItem", new("IfcRepresentationMap", axes((0.0, 0.0, 0.0)), shape), target)
        shape = new("IfcShapeRepresentation", context, "Body", "MappedRepresentation", [item])
    product = new(
        "IfcBuildingElementProxy",
        guid(),
        Name="tube",
        ObjectPlacement=new("IfcLocalPlacement", None, axes((5.0, 2.0, 1.0))),
        Representation=new("IfcProductDefinitionShape", None, None, [shape]),
    )
    new("IfcRelContainedInSpatialStructure", guid(), RelatedElements=[product], RelatingStructure=site)
    f.write(str(path))
    return path


def _assert_tube(model, step_path, backend, height=1.0):
    model.to_stp(step_path)
    solids = [s for rec in backend.read_step_shapes(step_path.read_bytes(), "M") for s in backend.solids(rec.shape)]
    assert len(solids) == 1
    assert backend.volume(solids[0]) == pytest.approx(3.64 * height, rel=1e-6)
    centre = backend.center_of_mass(solids[0])
    assert (centre.x, centre.y, centre.z) == pytest.approx((5.0, 2.0, 1.0 + height / 2), abs=1e-5)


@old_reader
@pytest.mark.parametrize("hole_first", [False, True], ids=["outline first", "hole first"])
@pytest.mark.parametrize("reader", ["ifcopenshell", "native"])
def test_a_faceted_solid_keeps_its_holes(tmp_path, pinned_backend, reader, hole_first):
    model = ada.from_ifc(_tube_file(tmp_path / "tube.ifc", hole_first), reader=reader)
    _assert_tube(model, tmp_path / "read.stp", pinned_backend)

    model.to_ifc(tmp_path / "again.ifc")
    _assert_tube(ada.from_ifc(tmp_path / "again.ifc", reader=reader), tmp_path / "again.stp", pinned_backend)


@pytest.mark.parametrize("hole_first", [False, True], ids=["outline first", "hole first"])
@pytest.mark.parametrize(
    "reader, use",
    [("ifcopenshell", "mapped"), ("ifcopenshell", "clipped"), pytest.param("native", "mapped", marks=old_reader)],
)
def test_a_mapped_or_clipped_faceted_solid_keeps_its_holes(tmp_path, pinned_backend, reader, use, hole_first):
    model = ada.from_ifc(_tube_file(tmp_path / "tube.ifc", hole_first, use), reader=reader)
    _assert_tube(model, tmp_path / "read.stp", pinned_backend, height=0.5 if use == "clipped" else 1.0)
