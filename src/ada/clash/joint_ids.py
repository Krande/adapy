"""The ids of a clash result's joints: one function for the whole result. Stdlib only.

An id is a hash of the pass that found the joint and its members' names, so the same source checked again -- on a
worker, in a browser, in the run that details a joint -- gives the same ids without anything being stored. Names
repeat between parts, though, and then several joints of one result share that hash. Each of those gets an id that
also takes in where the joint is; the shared one is given to none of them, so it can be refused rather than stand
for whichever joint came last.

Whether a joint shares its names is known only when all joints are, hence a whole result at a time. The browser's
``jointIds`` (``services/clash/jointIds.ts``) is the same rule; ``tests/core/clash/vectors/joint_id_vectors.json``
holds the two together.
"""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from typing import Iterable, NamedTuple, Sequence

__all__ = ["JointIds", "joint_ids", "unclear_ids_message"]

#: Added before a coordinate is rounded down. A worker and a browser can differ in a coordinate's last bits, so the
#: rounding boundary must not be where coordinates are: whole, half, third, tenth ... millimetres. This is the
#: golden ratio's, which lies as far from every simple fraction as a number can.
_ROUND_OFFSET = 0.381966


class JointIds(NamedTuple):
    #: One id for each joint, in the order the joints were given. No two are alike.
    ids: list[str]
    #: The ids made of the names alone that several joints share, with how many do. None of them is in ``ids``.
    shared: dict[str, int]


def _hash(parts: Iterable[str]) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:12]


def _cell(centre: Sequence[float], per_unit: float) -> tuple[int, ...]:
    return tuple(math.floor(float(c) * per_unit + _ROUND_OFFSET) for c in centre)


def joint_ids(joints: Iterable[tuple[str, Iterable[str], Sequence[float]]], *, mm_per_unit: float = 1000.0) -> JointIds:
    """The ids of ``joints``, all the joints of one result: ``(pass, member names, centre)`` each.

    A joint whose pass and names occur once gets the hash of those. Where several share them, each gets the hash of
    those and its centre in whole millimetres; where several of these are at the same millimetre too, also a
    running number, by their place to a hundredth of a millimetre and then by their order in the result.
    ``mm_per_unit`` is the length of the centres' unit in millimetres."""
    rows = [([str(origin), *sorted(str(n) for n in names)], centre) for origin, names, centre in joints]
    ids = [_hash(parts) for parts, _ in rows]
    sharing: dict[str, list[int]] = defaultdict(list)
    for k, ident in enumerate(ids):
        sharing[ident].append(k)
    shared = {ident: len(ks) for ident, ks in sharing.items() if len(ks) > 1}

    # Grouped by the hash again, not by the names: different names can read alike once joined.
    placed: dict[int, list[str]] = {}
    at_place: dict[str, list[int]] = defaultdict(list)
    for ident in shared:
        for k in sharing[ident]:
            parts, centre = rows[k]
            placed[k] = [*parts, ",".join(str(c) for c in _cell(centre, mm_per_unit))]
            at_place[_hash(placed[k])].append(k)
    for ident, ks in at_place.items():
        if len(ks) == 1:
            ids[ks[0]] = ident
            continue
        ks.sort(key=lambda k: (_cell(rows[k][1], mm_per_unit * 100.0), k))
        for number, k in enumerate(ks, start=1):
            ids[k] = _hash([*placed[k], str(number)])
    return JointIds(ids, shared)


def unclear_ids_message(ids: Iterable[str]) -> str:
    """Why ``ids``, taken from an older result, are refused: each stands for several joints."""
    return (
        f"joint id(s) {', '.join(ids)} stand for several joints whose members have the same names, so which one was "
        "chosen cannot be told. Run the clash check again and choose the joint in the new result"
    )
