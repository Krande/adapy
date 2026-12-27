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
