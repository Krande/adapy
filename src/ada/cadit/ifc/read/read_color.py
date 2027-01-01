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
        if (indexed := _indexed_colour_map_color(product, ifc_file)) is not None:
            return indexed
        logger.info(f'No style associated with IFC element "{product}"')
        return None

    if len(styles) > 1:
        logger.warning(f"Multiple styles associated to element {product}. Choosing arbitrarily style @ index=0")

    style = styles[0]
    colour_rgb = list(filter(lambda x: x.is_a("IfcColourRgb"), ifc_file.traverse(style)))
    style_rendering = list(filter(lambda x: x.is_a("IfcSurfaceStyleRendering"), ifc_file.traverse(style)))
    style_rendering += list(filter(lambda x: x.is_a("IfcSurfaceStyleShading"), ifc_file.traverse(style)))

    if len(colour_rgb) == 0:
        if (indexed := _indexed_colour_map_color(product, ifc_file)) is not None:
            return indexed
        logger.warning(f'ColourRGB not found for IFC product "{product}"')
        return None

    # Transparency is optional (and no attribute of an IFC2X3 IfcSurfaceStyleShading): opaque without it
    transparency = getattr(style_rendering[0], "Transparency", None) if style_rendering else None
    opacity = 1.0 if transparency is None else 1.0 - transparency

    return Color(colour_rgb[0].Red, colour_rgb[0].Green, colour_rgb[0].Blue, opacity)


def _indexed_colour_map_color(product: ifcopenshell.entity_instance, ifc_file: ifcopenshell.file) -> Color | None:
    """Dominant face colour of any IfcIndexedColourMap on ``product``'s geometry (most frequent
    colour in ColourIndex, breaking ties by first appearance). Returns None when absent."""
    from collections import Counter

    for geo in ifc_file.traverse(product):
        for cmap in getattr(geo, "HasColours", None) or ():
            colours_ent = getattr(cmap, "Colours", None)
            colour_list = getattr(colours_ent, "ColourList", None) or ()
            if not colour_list:
                continue
            colour_index = getattr(cmap, "ColourIndex", None) or ()
            valid = [int(i) for i in colour_index if 1 <= int(i) <= len(colour_list)]
            if valid:
                counts = Counter(valid)
                best_idx = max(counts, key=counts.__getitem__)
                rgb = colour_list[best_idx - 1]
                distinct = len(counts)
            else:
                rgb = colour_list[0]
                distinct = len(colour_list)
            if distinct > 1:
                logger.info(
                    'IFC element "%s" has %d per-face colours (IfcIndexedColourMap); using the most frequent colour',
                    product,
                    distinct,
                )
            opacity = getattr(cmap, "Opacity", None)
            return Color(float(rgb[0]), float(rgb[1]), float(rgb[2]), 1.0 if opacity is None else float(opacity))
    return None
