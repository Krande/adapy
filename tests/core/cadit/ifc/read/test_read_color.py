"""The colour of a product read from IFC, and that it never costs the product its geometry."""

from __future__ import annotations

import logging

import ifcopenshell
import ifcopenshell.guid
import pytest

import ada

SHAPES = {
    "box": lambda: ada.PrimBox("obj", (0, 0, 0), (1, 2, 3)),
    "cylinder": lambda: ada.PrimCyl("obj", (0, 0, 0), (0, 0, 2), 0.5),
    "sphere": lambda: ada.PrimSphere("obj", (0, 0, 0), 0.5),
}
RGB = (0.25, 0.5, 0.75)


def _styled_file(shape: str, style_class: str, path, transparency=None, rgb=RGB):
    """One product whose body has one surface style of ``style_class``."""
    f = (ada.Assembly() / (ada.Part("P") / SHAPES[shape]())).to_ifc(file_obj_only=True)
    f = ifcopenshell.file.from_string(f.to_string())
    for item in f.by_type("IfcStyledItem"):
        f.remove(item)
    kwargs = {"SurfaceColour": f.create_entity("IfcColourRgb", None, *rgb), "Transparency": transparency}
    if style_class == "IfcSurfaceStyleRendering":
        kwargs["ReflectanceMethod"] = "NOTDEFINED"
    style = f.create_entity("IfcSurfaceStyle", None, "BOTH", [f.create_entity(style_class, **kwargs)])
    (product,) = f.by_type("IfcBuildingElementProxy")
    for representation in product.Representation.Representations:
        for item in representation.Items:
            f.create_entity("IfcStyledItem", item, [style])
    f.write(str(path))
    return path


def _read(path):
    objects = list(ada.from_ifc(path, reader="ifcopenshell").get_all_physical_objects())
    assert len(objects) == 1
    return objects[0]


STYLES = pytest.mark.parametrize("style_class", ["IfcSurfaceStyleShading", "IfcSurfaceStyleRendering"])


@STYLES
@pytest.mark.parametrize("shape", list(SHAPES))
def test_colour_without_transparency_is_opaque(shape, style_class, tmp_path):
    obj = _read(_styled_file(shape, style_class, tmp_path / "styled.ifc"))

    assert obj.solid_geom() is not None
    assert tuple(obj.color)[:3] == pytest.approx(RGB)
    assert obj.color.opacity == 1.0


@STYLES
@pytest.mark.parametrize("transparency,opacity", [(0.0, 1.0), (0.25, 0.75), (1.0, 0.0)])
def test_stated_transparency_is_kept(style_class, transparency, opacity, tmp_path):
    obj = _read(_styled_file("box", style_class, tmp_path / "styled.ifc", transparency))

    assert obj.color.opacity == pytest.approx(opacity)


@pytest.mark.parametrize("shape", list(SHAPES))
def test_unreadable_colour_keeps_the_object(shape, tmp_path, monkeypatch, caplog):
    from ada.cadit.ifc.read import read_color

    def broken(*args):
        raise ValueError("no such colour")

    path = _styled_file(shape, "IfcSurfaceStyleShading", tmp_path / "styled.ifc")
    monkeypatch.setattr(read_color, "Color", broken)
    monkeypatch.setattr(logging.getLogger("ada"), "propagate", True)
    with caplog.at_level(logging.WARNING, logger="ada"):
        obj = _read(path)

    assert obj.solid_geom() is not None
    assert any("no such colour" in r.getMessage() and "without a colour" in r.getMessage() for r in caplog.records)


def test_styled_item_without_a_style_keeps_the_object(tmp_path):
    path = _styled_file("box", "IfcSurfaceStyleShading", tmp_path / "styled.ifc")
    f = ifcopenshell.open(str(path))
    for item in f.by_type("IfcStyledItem"):
        item.Styles = ()
    f.write(str(path))

    assert _read(path).solid_geom() is not None


def test_ifc2x3_shading_has_no_transparency_and_is_opaque():
    from ada.cadit.ifc.read.read_color import get_product_color

    f = ifcopenshell.file(schema="IFC2X3")
    origin = f.create_entity("IfcAxis2Placement3D", f.create_entity("IfcCartesianPoint", (0.0, 0.0, 0.0)))
    block = f.create_entity("IfcBlock", origin, 1.0, 1.0, 1.0)
    shading = f.create_entity("IfcSurfaceStyleShading", f.create_entity("IfcColourRgb", None, *RGB))
    style = f.create_entity("IfcSurfaceStyle", None, "BOTH", [shading])
    f.create_entity("IfcStyledItem", block, [f.create_entity("IfcPresentationStyleAssignment", [style])])
    body = f.create_entity("IfcShapeRepresentation", None, "Body", "CSG", [block])
    product = f.create_entity("IfcBuildingElementProxy", ifcopenshell.guid.new())
    product.Representation = f.create_entity("IfcProductDefinitionShape", None, None, [body])

    assert tuple(get_product_color(product, f)) == pytest.approx((*RGB, 1.0))


# ---------------------------------------------------------------------------------- what has a style, looked up once
def _counted_style_questions(monkeypatch) -> list[int]:
    """The ids of the entities asked for their styles from here on."""
    asked = []
    original = ifcopenshell.entity_instance.__getattr__

    def counted(self, name):
        if name == "StyledByItem":
            asked.append(self.id())
        return original(self, name)

    monkeypatch.setattr(ifcopenshell.entity_instance, "__getattr__", counted)
    return asked


def _members(n: int) -> ada.Assembly:
    part = ada.Part("P")
    for i in range(n):
        part.add_beam(ada.Beam(f"b{i}", (i, 0, 0), (i, 0, 1), "IPE300", color="red"))
        part.add_plate(ada.Plate(f"p{i}", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01, origin=(i, 0, 1), color="blue"))
    return ada.Assembly() / part


def test_only_what_has_a_style_is_asked_for_it(tmp_path, monkeypatch):
    _members(4).to_ifc(tmp_path / "members.ifc", writer="ifcopenshell")
    asked = _counted_style_questions(monkeypatch)
    objects = list(ada.from_ifc(tmp_path / "members.ifc", reader="ifcopenshell").get_all_physical_objects())

    styled = {item.Item.id() for item in ifcopenshell.open(str(tmp_path / "members.ifc")).by_type("IfcStyledItem")}
    assert len(objects) == 8 and len(styled) >= 8
    assert set(asked) <= styled
    assert len(asked) == 8, "the body of each object, once"
    for obj in objects:
        assert tuple(obj.color)[:3] == pytest.approx((1, 0, 0) if isinstance(obj, ada.Beam) else (0, 0, 1))


def _every_kind_of_style(schema: str) -> ifcopenshell.file:
    """Products that differ in what their style is on, or whether they have any."""
    f = ifcopenshell.file(schema=schema)
    point = f.create_entity("IfcCartesianPoint", (0.0, 0.0, 0.0))
    origin = f.create_entity("IfcAxis2Placement3D", point)

    def style(*rgb):
        shading = f.create_entity("IfcSurfaceStyleShading", f.create_entity("IfcColourRgb", None, *rgb))
        surface = f.create_entity("IfcSurfaceStyle", None, "BOTH", [shading])
        return f.create_entity("IfcPresentationStyleAssignment", [surface]) if schema == "IFC2X3" else surface

    def block():
        return f.create_entity("IfcBlock", origin, 1.0, 1.0, 1.0)

    def body(*items, kind="CSG"):
        return f.create_entity("IfcShapeRepresentation", None, "Body", kind, items)

    def product(name, *representations):
        shape = f.create_entity("IfcProductDefinitionShape", None, None, representations)
        f.create_entity("IfcBuildingElementProxy", ifcopenshell.guid.new(), None, name, Representation=shape)

    def mapped(source):
        target = f.create_entity("IfcCartesianTransformationOperator3D", None, None, point)
        return f.create_entity("IfcMappedItem", source, target)

    plain, styled, twice = block(), block(), (block(), block())
    f.create_entity("IfcStyledItem", styled, [style(0.1, 0.2, 0.3)])
    for item, rgb in zip(twice, ((0.2, 0.2, 0.2), (0.3, 0.3, 0.3))):
        f.create_entity("IfcStyledItem", item, [style(*rgb)])
    product("none", body(plain))
    product("item", body(styled))
    product("same item again", body(styled))
    product("two items", body(*twice))

    source = f.create_entity("IfcRepresentationMap", origin, body(styled))
    product("item behind a map", body(mapped(source), kind="MappedRepresentation"))
    own = mapped(f.create_entity("IfcRepresentationMap", origin, body(plain)))
    f.create_entity("IfcStyledItem", own, [style(0.4, 0.5, 0.6)])
    product("mapped item", body(own, kind="MappedRepresentation"))

    f.create_entity("IfcStyledItem", None, [style(0.9, 0.9, 0.9)])  # as a material's style has it
    wrong = body(block())
    f.create_entity("IfcStyledItem", wrong, [style(0.8, 0.8, 0.8)])  # no representation item: it can have no style
    product("style on a representation", wrong)
    return f


WITH_A_COLOUR = {
    "none": None,
    "item": (0.1, 0.2, 0.3),
    "same item again": (0.1, 0.2, 0.3),
    "two items": (0.2, 0.2, 0.2),
    "item behind a map": (0.1, 0.2, 0.3),
    "mapped item": (0.4, 0.5, 0.6),
    "style on a representation": None,
}


def _colours(f) -> dict:
    from ada.cadit.ifc.read.read_color import get_product_color

    colours = {p.Name: get_product_color(p, f) for p in f.by_type("IfcProduct")}
    return {name: None if c is None else pytest.approx(tuple(c)[:3]) for name, c in colours.items()}


@pytest.mark.parametrize("schema", ["IFC2X3", "IFC4", "IFC4X3"])
def test_the_colours_are_the_same_looked_up_once_or_one_by_one(schema, monkeypatch):
    from ada.cadit.ifc.read import read_color

    monkeypatch.setattr(read_color.logger, "warning", lambda text: pytest.fail(text) if "could not" in text else None)
    f = _every_kind_of_style(schema)
    assert WITH_A_COLOUR == _colours(f)
    with read_color.styles_looked_up_once():
        assert WITH_A_COLOUR == _colours(f)


def test_what_was_looked_up_is_of_one_file_and_gone_after_the_read():
    from ada.cadit.ifc.read.read_color import styles_looked_up_once

    f, unstyled = _every_kind_of_style("IFC4"), _every_kind_of_style("IFC4")
    for item in unstyled.by_type("IfcStyledItem"):
        unstyled.remove(item)
    with pytest.raises(RuntimeError):
        with styles_looked_up_once():
            assert WITH_A_COLOUR == _colours(f)
            assert set(_colours(unstyled).values()) == {None}
            raise RuntimeError

    for item in f.by_type("IfcStyledItem"):
        f.remove(item)
    assert set(_colours(f).values()) == {None}, "a file changed after it was read"
    with styles_looked_up_once():
        assert set(_colours(f).values()) == {None}, "and read again"


def test_a_file_object_changed_between_two_reads_has_its_new_colours(tmp_path):
    f = ifcopenshell.open(str(_styled_file("box", "IfcSurfaceStyleShading", tmp_path / "styled.ifc")))
    assert tuple(_read(f).color)[:3] == pytest.approx(RGB)
    for colour in f.by_type("IfcColourRgb"):
        colour.Red = 1.0
    assert tuple(_read(f).color)[:3] == pytest.approx((1.0, *RGB[1:]))
    for item in f.by_type("IfcStyledItem"):
        f.remove(item)
    assert tuple(_read(f).color)[:3] != pytest.approx((1.0, *RGB[1:]))


# ----------------------------------------------------------------------------------------------- colours of the faces
def _face_colours(styles: bool, maps: bool) -> ifcopenshell.file:
    """Products of one triangle each, which differ in whether they have a style and a colour map"""
    f = ifcopenshell.file(schema="IFC4")
    point = f.create_entity("IfcCartesianPoint", (0.0, 0.0, 0.0))

    def triangle(rgb=None):
        corners = f.create_entity("IfcCartesianPointList3D", [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)])
        item = f.create_entity("IfcTriangulatedFaceSet", Coordinates=corners, CoordIndex=[(1, 2, 3)])
        if maps and rgb:
            colours = f.create_entity("IfcColourRgbList", [rgb])
            f.create_entity("IfcIndexedColourMap", MappedTo=item, Colours=colours, ColourIndex=[1])
        return item

    def styled(item, *shadings):
        if styles:
            f.create_entity("IfcStyledItem", item, [f.create_entity("IfcSurfaceStyle", None, "BOTH", shadings)])
        return item

    def product(name, item, kind="Tessellation"):
        body = f.create_entity("IfcShapeRepresentation", None, "Body", kind, [item])
        shape = f.create_entity("IfcProductDefinitionShape", None, None, [body])
        f.create_entity("IfcBuildingElementProxy", ifcopenshell.guid.new(), None, name, Representation=shape)
        return body

    shading = f.create_entity("IfcSurfaceStyleShading", f.create_entity("IfcColourRgb", None, 0.1, 0.2, 0.3))
    no_colour = f.create_entity("IfcSurfaceStyleWithTextures", [f.create_entity("IfcBlobTexture", True, True)])
    product("none", triangle())
    source = product("map", triangle((0.5, 0.0, 0.0)))
    product("style and map", styled(triangle((0.6, 0.0, 0.0)), shading))
    product("style without a colour, and map", styled(triangle((0.7, 0.0, 0.0)), no_colour))
    origin = f.create_entity("IfcAxis2Placement3D", point)
    target = f.create_entity("IfcCartesianTransformationOperator3D", None, None, point)
    mapped = f.create_entity("IfcMappedItem", f.create_entity("IfcRepresentationMap", origin, source), target)
    product("map behind a mapped item", mapped, "MappedRepresentation")
    return f


@pytest.mark.parametrize("maps", [False, True], ids=["no maps", "maps"])
@pytest.mark.parametrize("styles", [False, True], ids=["no styles", "styles"])
def test_face_colours_are_the_same_looked_up_once_or_one_by_one(styles, maps):
    from ada.cadit.ifc.read.read_color import styles_looked_up_once

    f = _face_colours(styles, maps)
    expected = {
        "none": None,
        "map": (0.5, 0.0, 0.0) if maps else None,
        "style and map": (0.1, 0.2, 0.3) if styles else (0.6, 0.0, 0.0) if maps else None,
        "style without a colour, and map": (0.7, 0.0, 0.0) if maps else None,
        "map behind a mapped item": (0.5, 0.0, 0.0) if maps else None,
    }
    assert expected == _colours(f)
    with styles_looked_up_once():
        assert expected == _colours(f)


@pytest.mark.parametrize("schema", ["IFC2X3", "IFC4", "IFC4X3"])
def test_products_of_a_file_without_colours_are_not_walked(schema, monkeypatch):
    from ada.cadit.ifc.read.read_color import styles_looked_up_once

    f = _every_kind_of_style(schema)
    for item in f.by_type("IfcStyledItem"):
        f.remove(item)
    walked = []
    original = ifcopenshell.file.traverse

    def counted(self, *args, **kwargs):
        walked.append(args)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ifcopenshell.file, "traverse", counted)
    with styles_looked_up_once():
        assert set(_colours(f).values()) == {None}
    assert walked == []
    _colours(f)
    assert walked, "outside the scope the file may change, and each product is walked"
