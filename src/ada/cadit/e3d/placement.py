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

import re
from collections import Counter
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Iterable

if TYPE_CHECKING:
    from ada import Part

#: E3D's structural design levels, top down.
E3D_LEVELS: tuple[str, ...] = ("SITE", "ZONE", "STRU", "FRMW", "SBFR")
#: A part's metadata key naming the E3D level it is (``STRU``, ``FRMW``, ...): a model read from E3D
#: keeps its structure where the part's depth alone would put it at another level. A level above
#: what its depth allows is ignored (E3D's levels only go down: SITE > ZONE > STRU > FRMW > SBFR).
LEVEL_KEY = "e3d_level"

#: The levels that may own a GENSEC or a PANEL.
GEOMETRY_LEVELS: tuple[str, ...] = ("FRMW", "SBFR")


#: What an E3D name may hold besides letters and digits; anything else (a space above all) becomes
#: ``_``. ``/`` is kept: E3D names commonly carry their owner's (``/ZONE-A/STRU``).
_NAME_INVALID = re.compile(r"[^A-Za-z0-9_\-./+]")


def e3d_name(name: str) -> str:
    """``name`` as a valid E3D name, with its leading ``/``: characters E3D does not accept become
    ``_`` (``"XML Import"`` -> ``/XML_Import``)."""
    s = _NAME_INVALID.sub("_", name.strip()).strip("/")
    s = re.sub(r"/{2,}", "/", s) or "_"
    return f"/{s}"


class E3DNamer:
    """Hands out project-unique E3D names. E3D names are global to a project, so two parts called
    ``rooms`` under different zones cannot both be ``/rooms``: a name the model uses more than once
    is qualified by its owner's E3D name (``/mini_fw2/rooms``), and anything still taken gets ``-2``,
    ``-3`` ... appended. ``taken`` seeds names already in use (e.g. found in the target project)."""

    def __init__(self, taken: Iterable[str] = (), repeated: Iterable[str] = ()):
        self.taken = {e3d_name(t) for t in taken}
        self.repeated = {e3d_name(r) for r in repeated}

    def take(self, name: str, owner: str | None = None) -> str:
        base = e3d_name(name)
        cand = base
        if owner and base in self.repeated:
            cand = e3d_name(f"{owner}/{base}")
        stem, i = cand, 2
        while cand in self.taken:
            cand = f"{stem}-{i}"
            i += 1
        self.taken.add(cand)
        return cand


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


def _holds_geometry(p: Part) -> bool:
    """Whether ``p`` or any part below it holds a beam or a plate."""
    beams, plates = _direct_geometry(p)
    return bool(beams or plates) or any(_holds_geometry(c) for c in getattr(p, "parts", {}).values())


def _repeated_names(part: Part) -> set[str]:
    """The (E3D-cleaned) part names used more than once below ``part``, itself included."""
    counts: Counter[str] = Counter()

    def walk(p: Part) -> None:
        counts[e3d_name(p.name)] += 1
        for c in getattr(p, "parts", {}).values():
            walk(c)

    walk(part)
    return {n for n, c in counts.items() if c > 1}


def placement_plan(
    part: Part, root: E3DRoot | None = None, *, namer: E3DNamer | None = None, prune_empty: bool = True
) -> list[E3DPlacement]:
    """Every E3D element a macro of ``part`` finds or creates, parents before children.

    The geometry of a part is held by the LAST element listed for that part's ``path`` (the part's
    own element, or the deepest implicit one under it). Names are valid, project-unique E3D names
    (:class:`E3DNamer`; pass one seeded with names already in the project to avoid those too).
    ``prune_empty`` leaves out parts with no beam or plate anywhere below them."""
    plan: list[E3DPlacement] = []
    namer = namer or E3DNamer()
    namer.repeated |= _repeated_names(part)

    def place(p: Part, path: str, level: str, parent: str | None) -> None:
        if prune_empty and not _holds_geometry(p):
            return
        beams, plates = _direct_geometry(p)
        declared = str((getattr(p, "metadata", None) or {}).get(LEVEL_KEY) or "").upper()
        if declared in E3D_LEVELS and E3D_LEVELS.index(declared) > E3D_LEVELS.index(level):
            # A part that says which E3D level it is (a model read from E3D) keeps it: the levels
            # between are made implicit, as for geometry held too high up.
            lvl = level
            while lvl != declared:
                implicit = E3DPlacement(
                    path=path, name=namer.take(f"{p.name}_{lvl}"), level=lvl, parent=parent, implicit=True
                )
                plan.append(implicit)
                parent, lvl = implicit.name, _next_level(lvl)
            level = declared
        me = E3DPlacement(path=path, name=namer.take(p.name, parent), level=level, parent=parent)
        plan.append(me)
        holder = me
        if (beams or plates) and level not in GEOMETRY_LEVELS:
            lvl = level
            while lvl not in GEOMETRY_LEVELS:
                lvl = _next_level(lvl)
                implicit = E3DPlacement(
                    path=path, name=namer.take(f"{me.name}_{lvl}"), level=lvl, parent=holder.name, implicit=True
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
    namer.taken.add(root_name)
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
                    path="", name=namer.take(f"{part.name}_{lvl}"), level=lvl, parent=holder_name, implicit=True
                )
                plan.append(el)
                holder_name = el.name
            plan[-1].beams, plan[-1].plates = len(beams), len(plates)
    for child in getattr(part, "parts", {}).values():
        place(child, child.name, _next_level(root.level), root_name)
    return plan
