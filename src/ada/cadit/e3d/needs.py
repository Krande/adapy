"""What an E3D macro of a part needs from the target project's catalogue.

:class:`~ada.cadit.e3d.write_mac.E3DWriter` looks up a SPREF per beam section, a SPREF per plate
thickness (``PL<mm>``), a GTYPE per beam section and a MATREF per material (separately for beams
and panels). :func:`e3d_needs` lists each of those once, keyed exactly as the writer's maps are
keyed, with what a matcher needs to propose a catalogue entry: the section's type and dimensions,
the plate's thickness, the material's properties, and any catalogue ref the object already carries.

It walks the part the way the writer does (child parts, then each part's own beams and plates), so
the two never disagree on what is in scope.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING

from ada.assets.catalogue_match import family_of_props
from ada.base.units import Units
from ada.cadit.e3d.write_mac import (
    _catalogue,
    _geometry_children,
    panel_section_key,
    walk_hierarchy,
)
from ada.sections.categories import BaseTypes

if TYPE_CHECKING:
    from ada import Beam, Part, Plate
    from ada.cadit.e3d.write_mac import E3DWriter

_MM = 1_000.0

# Section dimensions a matcher compares, in the order ada's Section names them.
_SECTION_DIMS = ("h", "w_top", "w_btn", "t_w", "t_ftop", "t_fbtn", "r", "wt")


@dataclass
class SectionNeed:
    """A beam section: ``key`` is its name (the ``beam_spec_map`` / ``beam_gtype_map`` key)."""

    key: str
    type: str
    dims_mm: dict[str, float]
    catalogue_ref: str | None
    catalogue_gtype: str | None
    count: int = 0
    example: str = ""


@dataclass
class PanelNeed:
    """A plate thickness: ``key`` is ``PL<mm>`` (the ``panel_spec_map`` key)."""

    key: str
    thickness_mm: float
    catalogue_ref: str | None
    count: int = 0
    example: str = ""
    #: The material family of the plates of this thickness (``steel``, ``aluminium``), by their
    #: modulus; None when they are of several, or it is not known. A matcher offers a plate of
    #: another family only as an alternative.
    material_family: str | None = None


@dataclass
class MaterialNeed:
    """A material: ``key`` is its name (the ``beam_material_map`` / ``panel_material_map`` key);
    ``used_by`` says which of the two maps need it."""

    key: str
    used_by: list[str]
    E_Pa: float | None
    sig_y_Pa: float | None
    rho_kg_m3: float | None
    catalogue_ref: str | None
    count: int = 0
    example: str = ""


@dataclass
class E3DNeeds:
    sections: list[SectionNeed] = field(default_factory=list)
    panels: list[PanelNeed] = field(default_factory=list)
    materials: list[MaterialNeed] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _to_mm(value, units: Units) -> float | None:
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v * _MM if units == Units.M else v


def _material_prop(material, name: str) -> float | None:
    model = getattr(material, "model", None)
    value = getattr(model, name, None)
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _rectangle_dims(sec, units: Units) -> dict[str, float] | None:
    """``{h, w_top, w_btn}`` (mm) of a section whose outline is an axis-aligned rectangle with no
    inner loops; else None."""
    try:
        prof = sec.get_section_profile(True)
        pts = [(float(p[0]), float(p[1])) for p in prof.outer_curve.points2d]
        inner = getattr(prof, "inner_curves", None) or []
    except Exception:  # noqa: BLE001 - a section that cannot draw its outline is no rectangle here
        return None
    if len(pts) != 4 or inner:
        return None
    xs, ys = sorted({round(x, 9) for x, _ in pts}), sorted({round(y, 9) for _, y in pts})
    if len(xs) != 2 or len(ys) != 2:
        return None
    w, h = _to_mm(xs[1] - xs[0], units), _to_mm(ys[1] - ys[0], units)
    return {"h": h, "w_top": w, "w_btn": w}


def _section_need(beam: Beam) -> SectionNeed:
    sec = beam.section
    dims = {}
    for name in _SECTION_DIMS:
        v = _to_mm(getattr(sec, name, None), beam.units)
        if v is not None:
            dims[name] = v
    cat = _catalogue(sec)
    sec_type = getattr(sec.type, "value", sec.type)
    if not dims:
        # A section given as its outline only (a polygon) states no dimensions for a matcher. One
        # that is a rectangle IS a flat bar -- wherever the outline sits about the section's
        # origin (a source's justification baked into it), which the writer places by the
        # catalogue's drawing -- so it is asked for as one.
        rect = _rectangle_dims(sec, beam.units)
        if rect is not None:
            sec_type = BaseTypes.FLATBAR.value
            dims = rect
    return SectionNeed(
        key=sec.name,
        type=str(sec_type),
        dims_mm=dims,
        catalogue_ref=cat.get("ref"),
        catalogue_gtype=cat.get("gtype"),
    )


def _material_need(material) -> MaterialNeed:
    return MaterialNeed(
        key=material.name,
        used_by=[],
        E_Pa=_material_prop(material, "E"),
        sig_y_Pa=_material_prop(material, "sig_y"),
        rho_kg_m3=_material_prop(material, "rho"),
        catalogue_ref=_catalogue(material).get("ref"),
    )


def e3d_needs(part: Part, writer: E3DWriter | None = None) -> E3DNeeds:
    """Every distinct section, plate thickness and material an E3D macro of ``part`` references.

    With ``writer``, as that writer writes it: an object its conventions write as other objects
    (:mod:`ada.cadit.e3d.emitters`; a tapered girder as plates, say) needs what those need."""
    from ada import Beam, Plate

    def objects(node):
        for obj in _geometry_children(node):
            yield from (writer.expanded(obj) if writer is not None else (obj,))

    sections: dict[str, SectionNeed] = {}
    panels: dict[str, PanelNeed] = {}
    materials: dict[str, MaterialNeed] = {}

    def _material(obj: Beam | Plate, role: str) -> None:
        need = materials.get(obj.material.name)
        if need is None:
            need = materials[obj.material.name] = _material_need(obj.material)
            need.example = obj.name
        if role not in need.used_by:
            need.used_by.append(role)
        need.count += 1

    for node in walk_hierarchy(part):
        for obj in objects(node):
            if isinstance(obj, Beam):
                need = sections.get(obj.section.name)
                if need is None:
                    need = sections[obj.section.name] = _section_need(obj)
                    need.example = obj.name
                need.count += 1
                _material(obj, "beam")
            elif isinstance(obj, Plate):
                key = panel_section_key(obj)
                pneed = panels.get(key)
                if pneed is None:
                    pneed = panels[key] = PanelNeed(
                        key=key,
                        thickness_mm=_to_mm(obj.t, obj.units),
                        catalogue_ref=_catalogue(obj).get("ref"),
                        example=obj.name,
                    )
                fam = family_of_props(_material_prop(obj.material, "E"))
                pneed.material_family = fam if pneed.count == 0 or pneed.material_family == fam else None
                pneed.count += 1
                _material(obj, "panel")

    for m in materials.values():
        m.used_by.sort()
    return E3DNeeds(
        sections=sorted(sections.values(), key=lambda n: n.key),
        panels=sorted(panels.values(), key=lambda n: n.thickness_mm),
        materials=sorted(materials.values(), key=lambda n: n.key),
    )
