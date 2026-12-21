"""COG / volume / mass of beams and plates, solved once per object for a whole export.

A model's take-off, its per-object metadata and its design stats each need the centre of gravity
and the mass (or volume) of every beam and plate. A beam's COG needs a curve-offset solve and its
absolute placement, so asking for it three times solved it three times. :class:`MassCache` keeps
what one solve gave, keyed by object identity, for the life of one caller's run. It is never kept
at module level: an object edited after the run would read stale values from it.

Every value comes from the object's own methods (:meth:`ada.Beam.get_cog_and_volume`,
:meth:`ada.Plate.get_cog`, ``get_volume`` and ``mass_from_volume``). A failure is kept per
quantity, so a beam without a density has a COG and a volume but no mass, and the callers decide,
as they always did, what to leave out for it.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any


class _Failed:
    __slots__ = ()

    def __repr__(self) -> str:
        return "FAILED"

    def __bool__(self) -> bool:
        return False


#: The value of a quantity that could not be resolved.
FAILED: Any = _Failed()


@dataclass(frozen=True, slots=True)
class MassProps:
    """One object's COG (global coordinates), volume (m^3) and mass (kg); :data:`FAILED` for any
    that could not be resolved."""

    cog: Any
    volume: Any
    mass: Any

    @property
    def has_cog_and_volume(self) -> bool:
        return self.cog is not FAILED and self.volume is not FAILED

    @property
    def has_cog_and_mass(self) -> bool:
        return self.cog is not FAILED and self.mass is not FAILED


def solve_mass_props(obj) -> MassProps:
    """COG, volume and mass of a Beam or Plate ``obj``, from one solve of its geometry."""
    from ada import Beam

    cog = volume = mass = FAILED
    if isinstance(obj, Beam):
        try:
            cog, volume = obj.get_cog_and_volume()
        except Exception:  # noqa: BLE001 - kept as FAILED; the caller says what it leaves out
            pass
    else:
        try:
            cog = obj.get_cog()
        except Exception:  # noqa: BLE001
            pass
        try:
            volume = obj.get_volume()
        except Exception:  # noqa: BLE001
            pass
    if volume is not FAILED:
        try:
            mass = obj.mass_from_volume(volume)
        except Exception:  # noqa: BLE001 - no material / density: no mass, the volume still counts
            pass
    return MassProps(cog, volume, mass)


class MassCache:
    """:func:`solve_mass_props` memoised per object (by identity) for one caller's run."""

    __slots__ = ("_entries", "_lock")

    def __init__(self) -> None:
        # id -> (object, props): the object is held so its id cannot be reused while cached.
        self._entries: dict[int, tuple[Any, MassProps]] = {}
        self._lock = threading.Lock()

    def get(self, obj) -> MassProps:
        hit = self._entries.get(id(obj))
        if hit is not None and hit[0] is obj:
            return hit[1]
        props = solve_mass_props(obj)
        with self._lock:
            self._entries[id(obj)] = (obj, props)
        return props

    def __len__(self) -> int:
        return len(self._entries)


def mass_props(obj, cache: MassCache | None = None) -> MassProps:
    """``obj``'s :class:`MassProps`, from ``cache`` when one is given."""
    return solve_mass_props(obj) if cache is None else cache.get(obj)
