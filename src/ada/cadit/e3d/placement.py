"""Where an ada part lands in an E3D design hierarchy: the placement plan an E3D macro is written by.

E3D's structural hierarchy is ``SITE > ZONE > STRU > FRMW > SBFR`` (a ``SBFR`` may hold further
``SBFR``), and the elements a macro writes -- ``GENSEC`` beams and ``PANEL`` plates -- may only be
owned by a ``FRMW`` or a ``SBFR``. :func:`placement_plan` maps an ada part tree onto that:

* **Without a root** the written part becomes a ``SITE`` and each level of child parts the next E3D
  level down, ``SBFR`` from the fifth level on.
* **With a root** (an existing E3D element, :class:`E3DRoot`) the written part itself is not
  created: its child parts go one level below the root, and so on down.
* A part that directly holds beams or plates at a level that may not own them (``SITE``, ``ZONE``,
  ``STRU``) gets the missing levels created under it, down to a ``FRMW`` that holds the geometry.
  Those elements are marked ``implicit`` and named ``<part>_<LEVEL>``.

The plan is what the writer emits, element by element, so a client can preview exactly what a
macro will create -- and where -- before anything runs in E3D.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ada import Part

#: E3D's structural design levels, top down.
E3D_LEVELS: tuple[str, ...] = ("SITE", "ZONE", "STRU", "FRMW", "SBFR")
#: The levels that may own a GENSEC or a PANEL.
GEOMETRY_LEVELS: tuple[str, ...] = ("FRMW", "SBFR")


def e3d_name(name: str) -> str:
    """An element name as E3D prints it: with its leading ``/``."""
    return name if name.startswith("/") else f"/{name}"


def _next_level(level: str) -> str:
    i = E3D_LEVELS.index(level)
    return E3D_LEVELS[min(i + 1, len(E3D_LEVELS) - 1)]


@dataclass(frozen=True)
class E3DRoot:
    """An existing E3D element the model is placed under: its level and name."""

    level: str
    name: str

    def __post_init__(self) -> None:
        if self.level not in E3D_LEVELS:
            raise ValueError(f"root level {self.level!r} is not one of {', '.join(E3D_LEVELS)}")
        if not self.name or not self.name.strip("/"):
            raise ValueError("root name is empty")


@dataclass
class E3DPlacement:
    """One element the macro finds or creates.

    ``path`` is the ada part's path below the written part (``"Zone_A/Stru_A"``; ``""`` is the
    written part itself), ``name`` and ``parent`` E3D names (``parent`` is ``None`` for a ``SITE``),
    ``beams`` / ``plates`` the geometry the element holds itself. An ``implicit`` element is one the
    writer adds so geometry has a level that may own it; its ``path`` is its part's. ``create`` is
    False only for the root itself when it holds the written part's own geometry: it is listed as
    that geometry's holder, and the macro navigates to it but never creates it."""

    path: str
    name: str
    level: str
    parent: str | None
    beams: int = 0
    plates: int = 0
    implicit: bool = False
    create: bool = True

    def to_dict(self) -> dict:
        return asdict(self)


def _direct_geometry(part: Part) -> tuple[list, list]:
    return list(getattr(part, "beams", []) or []), list(getattr(part, "plates", []) or [])


def placement_plan(part: Part, root: E3DRoot | None = None) -> list[E3DPlacement]:
    """Every E3D element a macro of ``part`` finds or creates, parents before children.

    The geometry of a part is held by the LAST element listed for that part's ``path`` (the part's
    own element, or the deepest implicit one under it)."""
    plan: list[E3DPlacement] = []

    def place(p: Part, path: str, level: str, parent: str | None) -> None:
        beams, plates = _direct_geometry(p)
        me = E3DPlacement(path=path, name=e3d_name(p.name), level=level, parent=parent)
        plan.append(me)
        holder = me
        if (beams or plates) and level not in GEOMETRY_LEVELS:
            lvl = level
            while lvl not in GEOMETRY_LEVELS:
                lvl = _next_level(lvl)
                implicit = E3DPlacement(
                    path=path, name=e3d_name(f"{p.name}_{lvl}"), level=lvl, parent=holder.name, implicit=True
                )
                plan.append(implicit)
                holder = implicit
        holder.beams, holder.plates = len(beams), len(plates)
        for child in getattr(p, "parts", {}).values():
            place(child, f"{path}/{child.name}" if path else child.name, _next_level(level), me.name)

    if root is None:
        place(part, "", "SITE", None)
        return plan

    # The written part is a container only: its children go under the root, its own geometry into
    # the root -- or into implicit levels below it when the root may not own geometry.
    root_name = e3d_name(root.name)
    beams, plates = _direct_geometry(part)
    if beams or plates:
        holder_name, lvl = root_name, root.level
        if lvl in GEOMETRY_LEVELS:
            plan.append(
                E3DPlacement(
                    path="", name=root_name, level=lvl, parent=None, beams=len(beams), plates=len(plates), create=False
                )
            )
        else:
            while lvl not in GEOMETRY_LEVELS:
                lvl = _next_level(lvl)
                el = E3DPlacement(
                    path="", name=e3d_name(f"{part.name}_{lvl}"), level=lvl, parent=holder_name, implicit=True
                )
                plan.append(el)
                holder_name = el.name
            plan[-1].beams, plan[-1].plates = len(beams), len(plates)
    for child in getattr(part, "parts", {}).values():
        place(child, child.name, _next_level(root.level), root_name)
    return plan
