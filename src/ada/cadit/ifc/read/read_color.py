from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

import ifcopenshell

from ada.config import logger
from ada.visit.colors import Color

#: ``{(id(file), entity): (file, ids of what such entities refer to)}`` of the files read inside
#: :func:`styles_looked_up_once`. The file is held, so that no other one can get its id.
_KNOWN: ContextVar[dict[tuple[int, str], tuple[ifcopenshell.file, frozenset[int]]] | None] = ContextVar(
    "known", default=None
)


@contextmanager
def styles_looked_up_once():
    """While files are read and not changed: look up once for each which of its entities have a style or a colour
    map. Asking every entity of every product takes several times as long as the rest of reading its colour."""
    token = _KNOWN.set({})
    try:
        yield
    finally:
        _KNOWN.reset(token)


def _ids_looked_up_once(ifc_file: ifcopenshell.file, entity: str, attribute: str) -> frozenset[int] | None:
    """The ids of what the ``entity`` instances of ``ifc_file`` have as their ``attribute``, or None outside
    :func:`styles_looked_up_once`: the file may change there, and a look at all of them for one product is slow."""
    known = _KNOWN.get()
    if known is None:
        return None
    key = id(ifc_file), entity
    if key not in known:
        try:
            referring = ifc_file.by_type(entity)
        except RuntimeError:  # the schema has no such entity, as IFC2X3 has no colour maps
            referring = ()
        items = (getattr(x, attribute) for x in referring)
        ids = frozenset(item.id() for item in items if isinstance(item, ifcopenshell.entity_instance))
        known[key] = ifc_file, ids
    return known[key][1]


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
    styled = _ids_looked_up_once(ifc_file, "IfcStyledItem", "Item")
    nothing_styled = styled is not None and not styled
    for geo in () if nothing_styled else ifc_file.traverse(product):
        if styled is not None and geo.id() not in styled:
            continue
        # a file may give a style to what can have none
        if len(styled_by := getattr(geo, "StyledByItem", ())) != 0:
            cstyle = styled_by[0].Styles[0]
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
    of_style = ifc_file.traverse(style)
    colour_rgb = [x for x in of_style if x.is_a("IfcColourRgb")]
    style_rendering = [x for x in of_style if x.is_a("IfcSurfaceStyleRendering")]
    style_rendering += [x for x in of_style if x.is_a("IfcSurfaceStyleShading")]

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

    mapped_to = _ids_looked_up_once(ifc_file, "IfcIndexedColourMap", "MappedTo")
    nothing_mapped = mapped_to is not None and not mapped_to
    for geo in () if nothing_mapped else ifc_file.traverse(product):
        if mapped_to is not None and geo.id() not in mapped_to:
            continue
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
