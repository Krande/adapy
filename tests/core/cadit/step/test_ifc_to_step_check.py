"""What the check of IFC to STEP looks for in the IFC file: solids and colours of what is exported, and only those.

The IFC files are built here item by item. The STEP file is a text with the solids and colours a test wants in it."""

from __future__ import annotations

import gzip
import types

import ifcopenshell
import ifcopenshell.guid
import pytest

import ada
from ada.cadit.ifc.store import source_ifc_file
from ada.cadit.step import ifc_to_step_check as check
from ada.fem.formats import conversion_report

RED, GREEN, YELLOW = (0.9, 0.1, 0.1), (0.1, 0.6, 0.2), (0.8, 0.7, 0.1)


class Model:
    """An IFC file with one product, or more, whose shapes a test puts together."""

    def __init__(self):
        self.f = ifcopenshell.file(schema="IFC4")
        self.axes = self.add("IfcAxis2Placement3D", self.point(0, 0, 0))
        self.context = self.add("IfcGeometricRepresentationContext", None, "Model", 3, 1e-5, self.axes, None)

    def add(self, kind, *args):
        return self.f.create_entity(kind, *args)

    def point(self, *xyz):
        return self.add("IfcCartesianPoint", [float(v) for v in xyz])

    def box(self):
        return self.add("IfcBlock", self.axes, 1.0, 1.0, 1.0)

    def line(self):
        return self.add("IfcPolyline", [self.point(0, 0, 0), self.point(1, 0, 0)])

    def brep(self):
        points = [self.point(*p) for p in ((0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1))]
        faces = [
            self.add(
                "IfcFace", [self.add("IfcFaceOuterBound", self.add("IfcPolyLoop", [points[i] for i in ids]), True)]
            )
            for ids in ((0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3))
        ]
        return self.add("IfcFacetedBrep", self.add("IfcClosedShell", faces))

    def cut(self, first, second):
        return self.add("IfcBooleanResult", "DIFFERENCE", first, second)

    def paint(self, item, colour):
        shading = self.add("IfcSurfaceStyleShading", self.add("IfcColourRgb", None, *colour), 0.0)
        self.add("IfcStyledItem", item, [self.add("IfcSurfaceStyle", None, "BOTH", [shading])], None)
        return item

    def shape(self, *items, name="Body"):
        return self.add("IfcShapeRepresentation", self.context, name, None, list(items))

    def source(self, *items):
        return self.add("IfcRepresentationMap", self.axes, self.shape(*items))

    def mapped(self, *items, levels=1):
        for _ in range(levels):
            place = self.add("IfcCartesianTransformationOperator3D", None, None, self.point(0, 0, 0), 1.0, None)
            items = [self.add("IfcMappedItem", self.source(*items), place)]
        return items[0]

    def product(self, *shapes, kind="IfcBuildingElementProxy"):
        product = self.f.create_entity(kind, GlobalId=ifcopenshell.guid.new())
        product.Representation = self.add("IfcProductDefinitionShape", None, None, list(shapes))
        return product


@pytest.fixture
def model():
    return Model()


@pytest.fixture
def lost(tmp_path):
    """The colours the check says a STEP file with one solid, and the colours given, lost."""

    def lost(model, *written) -> str:
        path = tmp_path / "out.stp"
        lines = ["#1=MANIFOLD_SOLID_BREP('',#2);"]
        lines += [f"#{i}=COLOUR_RGB('',{r},{g},{b});" for i, (r, g, b) in enumerate(written, 10)]
        path.write_text("\n".join(lines))
        with conversion_report.collect() as report:
            check.check_ifc_to_step(model.f, path)
        return " ".join(f.subject for f in report.findings)

    return lost


# -- colours ---------------------------------------------------------------------------------------- #
def _opening(m):
    m.product(m.shape(m.paint(m.box(), YELLOW)), kind="IfcOpeningElement")


def _axis(m):
    m.product(m.shape(m.paint(m.line(), YELLOW), name="Axis"), m.shape(m.box()))


def _bounding_box(m):
    m.product(m.shape(m.paint(m.box(), YELLOW), name="Box"), m.shape(m.box()))


def _annotation(m):
    m.product(m.shape(m.paint(m.line(), YELLOW), name="Annotation"), kind="IfcAnnotation")


def _unused_item(m):
    m.paint(m.box(), YELLOW)


def _unused_shape(m):
    m.shape(m.paint(m.box(), YELLOW))


def _unused_source(m):
    m.source(m.paint(m.box(), YELLOW))


def _source_of_an_opening(m):
    m.product(m.shape(m.mapped(m.paint(m.box(), YELLOW), levels=2)), kind="IfcOpeningElement")


@pytest.mark.parametrize(
    "extra",
    [
        _opening,
        _axis,
        _bounding_box,
        _annotation,
        _unused_item,
        _unused_shape,
        _unused_source,
        _source_of_an_opening,
    ],
)
def test_a_colour_that_is_on_no_exported_body_is_not_missed(model, lost, extra):
    model.product(model.shape(model.paint(model.box(), RED)))
    extra(model)
    assert lost(model, RED) == ""


def _face_of(m):
    brep = m.brep()
    m.paint(brep.Outer.CfsFaces[2], YELLOW)
    return brep


@pytest.mark.parametrize(
    "item",
    [
        lambda m: m.paint(m.box(), YELLOW),
        lambda m: m.mapped(m.paint(m.box(), YELLOW)),
        lambda m: m.mapped(m.paint(m.box(), YELLOW), levels=3),
        lambda m: m.paint(m.mapped(m.box()), YELLOW),
        lambda m: m.cut(m.paint(m.box(), YELLOW), m.box()),
        lambda m: m.mapped(m.cut(m.box(), m.cut(m.box(), m.paint(m.box(), YELLOW)))),
        lambda m: m.add("IfcCsgSolid", m.cut(m.paint(m.box(), YELLOW), m.box())),
        _face_of,
        lambda m: m.mapped(_face_of(m), levels=2),
    ],
    ids=["item", "mapped", "3 levels", "mapping", "operand", "deep operand", "csg", "face", "mapped face"],
)
def test_a_lost_colour_of_a_body_is_told(model, lost, item):
    model.product(model.shape(model.paint(model.box(), RED)))
    model.product(model.shape(item(model)))
    assert lost(model, RED) == "#ccb21a"
    assert lost(model, RED, YELLOW) == ""


def test_an_item_used_in_a_body_and_elsewhere_counts(model, lost):
    """In any order of the questions: what is known of one item is used for the next."""
    shared = model.paint(model.box(), YELLOW)
    model.product(model.shape(shared), kind="IfcOpeningElement")
    model.product(model.shape(model.cut(model.paint(model.box(), GREEN), shared)))
    model.product(model.shape(model.paint(model.line(), RED), name="Axis"))
    assert lost(model) == "#1a9933, #ccb21a"


def test_the_colours_of_a_type_library_count(model, lost):
    """A file of types only: the reader takes their shapes, which it leaves when a product is placed."""
    kind = model.f.create_entity("IfcBuildingElementProxyType", GlobalId=ifcopenshell.guid.new())
    kind.RepresentationMaps = [model.source(model.paint(model.box(), YELLOW))]
    assert lost(model) == "#ccb21a"

    model.product(model.shape(model.paint(model.box(), RED)))
    assert lost(model, RED) == ""


# -- solids ----------------------------------------------------------------------------------------- #
@pytest.mark.parametrize("levels", [0, 1, 2, 5])
def test_a_solid_is_seen_through_any_number_of_mappings(model, tmp_path, levels):
    model.product(model.shape(model.mapped(model.box(), levels=levels) if levels else model.box()))
    (tmp_path / "out.stp").write_text("#1=SHELL_BASED_SURFACE_MODEL('',(#2));")
    with pytest.raises(check.NoSolidsWritten, match="holds solids"):
        check.check_ifc_to_step(model.f, tmp_path / "out.stp")


def test_a_mapped_curve_is_no_solid(model, tmp_path):
    model.product(model.shape(model.mapped(model.line(), levels=2)))
    (tmp_path / "out.stp").write_text("#1=SHELL_BASED_SURFACE_MODEL('',(#2));")
    with conversion_report.collect() as report:
        check.check_ifc_to_step(model.f, tmp_path / "out.stp")
    assert [f.keyword for f in report.findings] == ["solids"]


def test_closed_face_set_with_gap_is_not_treated_as_lost_solid(model, tmp_path):
    pts = model.add(
        "IfcCartesianPointList3D",
        [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)],
    )
    # Only 3 of the 4 faces of a tetrahedron: declared Closed=True, but has a gap
    gapped = model.add("IfcTriangulatedFaceSet", pts, None, True, [(1, 3, 2), (1, 2, 4), (1, 4, 3)])
    model.product(model.shape(gapped))
    (tmp_path / "out.stp").write_text("#1=SHELL_BASED_SURFACE_MODEL('',(#2));")
    with conversion_report.collect() as report:
        check.check_ifc_to_step(model.f, tmp_path / "out.stp")
    assert [f.keyword for f in report.findings] == ["solids"]


def test_face_colours_and_textures_are_reported(model, tmp_path):
    pts = model.add(
        "IfcCartesianPointList3D",
        [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)],
    )
    tfs = model.add("IfcTriangulatedFaceSet", pts, None, True, [(1, 3, 2), (1, 2, 4), (1, 4, 3), (2, 3, 4)])
    clist = model.add("IfcColourRgbList", [RED, GREEN])
    model.add("IfcIndexedColourMap", tfs, 1.0, clist, [1, 1, 1, 2])
    tex = model.add("IfcImageTexture", True, True, "DIFFUSE", None, None, "t.png")
    tlist = model.add("IfcTextureVertexList", [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)])
    model.add("IfcIndexedTriangleTextureMap", [tex], tfs, tlist, [(1, 2, 3)] * 4)
    model.product(model.shape(tfs))

    path = tmp_path / "out.stp"
    path.write_text(f"#1=MANIFOLD_SOLID_BREP('',#2);\n#10=COLOUR_RGB('',{RED[0]},{RED[1]},{RED[2]});\n")
    with conversion_report.collect() as report:
        check.check_ifc_to_step(model.f, path)
    keywords = {f.keyword for f in report.findings}
    assert "face colours" in keywords
    assert "textures" in keywords


# -- a file compressed with gzip under a plain name -------------------------------------------------- #
@pytest.mark.parametrize("compress", [bytes, gzip.compress], ids=["plain", "gzip"])
@pytest.mark.parametrize("chunk", [5, 13, 1 << 20])
def test_a_colour_is_seen_in_the_text(tmp_path, monkeypatch, compress, chunk):
    monkeypatch.setattr(check, "_CHUNK", chunk)
    path = tmp_path / "a.ifc"
    path.write_bytes(compress(b"#1=IFCDIRECTION((0.,0.,1.));\n" * 9 + b"#2=IFCCOLOURRGB($,1.,0.,0.);\n"))
    assert check.states_colours(path)
    path.write_bytes(compress(b"#1=IFCDIRECTION((0.,0.,1.));\n" * 9))
    assert not check.states_colours(path)


# -- the file a model was read from ------------------------------------------------------------------ #
def test_the_readers_own_file_is_taken_and_else_the_source_is_read(tmp_path):
    (ada.Assembly("a") / (ada.Part("p") / ada.PrimBox("box", (0, 0, 0), (1, 1, 1)))).to_ifc(tmp_path / "a.ifc")
    path = tmp_path / "packed.ifc"
    path.write_bytes(gzip.compress((tmp_path / "a.ifc").read_bytes()))
    read = ada.from_ifc(path)
    assert source_ifc_file(read, path) is read.ifc_store.f

    for store in (
        None,
        types.SimpleNamespace(f=None, ifc_file_path=path),
        types.SimpleNamespace(f=1, ifc_file_path=None),
    ):
        opened = source_ifc_file(types.SimpleNamespace(_ifc_store=store), path)
        assert [p.Name for p in opened.by_type("IfcBuildingElementProxy")] == ["box"]
