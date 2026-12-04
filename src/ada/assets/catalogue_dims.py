"""A catalogue row's section dimensions completed in adapy's ``Section`` parameter names.

A provider may state only the dimensions that define a profile (one wall thickness ``t`` for a hollow
section, a diameter ``d`` for a tube); :func:`section_dims` completes the slots adapy's geometry
reads, the way ``ada.sections.string_to_section`` fills them from a section string. Standard library
only, so the slim API image (``deploy/Dockerfile.viewer``) runs it: the catalogue matcher
(:mod:`ada.assets.catalogue_match`) and the object builder (``ada.catalogue.build``) share it.
"""

from __future__ import annotations


class CatalogueError(ValueError):
    """A catalogue entry adapy cannot build as asked."""


def section_dims(stype: str, dims: dict[str, float]) -> dict[str, float]:
    """``dims`` completed for adapy's ``Section`` of ``stype`` (raises :class:`CatalogueError` when a
    defining dimension is missing). Unit-agnostic: lengths come back in the units they went in."""
    d = dict(dims)
    t = d.pop("t", None)
    diameter = d.pop("d", None)

    def need(*keys: str) -> None:
        missing = [k for k in keys if d.get(k) is None]
        if missing:
            raise CatalogueError(f"a {stype} section needs {', '.join(missing)}; the catalogue row has {sorted(dims)}")

    if stype in ("I", "UNP", "T"):
        need("h", "w_top", "t_w", "t_ftop")
        d.setdefault("w_btn", d["w_top"])
        d.setdefault("t_fbtn", d["t_ftop"])
    elif stype == "BOX":
        for k in ("t_w", "t_ftop"):
            if d.get(k) is None and t is not None:
                d[k] = t
        if d.get("w_top") is None and d.get("h") is not None:
            d["w_top"] = d["h"]  # a square hollow section names one side
        need("h", "w_top", "t_w", "t_ftop")
        d.setdefault("w_btn", d["w_top"])
        d.setdefault("t_fbtn", d["t_ftop"])
    elif stype == "HP":
        if d.get("t_w") is None and t is not None:
            d["t_w"] = t
        need("h", "w_top", "t_w")
        d.setdefault("w_btn", d["w_top"])
        d.setdefault("t_ftop", d["t_w"])
        d.setdefault("t_fbtn", d["t_w"])
    elif stype == "TUB":
        if d.get("r") is None and diameter is not None:
            d["r"] = diameter / 2
        if d.get("wt") is None and t is not None:
            d["wt"] = t
        need("r", "wt")
    elif stype == "CIRC":
        if d.get("r") is None and diameter is not None:
            d["r"] = diameter / 2
        need("r")
    elif stype == "FB":
        if d.get("w_top") is None and t is not None:
            d["w_top"] = t
        need("h", "w_top")
        d.setdefault("w_btn", d["w_top"])
    else:
        raise CatalogueError(f"section type {stype!r} is not one adapy builds from dimensions")
    return d
