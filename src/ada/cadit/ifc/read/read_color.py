from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

import ifcopenshell

from ada.config import logger
from ada.visit.colors import Color

#: ``{id(file): (file, ids of what has a style)}`` of the files read inside :func:`styles_looked_up_once`. The file is
#: held, so that no other one can get its id.
_STYLED: ContextVar[dict[int, tuple[ifcopenshell.file, frozenset[int]]] | None] = ContextVar("styled", default=None)


@contextmanager
def styles_looked_up_once():
    """While files are read and not changed: look up once for each which of its entities have a style. Asking every
    entity of every product takes several times as long as the rest of reading its colour."""
    token = _STYLED.set({})
    try:
        yield
    finally:
        _STYLED.reset(token)


def _styled_ids(ifc_file: ifcopenshell.file) -> frozenset[int] | None:
    """The ids of the entities in ``ifc_file`` that an IfcStyledItem gives a style, or None outside
    :func:`styles_looked_up_once`: the file may change there, and a look at all its styles for one product is slow."""
    known = _STYLED.get()
    if known is None:
        return None
    if id(ifc_file) not in known:
        items = (styled.Item for styled in ifc_file.by_type("IfcStyledItem"))
        ids = frozenset(item.id() for item in items if isinstance(item, ifcopenshell.entity_instance))
        known[id(ifc_file)] = ifc_file, ids
    return known[id(ifc_file)][1]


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
    styled = _styled_ids(ifc_file)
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
        logger.warning(f'ColourRGB not found for IFC product "{product}"')
        return None

    # Transparency is optional (and no attribute of an IFC2X3 IfcSurfaceStyleShading): opaque without it
    transparency = getattr(style_rendering[0], "Transparency", None) if style_rendering else None
    opacity = 1.0 if transparency is None else 1.0 - transparency

    return Color(colour_rgb[0].Red, colour_rgb[0].Green, colour_rgb[0].Blue, opacity)
