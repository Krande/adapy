from __future__ import annotations

import ifcopenshell

from ada.config import logger
from ada.visit.colors import Color


def get_product_color(product: ifcopenshell.entity_instance, ifc_file: ifcopenshell.file) -> Color | None:
    """The colour of ``product``'s first style, or None where it has none. A colour that cannot be read
    is None as well, with a warning: a style must not cost the product its geometry."""
    try:
        return _read_product_color(product, ifc_file)
    except Exception as e:  # noqa: BLE001 - whatever is wrong with the style, the product is read
        logger.warning(f'Colour of IFC product "{product}" could not be read ({e}); read without a colour')
        return None


def set_product_color(obj, product: ifcopenshell.entity_instance, ifc_file: ifcopenshell.file) -> None:
    """Give ``obj`` the colour of the product it was read from. One without a colour keeps the default."""
    if (color := get_product_color(product, ifc_file)) is not None:
        obj.color = color


def _read_product_color(product: ifcopenshell.entity_instance, ifc_file: ifcopenshell.file) -> Color | None:
    styles = []
    for geo in ifc_file.traverse(product):
        if hasattr(geo, "StyledByItem") is False:
            continue
        if len(geo.StyledByItem) != 0:
            cstyle = geo.StyledByItem[0].Styles[0]
            if cstyle not in styles:
                styles.append(cstyle)

    if len(styles) == 0:
        logger.info(f'No style associated with IFC element "{product}"')
        return None

    if len(styles) > 1:
        logger.warning(f"Multiple styles associated to element {product}. Choosing arbitrarily style @ index=0")

    style = styles[0]
    colour_rgb = list(filter(lambda x: x.is_a("IfcColourRgb"), ifc_file.traverse(style)))
    style_rendering = list(filter(lambda x: x.is_a("IfcSurfaceStyleRendering"), ifc_file.traverse(style)))
    style_rendering += list(filter(lambda x: x.is_a("IfcSurfaceStyleShading"), ifc_file.traverse(style)))

    if len(colour_rgb) == 0:
        logger.warning(f'ColourRGB not found for IFC product "{product}"')
        return None

    # Transparency is optional (and no attribute of an IFC2X3 IfcSurfaceStyleShading): opaque without it
    transparency = getattr(style_rendering[0], "Transparency", None) if style_rendering else None
    opacity = 1.0 if transparency is None else 1.0 - transparency

    return Color(colour_rgb[0].Red, colour_rgb[0].Green, colour_rgb[0].Blue, opacity)
