"""Swept solids of an IFC file, read as sweeps and written to STEP with their volume and their place."""

from __future__ import annotations

import math

import ifcopenshell
import ifcopenshell.guid
import pytest

import ada
import ada.geom.solids as so
from ada.cad import active_backend

pytestmark = pytest.mark.adacpp

QUARTER = 0.02 * math.pi / 2.0
#: Length of the B-spline path, by quadrature.
SPLINE = 3.4506966197


class _File:
    """An IFC4X3 file in metres and radians with one proxy."""

    def __init__(self):
        self.f = ifcopenshell.file(schema="IFC4X3_ADD2")

    def point(self, *c):
        return self.f.createIfcCartesianPoint([float(v) for v in c])

    def direction(self, *c):
        return self.f.createIfcDirection([float(v) for v in c])

    def place(self, at=(0, 0, 0), axis=(0, 0, 1), ref=(1, 0, 0)):
        return self.f.createIfcAxis2Placement3D(self.point(*at), self.direction(*axis), self.direction(*ref))

    def place2(self, x=0.0, y=0.0, angle=0.0):
        return self.f.createIfcAxis2Placement2D(self.point(x, y), self.direction(math.cos(angle), math.sin(angle)))

    # -- profiles, 0.1 along x and 0.2 along y
    def stated_rectangle(self):
        return self.f.createIfcRectangleProfileDef("AREA", None, self.place2(), 0.1, 0.2)

    def outline(self):
        pts = [(-0.05, -0.1), (0.05, -0.1), (0.05, 0.1), (-0.05, 0.1), (-0.05, -0.1)]
        edges = [self.f.createIfcLineIndex((1, 2, 3, 4, 5))]
        line = self.f.createIfcIndexedPolyCurve(self.f.createIfcCartesianPointList2D(pts), edges, False)
        return self.f.createIfcArbitraryClosedProfileDef("AREA", None, line)

    # -- paths
    def line(self):
        return self.f.createIfcPolyline([self.point(0, 0, 0), self.point(2, 0, 0)])

    def quarter_circle(self):
        ends = [[self.f.createIfcParameterValue(a)] for a in (0.0, math.pi / 2.0)]
        return self.f.createIfcTrimmedCurve(self.f.createIfcCircle(self.place(), 1.0), *ends, True, "PARAMETER")

    def spline(self):
        pts = [self.point(*p) for p in ((0, 0, 0), (1, 0, 0), (2, 1, 0), (3, 1, 1))]
        return self.f.createIfcBSplineCurveWithKnots(
            3, pts, "UNSPECIFIED", False, False, (4, 4), (0.0, 1.0), "UNSPECIFIED"
        )

    def alignment(self):
        """10 straight and 30 round a bend of radius 40, level at height 1."""

        def segment(place, length, parent):
            lengths = [self.f.createIfcLengthMeasure(v) for v in (0.0, length)]
            return self.f.createIfcCurveSegment("CONTINUOUS", place, *lengths, parent)

        ray = self.f.createIfcLine(self.point(0, 0), self.f.createIfcVector(self.direction(1, 0), 1.0))
        bend = self.f.createIfcCircle(self.place2(), 40.0)
        plan = [segment(self.place2(), 10.0, ray), segment(self.place2(10.0), 30.0, bend)]
        level = segment(self.place2(0.0, 1.0), 40.0, ray)
        return self.f.createIfcGradientCurve([level], False, self.f.createIfcCompositeCurve(plan, False), None)

    # -- solids
    def sweep(self, profile, path, place=None):
        up = self.direction(0, 0, 1)
        return self.f.createIfcFixedReferenceSweptAreaSolid(profile, place or self.place(), path, None, None, up)

    def on_surface(self, surface):
        return self.f.createIfcSurfaceCurveSweptAreaSolid(
            self.outline(), self.place(), self.quarter_circle(), None, None, surface
        )

    def sectioned(self, start, end):
        path, section = self.alignment(), self.outline()

        def at(s):
            by = self.f.createIfcPointByDistanceExpression(self.f.createIfcLengthMeasure(s), None, None, None, path)
            return self.f.createIfcAxis2PlacementLinear(by)

        return self.f.createIfcSectionedSolidHorizontal(path, [section, section], [at(start), at(end)])

    def write(self, path, solid):
        f, new = self.f, ifcopenshell.guid.new
        units = [f.createIfcSIUnit(None, "LENGTHUNIT", None, "METRE")]
        units.append(f.createIfcSIUnit(None, "PLANEANGLEUNIT", None, "RADIAN"))
        context = f.createIfcGeometricRepresentationContext(None, "Model", 3, 1e-5, self.place())
        project = f.createIfcProject(
            new(), None, "p", UnitsInContext=f.createIfcUnitAssignment(units), RepresentationContexts=[context]
        )
        body = f.createIfcShapeRepresentation(context, "Body", "AdvancedSweptSolid", [solid])
        proxy = f.createIfcBuildingElementProxy(
            new(),
            None,
            "solid",
            ObjectPlacement=f.createIfcLocalPlacement(None, self.place()),
            Representation=f.createIfcProductDefinitionShape(None, None, [body]),
        )
        site = f.createIfcSite(new(), None, "site")
        f.createIfcRelAggregates(new(), None, None, None, project, [site])
        f.createIfcRelContainedInSpatialStructure(new(), None, None, None, [proxy], site)
        f.write(str(path))


# name -> (solid, volume, bounding box or None)
CASES = {
    "outline_line": (lambda f: f.sweep(f.outline(), f.line()), 0.04, (0, -0.1, -0.05, 2, 0.1, 0.05)),
    # Stated by its dimensions the profile lies as its outline does: x along the fixed reference.
    "stated_line": (lambda f: f.sweep(f.stated_rectangle(), f.line()), 0.04, (0, -0.1, -0.05, 2, 0.1, 0.05)),
    "trimmed_circle": (
        lambda f: f.sweep(f.outline(), f.quarter_circle()),
        QUARTER,
        (0, 0, -0.05, 1.1, 1.1, 0.05),
    ),
    "trimmed_circle_placed": (
        lambda f: f.sweep(f.outline(), f.quarter_circle(), f.place(ref=(0, 1, 0))),
        QUARTER,
        (-1.1, 0, -0.05, 0, 1.1, 0.05),
    ),
    "spline_placed": (lambda f: f.sweep(f.outline(), f.spline(), f.place((1, 0, 0))), 0.02 * SPLINE, None),
    "disk_on_spline": (lambda f: f.f.createIfcSweptDiskSolid(f.spline(), 0.1, 0.08), 0.0036 * math.pi * SPLINE, None),
    "on_a_plane": (lambda f: f.on_surface(f.f.createIfcPlane(f.place())), QUARTER, (0, 0, -0.05, 1.1, 1.1, 0.05)),
    "sectioned": (lambda f: f.sectioned(0.0, 40.0), 0.8, None),
    "sectioned_part": (lambda f: f.sectioned(4.0, 25.0), 0.42, None),
}


@pytest.mark.parametrize("writer", ["stream", "occ"])
@pytest.mark.parametrize("name", CASES)
def test_a_swept_solid_reaches_the_step_file_whole(tmp_path, name, writer):
    make, volume, box = CASES[name]
    file = _File()
    file.write(tmp_path / "in.ifc", make(file))

    model = ada.from_ifc(tmp_path / "in.ifc")
    (shape,) = model.get_all_physical_objects()
    assert isinstance(shape.geom.geometry, (so.FixedReferenceSweptAreaSolid, so.SweptDiskSolid))
    assert model.to_stp(tmp_path / "out.stp", writer=writer) == {"emitted": 1, "skipped": 0}

    backend = active_backend()
    (read,) = backend.read_step_shapes((tmp_path / "out.stp").read_bytes(), "M")
    assert backend.is_valid(read.shape)
    assert len(backend.faces(read.shape)) <= 10
    if volume is not None:
        assert backend.volume(read.shape) == pytest.approx(volume, rel=2e-5 if "spline" in name else 1e-6)
    if box is not None:
        assert [round(float(c), 3) for c in backend.bbox(read.shape)] == pytest.approx(box, abs=2e-3)


def test_a_sweep_on_a_curved_surface_is_not_read_as_if_it_were_flat():
    from ada.cadit.ifc.read.geom.solids import surface_curve_swept_area_solid

    file = _File()
    surface = file.f.createIfcCylindricalSurface(file.place(), 1.0)
    with pytest.raises(NotImplementedError, match="IfcCylindricalSurface"):
        surface_curve_swept_area_solid(file.on_surface(surface))


@pytest.mark.parametrize("name", ["sectioned", "trimmed_circle", "on_a_plane"])
def test_it_is_shown_as_it_is_written(tmp_path, name):
    """The scene is built by the CAD backend, which lofted a sweep along an alignment to a sheet of no height."""
    make, volume, _ = CASES[name]
    file = _File()
    file.write(tmp_path / "in.ifc", make(file))
    (shape,) = ada.from_ifc(tmp_path / "in.ifc").get_all_physical_objects()

    assert active_backend().volume(shape.solid_occ()) == pytest.approx(volume, rel=1e-6)


@pytest.mark.parametrize(("start", "end", "said"), [(None, None, False), (0.0, 1.0, False), (0.25, 1.0, True)])
def test_a_range_of_the_path_that_is_not_applied_is_said(monkeypatch, caplog, start, end, said):
    from ada.cadit.ifc.read.geom.solids import swept_disk_solid
    from ada.config import logger

    monkeypatch.setattr(logger, "propagate", True)
    file = _File()
    with caplog.at_level("WARNING", logger=logger.name):
        swept_disk_solid(file.f.createIfcSweptDiskSolid(file.line(), 0.1, None, start, end))

    assert ("StartParam" in caplog.text) is said
