"""Procedural cell-type and opening-type catalogs, announced by workers.

The cellbuilder's ``+ Cell`` and ``+ Opening`` buttons place a box seeded from a
*type* — a named blueprint carrying a default size (and, for a cell, extra entity
metadata; for an opening, the door/window subtype that drives its reinforcement
framing). Rather than hardcode those defaults in the frontend, each worker
advertises the cell/opening types it can build in its registry heartbeat
(``procedural_cell_specs`` / ``procedural_opening_specs``); the viewer's
``/procedural-models/cell-types`` and ``.../opening-types`` endpoints union the
*live* workers' announcements with a static built-in set (defined in the slim
``ada.comms.rest.catalog`` so the dropdowns are never empty without a worker).

The registry is advertised PER ENGINE, mirroring
:func:`ada.topo_model.register_procedural_blueprint`: the base adapy worker
announces the ``adapy-default`` built-ins registered below; a capability worker
(e.g. a topology engine) registers its own by importing a module that calls
:func:`register_procedural_cell_type` / :func:`register_procedural_opening_type`
with its ``engine`` at worker start — see ``ADA_WORKER_PRELOAD`` — exactly like
:func:`ada.topo_model.register_procedural_template`. A caller that omits
``engine`` (every caller before this module became engine-aware) registers under
``adapy-default``, so existing preload modules keep working unchanged.
"""

from __future__ import annotations

from typing import Literal

from .engines import DEFAULT_ENGINE_SLUG

__all__ = [
    "register_procedural_cell_type",
    "register_procedural_opening_type",
    "procedural_cell_type_specs",
    "procedural_opening_type_specs",
]

# engine slug -> {cell/opening slug -> spec}. Nested-and-insertion-ordered, like
# ``blueprint_catalog``'s ``_BLUEPRINT_REGISTRY``, so each engine's dropdown keeps
# a stable, authored order and the FIRST type registered for an engine is its
# default.
# Cell spec: {"engine", "slug", "name", "description", "size", "metadata"}.
# Opening spec: {"engine", "slug", "name", "description", "subtype", "size"}.
_CELL_REGISTRY: dict[str, dict[str, dict]] = {}
_OPENING_REGISTRY: dict[str, dict[str, dict]] = {}


def register_procedural_cell_type(
    slug: str,
    name: str,
    size: tuple[float, float, float],
    *,
    description: str = "",
    metadata: dict | None = None,
    engine: str = DEFAULT_ENGINE_SLUG,
) -> None:
    """Register (or replace) a space-cell type offered by ``engine`` (default
    ``adapy-default``, for backward compatibility with callers that predate the
    engine scoping). ``size`` is the default box extent ``(DX, DY, DZ)`` a
    freshly-placed cell is seeded with; ``metadata`` is extra ``TopoSpace`` entity
    fields round-tripped onto the placed cell. Idempotent by ``(engine, slug)``
    so a worker that re-imports its preload module doesn't duplicate entries."""
    _CELL_REGISTRY.setdefault(engine, {})[slug] = {
        "engine": engine,
        "slug": slug,
        "name": name,
        "description": description,
        "size": [float(size[0]), float(size[1]), float(size[2])],
        "metadata": dict(metadata) if metadata else {},
    }


def register_procedural_opening_type(
    slug: str,
    name: str,
    subtype: Literal["door", "window", "opening"],
    size: tuple[float, float, float],
    *,
    description: str = "",
    engine: str = DEFAULT_ENGINE_SLUG,
) -> None:
    """Register (or replace) an opening type offered by ``engine`` (default
    ``adapy-default``, for backward compatibility with callers that predate the
    engine scoping). ``subtype`` (``door``/``window``/``opening``) drives the
    reinforcement framing the compiler frames around the hole; ``size`` is the
    default box extent ``(DX, DY, DZ)`` a freshly-placed opening is seeded with.
    Idempotent by ``(engine, slug)``."""
    if subtype not in ("door", "window", "opening"):
        raise ValueError(f"opening subtype must be 'door', 'window' or 'opening', got {subtype!r}")
    _OPENING_REGISTRY.setdefault(engine, {})[slug] = {
        "engine": engine,
        "slug": slug,
        "name": name,
        "description": description,
        "subtype": subtype,
        "size": [float(size[0]), float(size[1]), float(size[2])],
    }


def procedural_cell_type_specs(engine: str | None = None) -> list[dict]:
    """The registered cell types, as the worker advertises them (a fresh copy so
    callers can't mutate the registry). With ``engine`` given, only that engine's
    types; with ``engine=None``, the union across every registered engine (each
    spec carries its ``engine``) — the shape the worker heartbeat advertises."""

    def _copy(v: dict) -> dict:
        spec = dict(v)
        spec["metadata"] = dict(v["metadata"])
        return spec

    if engine is not None:
        return [_copy(v) for v in _CELL_REGISTRY.get(engine, {}).values()]
    return [_copy(v) for types in _CELL_REGISTRY.values() for v in types.values()]


def procedural_opening_type_specs(engine: str | None = None) -> list[dict]:
    """The registered opening types, as the worker advertises them (a fresh copy
    so callers can't mutate the registry). With ``engine`` given, only that
    engine's types; with ``engine=None``, the union across every registered
    engine (each spec carries its ``engine``) — the shape the worker heartbeat
    advertises."""
    if engine is not None:
        return [dict(v) for v in _OPENING_REGISTRY.get(engine, {}).values()]
    return [dict(v) for types in _OPENING_REGISTRY.values() for v in types.values()]


# The base adapy worker's built-in cell/opening types (adapy-default engine). The
# same defaults are mirrored statically in ``ada.comms.rest.catalog`` so the slim
# API can offer them WITHOUT a live worker; a live worker re-announces them here
# (deduped by slug in the endpoint) alongside any engine-registered extras.
register_procedural_cell_type(
    "room",
    "Room",
    (5.0, 5.0, 3.0),
    description="A generic rectangular space cell (5 x 5 x 3 m).",
)
register_procedural_opening_type(
    "door",
    "Door",
    "door",
    (1.3, 1.3, 2.6),
    description="A full-height doorway cut to the floor (jambs + lintel + threshold).",
)
register_procedural_opening_type(
    "window",
    "Window",
    "window",
    (1.2, 1.2, 1.0),
    description="A punched window opening at its placed height (jambs + head + sill).",
)
register_procedural_opening_type(
    "opening",
    "Opening",
    "opening",
    (1.0, 1.0, 1.0),
    description="A generic punched rectangular opening (jambs + head + sill).",
)
