"""Which swept solids of an IFC file have curved faces, and a small file of each kind to try a writer on.

A writer may state the round faces of a sweep as rows of flat ones, or leave a rounded corner sharp, and count the
solid as written all the same. Whether it does depends on what is swept and on how. :func:`curved_sweeps` names
the kinds in a file, and :func:`sample` makes a file with one solid of a kind and gives its volume, which a solid
with flat faces in the place of round ones does not have."""

from __future__ import annotations

import math
import pathlib
import re
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    import ifcopenshell

_CHUNK = 4 * 1024 * 1024
#: The longest statement looked at whole: a profile's name and its dimensions.
_OVERLAP = 2048

#: A profile of COUNT dimensions with nothing, or zero, for the radii and slopes after them.
_NO_RADII = rb"KINDPROFILEDEF\(\s*\.\w+\.,(?:\$|'(?:[^']|'')*+'),(?:#\d+|\$)(?:,[-+.\dE]++){COUNT}(?:,(?:\$|0\.))*+\)"
#: What a file with a curved sweep has in its text: a solid that is always round, or swept along a curve ...
_ROUND = re.compile(
    rb"IFC(?:CIRCLE(?:HOLLOW)?PROFILEDEF|ELLIPSEPROFILEDEF|SWEPTDISKSOLID|REVOLVEDAREASOLID|SECTIONEDS"
    rb"|(?:FIXEDREFERENCE|SURFACECURVE|DIRECTRIX\w*)SWEPTAREASOLID|RIGHTCIRCULARC|SPHERE\b"
    # ... or a profile with dimensions, among them a radius. The common ones without are passed over here.
    rb"|(?!" + _NO_RADII.replace(b"KIND", b"[ITUCZ]SHAPE").replace(b"COUNT", b"4") + rb")\w+SHAPEPROFILEDEF"
    rb"|(?!" + _NO_RADII.replace(b"KIND", b"RECTANGLEHOLLOW").replace(b"COUNT", b"3") + rb")RECTANGLEHOLLOWPROFILEDEF"
    rb"|ROUNDEDRECTANGLEPROFILEDEF)"
)
#: ... or a free outline and a curve, which can be its own.
_FREE_OUTLINE = b"IFCARBITRARYCLOSEDPROFILEDEF", b"IFCARBITRARYPROFILEDEFWITHVOIDS"
_CURVE = re.compile(rb"IFC(?:ARCINDEX|CIRCLE|ELLIPSE|\w*BSPLINECURVE\w*|OFFSETCURVE\w*)\s*\(")


class Kind(NamedTuple):
    """One kind of curved sweep: the solid's IFC class, and the outline or the path that makes it curved."""

    solid: str
    outline: str = ""
    path: str = ""

    def __str__(self) -> str:
        outline, path = self.outline and f" of {self.outline}", self.path and f" along {self.path}"
        return f"{self.solid}{outline}{path}"


def may_have_curved_sweeps(ifc_path: str | pathlib.Path) -> bool:
    """Whether :func:`curved_sweeps` can find anything in a file, by its text alone: False is certain."""
    from .ifc_to_step_check import open_ifc_text

    outline = curve = False
    tail = b""
    with open_ifc_text(ifc_path) as fh:
        while True:
            chunk = fh.read(_CHUNK)
            window = tail + chunk
            limit = max(len(window) - _OVERLAP, 0) if chunk else len(window)
            if (found := _ROUND.search(window)) and found.start() < limit:
                return True
            outline = outline or any(name in window for name in _FREE_OUTLINE)
            curve = curve or _CURVE.search(window) is not None
            if outline and curve:
                return True
            if not chunk:
                return False
            tail = window[limit:]


# -- the kinds in a file ------------------------------------------------------------------------------ #
def curved_sweeps(ifc_file: ifcopenshell.file) -> list[Kind]:
    """Every :class:`Kind` a file has, each once, in the order of their names."""
    outlines: dict[int, set[str]] = {}
    paths: dict[int, set[str]] = {}
    found = set()
    for solid in ifc_file.by_type("IfcSolidModel"):
        name = solid.is_a()
        path = getattr(solid, "Directrix", None)
        swept = [getattr(solid, "SweptArea", None), getattr(solid, "EndSweptArea", None)]
        for area in [a for a in swept if a is not None] + list(getattr(solid, "CrossSections", None) or ()):
            if area.id() not in outlines:
                outlines[area.id()] = _outline_forms(area)
            found |= {Kind(name, outline=form) for form in outlines[area.id()]}
        if path is not None:
            if path.id() not in paths:
                paths[path.id()] = _curve_forms(path) or ({"bends"} if _has_bends(path) else set())
            found |= {Kind(name, path=form) for form in paths[path.id()]}
        if solid.is_a("IfcSweptDiskSolid"):
            found.add(Kind(name, outline="a ring" if solid.InnerRadius else "a disk"))
            if getattr(solid, "FilletRadius", None):
                found.add(Kind(name, path="rounded bends"))
        elif solid.is_a("IfcRevolvedAreaSolid"):
            found.add(Kind(name, path="a circle"))
    for name in ("IfcRightCircularCylinder", "IfcRightCircularCone", "IfcSphere"):
        if ifc_file.by_type(name):
            found.add(Kind(name))
    return sorted(found)


def _outline_forms(profile) -> set[str]:
    """What makes an outline curved: nothing, for one of straight lines."""
    name = profile.is_a()
    if profile.is_a("IfcDerivedProfileDef"):
        return _outline_forms(profile.ParentProfile)
    if profile.is_a("IfcCompositeProfileDef"):
        return set().union(*map(_outline_forms, profile.Profiles))
    if profile.is_a("IfcArbitraryClosedProfileDef"):
        voids = getattr(profile, "InnerCurves", None) or ()
        forms = _curve_forms(profile.OuterCurve).union(*map(_curve_forms, voids))
        return {f"{form} with voids" for form in forms} if voids else forms
    if profile.is_a("IfcCircleProfileDef") or profile.is_a("IfcEllipseProfileDef"):
        return {name}
    if profile.is_a("IfcParameterizedProfileDef"):
        given = profile.get_info(recursive=False)
        shaped = [k for k, v in given.items() if k.endswith(("Radius", "Slope")) and v]
        return {f"{name} with {', '.join(shaped)}"} if shaped else set()
    return {name}


def _curve_forms(curve) -> set[str]:
    """The kinds of curve in ``curve``, without the straight ones."""
    if curve.is_a("IfcPolyline") or curve.is_a("IfcLine"):
        return set()
    if curve.is_a("IfcIndexedPolyCurve"):
        return {"IfcArcIndex"} if any(s.is_a("IfcArcIndex") for s in curve.Segments or ()) else set()
    if curve.is_a("IfcTrimmedCurve"):
        return {f"a part of {form}" for form in _curve_forms(curve.BasisCurve)}
    if curve.is_a() == "IfcCompositeCurve" and all(s.is_a("IfcCompositeCurveSegment") for s in curve.Segments):
        return set().union(*(_curve_forms(s.ParentCurve) for s in curve.Segments))
    return {curve.is_a()}


def _has_bends(path) -> bool:
    """Whether a path of straight lines has more than one of them."""
    if path.is_a("IfcPolyline"):
        return len(path.Points) > 2
    if path.is_a("IfcIndexedPolyCurve"):
        return len(path.Points.CoordList) > 2
    return path.is_a("IfcCompositeCurve")


# -- one solid of a kind ------------------------------------------------------------------------------ #
#: What a rounded corner of radius 1 takes from a sharp one.
_CORNER = 1.0 - math.pi / 4.0
#: Class -> its dimensions, its area with sharp corners, and for each radius a value and what it does to the area,
#: in corners of radius 1: a fillet adds, a rounded edge takes away. No Z: programs measure its flange differently.
_DIMENSIONS: dict[str, tuple[dict[str, float], float, dict[str, tuple[float, float]]]] = {
    "IfcRoundedRectangleProfileDef": ({"XDim": 0.4, "YDim": 0.2}, 0.08, {"RoundingRadius": (0.04, -4 * 0.04**2)}),
    "IfcRectangleHollowProfileDef": (
        {"XDim": 0.4, "YDim": 0.2, "WallThickness": 0.02},
        0.08 - 0.36 * 0.16,
        {"InnerFilletRadius": (0.02, 4 * 0.02**2), "OuterFilletRadius": (0.04, -4 * 0.04**2)},
    ),
    "IfcIShapeProfileDef": (
        {"OverallWidth": 0.2, "OverallDepth": 0.4, "WebThickness": 0.02, "FlangeThickness": 0.03},
        2 * 0.2 * 0.03 + 0.34 * 0.02,
        {"FilletRadius": (0.03, 4 * 0.03**2), "FlangeEdgeRadius": (0.01, -4 * 0.01**2)},
    ),
    "IfcAsymmetricIShapeProfileDef": (
        {"BottomFlangeWidth": 0.3, "OverallDepth": 0.4, "WebThickness": 0.02, "BottomFlangeThickness": 0.03}
        | {"TopFlangeWidth": 0.2, "TopFlangeThickness": 0.02},
        0.3 * 0.03 + 0.2 * 0.02 + 0.35 * 0.02,
        {
            "BottomFlangeFilletRadius": (0.03, 2 * 0.03**2),
            "TopFlangeFilletRadius": (0.02, 2 * 0.02**2),
            "BottomFlangeEdgeRadius": (0.01, -2 * 0.01**2),
            "TopFlangeEdgeRadius": (0.005, -2 * 0.005**2),
        },
    ),
    "IfcTShapeProfileDef": (
        {"Depth": 0.4, "FlangeWidth": 0.2, "WebThickness": 0.02, "FlangeThickness": 0.03},
        0.2 * 0.03 + 0.37 * 0.02,
        {
            "FilletRadius": (0.03, 2 * 0.03**2),
            "FlangeEdgeRadius": (0.01, -2 * 0.01**2),
            "WebEdgeRadius": (0.005, -2 * 0.005**2),
        },
    ),
    "IfcUShapeProfileDef": (
        {"Depth": 0.4, "FlangeWidth": 0.2, "WebThickness": 0.02, "FlangeThickness": 0.03},
        2 * 0.2 * 0.03 + 0.34 * 0.02,
        {"FilletRadius": (0.03, 2 * 0.03**2), "EdgeRadius": (0.01, -2 * 0.01**2)},
    ),
    "IfcLShapeProfileDef": (
        {"Depth": 0.4, "Width": 0.2, "Thickness": 0.03},
        0.4 * 0.03 + 0.17 * 0.03,
        {"FilletRadius": (0.03, 0.03**2), "EdgeRadius": (0.01, -2 * 0.01**2)},
    ),
    "IfcCShapeProfileDef": (
        {"Depth": 0.4, "Width": 0.2, "WallThickness": 0.02, "Girth": 0.08},
        0.02 * (0.4 + 2 * 0.2 + 2 * 0.08 - 4 * 0.02),
        # The outside of a bend has the radius of the inside and the wall.
        {"InternalFilletRadius": (0.02, -4 * (0.04**2 - 0.02**2))},
    ),
}
_LENGTH = 3.0
_LEG = 1.0  # a path's straight part, and the radius of its arc


class _Sample:
    """Makes the entities of one solid, in metres."""

    def __init__(self) -> None:
        import ifcopenshell

        self.file = ifcopenshell.file(schema="IFC4X3_ADD2")
        self.make = self.file.create_entity

    def point(self, *xyz):
        return self.make("IfcCartesianPoint", tuple(map(float, xyz)))

    def direction(self, *xyz):
        return self.make("IfcDirection", tuple(map(float, xyz)))

    def place(self, origin=(0, 0, 0), z=(0, 0, 1), x=(1, 0, 0)):
        return self.make("IfcAxis2Placement3D", self.point(*origin), self.direction(*z), self.direction(*x))

    def place_2d(self, origin=(0, 0), x=(1, 0)):
        return self.make("IfcAxis2Placement2D", self.point(*origin), self.direction(*x))

    def line(self, *points):
        return self.make("IfcPolyline", [self.point(*p) for p in points])

    def part(self, curve, start: float, end: float):
        ends = ([self.make("IfcParameterValue", v)] for v in (start, end))
        return self.make("IfcTrimmedCurve", curve, *ends, True, "PARAMETER")

    def joined(self, *curves):
        parts = [self.make("IfcCompositeCurveSegment", "CONTINUOUS", True, c) for c in curves]
        return self.make("IfcCompositeCurve", parts, False)

    def outline(self, points):
        return self.make("IfcArbitraryClosedProfileDef", "AREA", None, self.line(*points, points[0]))

    # A closed curve of each form and its area, ``size`` times as large as a unit one and moved up by ``up``.
    def closed(self, form: str, size: float, up: float) -> tuple:
        at, chord = self.place_2d((0, up)), self.line((-size, up), (size, up))
        half = math.pi / 2.0 * size**2
        if form == "IfcCircle":
            return self.make("IfcCircle", at, size), 2.0 * half
        if form == "IfcEllipse":
            return self.make("IfcEllipse", at, size, 0.8 * size), 1.6 * half
        if form == "a part of IfcCircle":
            return self.joined(chord, self.part(self.make("IfcCircle", at, size), 0.0, math.pi)), half
        if form == "a part of IfcEllipse":
            return (
                self.joined(chord, self.part(self.make("IfcEllipse", at, size, 0.8 * size), 0.0, math.pi)),
                0.8 * half,
            )
        if form == "IfcArcIndex":
            points = self.make("IfcCartesianPointList2D", [(-size, up), (size, up), (0.0, up + size)])
            parts = [self.make("IfcLineIndex", (1, 2)), self.make("IfcArcIndex", (2, 3, 1))]
            return self.make("IfcIndexedPolyCurve", points, parts, False), half
        if form == "IfcBSplineCurveWithKnots":
            points = [self.point(size, up), self.point(0, up + 2.0 * size), self.point(-size, up)]
            return self.joined(chord, self._parabola(points)), 4.0 / 3.0 * size**2
        raise KeyError(form)

    def _parabola(self, points):
        form = "UNSPECIFIED"
        return self.make("IfcBSplineCurveWithKnots", 2, points, form, False, False, (3, 3), (0.0, 1.0), form)

    def profile(self, form: str) -> tuple:
        """An outline of a form and its area. All but the angle's are alike left and right of the y axis."""
        name, _, radii = form.partition(" with ")
        if name in _DIMENSIONS:
            dimensions, area, values = _DIMENSIONS[name]
            given = {radius: values[radius] for radius in radii.split(", ")}
            turned = name in ("IfcUShapeProfileDef", "IfcCShapeProfileDef")
            position = self.place_2d(x=(0, 1) if turned else (1, 0))
            values = dimensions | {radius: value for radius, (value, _) in given.items()}
            profile = self.make(name, ProfileType="AREA", Position=position, **values)
            return profile, area + _CORNER * sum(corners for _, corners in given.values())
        if form == "IfcCircleProfileDef":
            return self.make(form, "AREA", None, self.place_2d(), 0.1), math.pi * 0.01
        if form == "IfcCircleHollowProfileDef":
            return self.make(form, "AREA", None, self.place_2d(), 0.1, 0.02), math.pi * (0.1**2 - 0.08**2)
        if form == "IfcEllipseProfileDef":
            return self.make(form, "AREA", None, self.place_2d(), 0.2, 0.1), math.pi * 0.02
        outer, area = self.closed(name, 0.2, 0.0)
        if not radii:
            return self.make("IfcArbitraryClosedProfileDef", "AREA", None, outer), area
        void, hole = self.closed(name, 0.08, 0.04)
        return self.make("IfcArbitraryProfileDefWithVoids", "AREA", None, outer, [void]), area - hole

    def path(self, form: str) -> tuple:
        """A path of a form in the xz plane, starting along z, its length, and how much longer it is for each metre
        away from the side it turns to."""
        turn = math.pi / 2.0
        circle = "IfcCircle", self.place((_LEG, 0, 0), (0, 1, 0), (-1, 0, 0)), _LEG
        if form == "a part of IfcCircle":
            return self.part(self.make(*circle), 0.0, turn), turn, turn
        if form == "IfcArcIndex":
            middle = 1.0 - math.sqrt(0.5), 0.0, 1.0 + math.sqrt(0.5)
            points = self.make("IfcCartesianPointList3D", [(0.0, 0.0, 0.0), (0.0, 0.0, 1.0), middle, (1.0, 0.0, 2.0)])
            parts = [self.make("IfcLineIndex", (1, 2)), self.make("IfcArcIndex", (2, 3, 4))]
            return self.make("IfcIndexedPolyCurve", points, parts, False), 1.0 + turn, turn
        if form == "bends":
            return self.line((0, 0, 0), (0, 0, _LEG), (_LEG, 0, _LEG)), 2.0 * _LEG, 2.0
        if form == "IfcBSplineCurveWithKnots":
            length = 1.0 + math.asinh(1.0) / math.sqrt(2.0)  # of the parabola with these three points
            return self._parabola([self.point(*p) for p in ((0, 0, 0), (0, 0, 1), (1, 0, 1))]), length, turn
        raise KeyError(form)

    def solid(self, kind: Kind) -> tuple:
        make, place = self.make, self.place()
        if kind.solid == "IfcRightCircularCylinder":
            return make(kind.solid, place, 2.0, 0.5), math.pi / 2.0
        if kind.solid == "IfcRightCircularCone":
            return make(kind.solid, place, 3.0, 0.5), math.pi / 4.0
        if kind.solid == "IfcSphere":
            return make(kind.solid, place, 0.5), math.pi / 6.0
        if kind.solid == "IfcSweptDiskSolid":
            path, length, _ = self.path(kind.path) if kind.path else self._straight()
            hole = 0.08 if kind.outline == "a ring" else None
            return make(kind.solid, path, 0.1, hole), math.pi * (0.1**2 - (hole or 0.0) ** 2) * length

        if kind.outline:
            (profile, area), beside = self.profile(kind.outline), 0.0
        else:  # beside the path, so that its length there counts too
            profile, area, beside = self.outline([(-0.1, 0.1), (0.1, 0.1), (0.1, 0.3), (-0.1, 0.3)]), 0.04, 0.2
        if kind.solid == "IfcExtrudedAreaSolid" and not kind.path:
            return make(kind.solid, profile, place, self.direction(0, 0, 1), _LENGTH), area * _LENGTH
        if kind.solid == "IfcRevolvedAreaSolid" and not kind.outline.startswith("IfcLShape"):
            axis = make("IfcAxis1Placement", self.point(-1, 0, 0), self.direction(0, 1, 0))
            return make(kind.solid, profile, place, axis, math.pi / 2.0), area * math.pi / 2.0
        if kind.solid in ("IfcFixedReferenceSweptAreaSolid", "IfcSurfaceCurveSweptAreaSolid"):
            path, length, longer = self.path(kind.path) if kind.path else self._straight()
            fixed = kind.solid == "IfcFixedReferenceSweptAreaSolid"
            aside = self.direction(0, 1, 0) if fixed else make("IfcPlane", self.place(z=(0, 1, 0)))
            return make(kind.solid, profile, place, path, None, None, aside), area * (length + longer * beside)
        raise KeyError(kind)

    def _straight(self) -> tuple:
        return self.line((0, 0, 0), (0, 0, _LENGTH)), _LENGTH, 0.0

    def write(self, solid, target: pathlib.Path) -> None:
        import ifcopenshell.guid

        make, new = self.make, ifcopenshell.guid.new
        context = make("IfcGeometricRepresentationContext", None, "Model", 3, 1e-6, self.place(), None)
        units = make("IfcUnitAssignment", [make("IfcSIUnit", None, u, None, n) for u, n in _UNITS])
        project = make("IfcProject", new(), None, "check", None, None, None, None, [context], units)
        site = make("IfcSite", new(), None, "site")
        make("IfcRelAggregates", new(), None, None, None, project, [site])
        body = make("IfcShapeRepresentation", context, "Body", "SolidModel", [solid])
        shape = make("IfcProductDefinitionShape", None, None, [body])
        at = make("IfcLocalPlacement", None, self.place())
        product = make("IfcBuildingElementProxy", new(), None, "solid", None, None, at, shape)
        make("IfcRelContainedInSpatialStructure", new(), None, None, None, [product], site)
        self.file.write(str(target))


_UNITS = ("LENGTHUNIT", "METRE"), ("PLANEANGLEUNIT", "RADIAN")


def sample(kind: Kind, target: pathlib.Path) -> float | None:
    """Write an IFC file with one solid of ``kind`` and give its volume, or None for a kind there is no sample of."""
    made = _Sample()
    try:
        solid, volume = made.solid(kind)
    except KeyError:
        return None
    made.write(solid, target)
    return volume


__all__ = ["Kind", "curved_sweeps", "may_have_curved_sweeps", "sample"]
