"""Small STEP files written statement by statement, for what adapy's own writer has no way to state: mapped items,
representations in units of their own, solids whose product has no name. And what a CAD kernel reads in a file."""

from __future__ import annotations

import math
import re
from typing import NamedTuple

import pytest

_HEAD = (
    "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_NAME('','',(''),(''),'','','');\n"
    "FILE_SCHEMA(('AP242_MANAGED_MODEL_BASED_3D_ENGINEERING_MIM_LF { 1 0 10303 442 1 1 4 }'));\nENDSEC;\nDATA;\n"
)
#: Metres per unit, and the prefix that states it. An inch is stated by its size in millimetres.
UNITS = {"m": (1.0, "$"), "cm": (1e-2, ".CENTI."), "mm": (1e-3, ".MILLI."), "inch": (0.0254, ".MILLI.")}


class Part(NamedTuple):
    """A product: its definition and its representation."""

    definition: int
    rep: int


class StepFile:
    """The statements of a STEP file; each method adds some and returns the number of the last."""

    def __init__(self):
        self._lines: list[str] = []
        app = self.add("APPLICATION_CONTEXT('')")
        self._for_products = self.add(f"PRODUCT_CONTEXT('',#{app},'mechanical')")
        self._for_definitions = self.add(f"PRODUCT_DEFINITION_CONTEXT('part definition',#{app},'design')")

    def add(self, statement: str) -> int:
        self._lines.append(statement)
        return len(self._lines)

    def write(self, path):
        lines = "".join(f"#{i}={line};\n" for i, line in enumerate(self._lines, 1))
        path.write_text(f"{_HEAD}{lines}ENDSEC;\nEND-ISO-10303-21;\n")
        return path

    def context(self, unit: str = "mm", angle: str = "radian") -> int:
        length = self.add(f"(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT({UNITS[unit][1]},.METRE.))")
        if unit == "inch":
            size = self.add(f"LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#{length})")
            power = self.add("DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.)")
            length = self.add(f"(CONVERSION_BASED_UNIT('INCH',#{size})LENGTH_UNIT()NAMED_UNIT(#{power}))")
        turn = self.add("(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))")
        if angle == "degree":
            size = self.add(f"PLANE_ANGLE_MEASURE_WITH_UNIT(PLANE_ANGLE_MEASURE({math.pi / 180.0!r}),#{turn})")
            none = self.add("DIMENSIONAL_EXPONENTS(0.,0.,0.,0.,0.,0.,0.)")
            turn = self.add(f"(CONVERSION_BASED_UNIT('DEGREE',#{size})NAMED_UNIT(#{none})PLANE_ANGLE_UNIT())")
        solid = self.add("(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT())")
        near = self.add(f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-6),#{length},'','')")
        return self.add(
            f"(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#{near}))"
            f"GLOBAL_UNIT_ASSIGNED_CONTEXT((#{length},#{turn},#{solid}))REPRESENTATION_CONTEXT('','3D'))"
        )

    # -- geometry ---------------------------------------------------------- #
    def _triple(self, kind: str, xyz) -> int:
        return self.add(f"{kind}('',({','.join(repr(float(c)) for c in xyz)}))")

    def placement(self, at=(0, 0, 0), axis=(0, 0, 1), ref=(1, 0, 0)) -> int:
        p = self._triple("CARTESIAN_POINT", at)
        z, x = self._triple("DIRECTION", axis), self._triple("DIRECTION", ref)
        return self.add(f"AXIS2_PLACEMENT_3D('',#{p},#{z},#{x})")

    def _vertex(self, at) -> int:
        return self.add(f"VERTEX_POINT('',#{self._triple('CARTESIAN_POINT', at)})")

    def _face(self, loop: list[tuple[int, bool]], surface: int) -> int:
        oriented = [self.add(f"ORIENTED_EDGE('',*,*,#{e},.{'T' if sense else 'F'}.)") for e, sense in loop]
        bound = self.add(f"EDGE_LOOP('',({','.join(f'#{e}' for e in oriented)}))")
        bound = self.add(f"FACE_OUTER_BOUND('',#{bound},.T.)")
        return self.add(f"ADVANCED_FACE('',(#{bound}),#{surface},.T.)")

    def _shell(self, faces: list[int], open_: bool) -> int:
        if open_:
            faces = faces[:-1]
        return self.add(f"{'OPEN' if open_ else 'CLOSED'}_SHELL('',({','.join(f'#{f}' for f in faces)}))")

    def box(self, size, at=(0, 0, 0), *, open_: bool = False) -> int:
        """The shell of a block with a corner in ``at``; without its lid if ``open_``."""
        points = [tuple(a + s * (n >> k & 1) for k, (a, s) in enumerate(zip(at, size))) for n in range(8)]
        vertices = [self._vertex(p) for p in points]
        edges: dict[tuple[int, int], int] = {}

        def edge(a: int, b: int) -> tuple[int, bool]:
            key = (min(a, b), max(a, b))
            if key not in edges:
                start, end = points[key[0]], points[key[1]]
                along = self._triple("DIRECTION", [e - s for s, e in zip(start, end)])
                line = self.add(f"VECTOR('',#{along},1.)")
                line = self.add(f"LINE('',#{self._triple('CARTESIAN_POINT', start)},#{line})")
                edges[key] = self.add(f"EDGE_CURVE('',#{vertices[key[0]]},#{vertices[key[1]]},#{line},.T.)")
            return edges[key], a < b

        faces = []
        for corners, normal in (
            ((0, 2, 3, 1), (0, 0, -1)),
            ((0, 1, 5, 4), (0, -1, 0)),
            ((2, 6, 7, 3), (0, 1, 0)),
            ((0, 4, 6, 2), (-1, 0, 0)),
            ((1, 3, 7, 5), (1, 0, 0)),
            ((4, 5, 7, 6), (0, 0, 1)),
        ):
            ref = [b - a for a, b in zip(points[corners[0]], points[corners[1]])]
            plane = self.add(f"PLANE('',#{self.placement(points[corners[0]], normal, ref)})")
            faces.append(self._face([edge(a, b) for a, b in zip(corners, corners[1:] + corners[:1])], plane))
        return self._shell(faces, open_)

    def cone(self, bottom: float, top: float, height: float, *, degrees: bool = False, open_: bool = False) -> int:
        """The shell of a cone without its tip, upright on the origin, or of a cylinder; its half angle is a number
        in the angle unit of the file. Without its lid if ``open_``."""
        rings = []
        for r, z in ((bottom, 0.0), (top, height)):
            v = self._vertex((r, 0, z))
            circle = self.add(f"CIRCLE('',#{self.placement((0, 0, z))},{float(r)!r})")
            rings.append((v, self.add(f"EDGE_CURVE('',#{v},#{v},#{circle},.T.)")))
        (v0, low), (v1, high) = rings
        along = self.add(f"VECTOR('',#{self._triple('DIRECTION', (top - bottom, 0, height))},1.)")
        seam = self.add(f"LINE('',#{self._triple('CARTESIAN_POINT', (bottom, 0, 0))},#{along})")
        seam = self.add(f"EDGE_CURVE('',#{v0},#{v1},#{seam},.T.)")
        if top == bottom:
            side = self.add(f"CYLINDRICAL_SURFACE('',#{self.placement()},{float(bottom)!r})")
        else:
            half = math.atan2(bottom - top, height)
            half = math.degrees(half) if degrees else half
            turned = self.placement((0, 0, 0), (0, 0, -1))  # it widens along its axis
            side = self.add(f"CONICAL_SURFACE('',#{turned},{float(bottom)!r},{half!r})")
        faces = [self._face([(low, True), (seam, True), (high, False), (seam, False)], side)]
        floor = self.add(f"PLANE('',#{self.placement((0, 0, 0), (0, 0, -1))})")
        faces.append(self._face([(low, False)], floor))
        lid = self.add(f"PLANE('',#{self.placement((0, 0, height))})")
        faces.append(self._face([(high, True)], lid))
        return self._shell(faces, open_)

    def solid(self, name: str, shell: int) -> int:
        return self.add(f"MANIFOLD_SOLID_BREP('{name}',#{shell})")

    def surface(self, name: str, *shells: int) -> int:
        return self.add(f"SHELL_BASED_SURFACE_MODEL('{name}',({','.join(f'#{s}' for s in shells)}))")

    # -- structure --------------------------------------------------------- #
    def representation(self, items, context: int, kind: str = "ADVANCED_BREP") -> int:
        items = ",".join(f"#{i}" for i in (self.placement(), *items))
        kind = f"{kind}_SHAPE_REPRESENTATION".lstrip("_")
        return self.add(f"{kind}('',({items}),#{context})")

    def product(self, name: str, rep: int, *, by: int | None = None) -> Part:
        """The product whose shape is ``rep``. ``by``: another representation, which stands for it in assemblies."""
        product = self.add(f"PRODUCT('{name}','{name}','',(#{self._for_products}))")
        formation = self.add(f"PRODUCT_DEFINITION_FORMATION('','',#{product})")
        definition = self.add(f"PRODUCT_DEFINITION('','',#{formation},#{self._for_definitions})")
        shape = self.add(f"PRODUCT_DEFINITION_SHAPE('','',#{definition})")
        self.add(f"SHAPE_DEFINITION_REPRESENTATION(#{shape},#{by or rep})")
        if by:
            self.add(f"SHAPE_REPRESENTATION_RELATIONSHIP('','',#{by},#{rep})")
        return Part(definition, by or rep)

    def place(self, child: Part, parent: Part, at=(0, 0, 0), axis=(0, 0, 1), ref=(1, 0, 0)) -> int:
        """Use ``child`` in ``parent``; ``at`` is in the unit of the parent."""
        use = self.add(f"NEXT_ASSEMBLY_USAGE_OCCURRENCE('','','',#{parent.definition},#{child.definition},$)")
        use = self.add(f"PRODUCT_DEFINITION_SHAPE('','',#{use})")
        move = f"ITEM_DEFINED_TRANSFORMATION('','',#{self.placement()},#{self.placement(at, axis, ref)})"
        link = self.add(
            f"(REPRESENTATION_RELATIONSHIP('','',#{child.rep},#{parent.rep})"
            f"REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION(#{self.add(move)})SHAPE_REPRESENTATION_RELATIONSHIP())"
        )
        return self.add(f"CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#{link},#{use})")

    def map_of(self, rep: int, origin: int | None = None) -> int:
        return self.add(f"REPRESENTATION_MAP(#{origin or self.placement()},#{rep})")

    def operator(self, at=(0, 0, 0), x=(1, 0, 0), y=(0, 1, 0), z=(0, 0, 1), scale: float = 1.0) -> int:
        """A target for :meth:`mapped` that may also scale and mirror."""
        axes = [self._triple("DIRECTION", axis) for axis in (x, y, z)]
        at = self._triple("CARTESIAN_POINT", at)
        return self.add(
            f"CARTESIAN_TRANSFORMATION_OPERATOR_3D('',$,#{axes[0]},#{axes[1]},#{at},{float(scale)!r},#{axes[2]})"
        )

    def mapped(self, source: int, target: int) -> int:
        return self.add(f"MAPPED_ITEM('',#{source},#{target})")


class Body(NamedTuple):
    """What a CAD kernel finds, in metres: ``volume`` for a solid, None for a surface, which has an ``area`` alone."""

    name: str
    volume: float | None
    area: float
    box: tuple[float, ...]


def block(name: str, size, at=(0, 0, 0), *, open_: bool = False) -> Body:
    """The body :meth:`StepFile.box` makes, for sizes in metres."""
    x, y, z = size
    area = 2 * (x * y + y * z + z * x) - (x * y if open_ else 0)
    return Body(name, None if open_ else x * y * z, area, (*at, *(a + s for a, s in zip(at, size))))


def round_block(name: str, bottom: float, top: float, height: float, at=(0, 0, 0), *, open_: bool = False) -> Body:
    """The body :meth:`StepFile.cone` makes, likewise; upright, with the middle of its floor in ``at``."""
    side = math.pi * (bottom + top) * math.hypot(bottom - top, height)
    area = side + math.pi * (bottom**2 + (0 if open_ else top**2))
    volume = None if open_ else math.pi * height * (bottom**2 + bottom * top + top**2) / 3
    (x, y, z), r = at, max(bottom, top)
    return Body(name, volume, area, (x - r, y - r, z, x + r, y + r, z + height))


def bodies(path, backend) -> list[Body]:
    """The solids and the surfaces of a STEP file as adacpp's ``backend`` reads them. A body is named after its
    product."""
    import adacpp

    def body(name: str, shape, solid: bool) -> Body:
        volume = backend.volume(shape) if solid else None
        return Body(name, volume, backend.area(shape), tuple(float(c) for c in backend.bbox(shape)))

    found = []
    for listed in adacpp.cad.read_step_shapes(path.read_bytes(), "M", None, True):
        solids = backend.solids(listed.shape)
        found += [body(listed.name, s, True) for s in solids]
        shells = [body(listed.name, s, False) for s in backend.shells(listed.shape)]
        for of_solid in (body(listed.name, s, False) for solid in solids for s in backend.shells(solid)):
            shells.remove(of_solid)
        found += shells
    return found


def _in_order(found: list[Body]) -> list[Body]:
    return sorted(found, key=lambda b: (b.volume is None, [round(c, 4) + 0.0 for c in b.box], round(b.area, 6)))


def assert_bodies(path, backend, wanted: list[Body]) -> None:
    """That a STEP file has the ``wanted`` bodies and no others: kind, name, volume, area and place of each. A kernel
    finds a surface in a solid that does not close, so what the file calls each is counted too."""
    found, wanted = _in_order(bodies(path, backend)), _in_order(wanted)
    assert [(b.volume is None, b.name) for b in found] == [(b.volume is None, b.name) for b in wanted]
    for a, b in zip(found, wanted):
        assert a.box == pytest.approx(b.box, abs=1e-6), a.name
        assert a.area == pytest.approx(b.area, rel=1e-6), a.name
        assert a.volume == (b.volume and pytest.approx(b.volume, rel=1e-6)), a.name


def statements(path, kind: str) -> int:
    return len(re.findall(rf"=\s*{kind}\s*\(", path.read_text()))
